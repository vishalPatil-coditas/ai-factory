"""Command line entry point: `factory setup`, `proxy`, `run`, `eval`, `ui`."""

import argparse
import os
import re
import shutil
import subprocess
import sys
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from factory.coders.base import child_env
from factory.config import load_settings
from factory.errors import FactoryError
from factory.orchestrator import run_pipeline
from factory.stacks import BUILTIN, render_cmd

ROOT = Path(__file__).resolve().parent.parent
TINYDB_URL = "https://github.com/msiemens/tinydb"
TINYDB_TAG = "v4.9.0"


def parse_env_file(path: Path) -> dict[str, str]:
    """Parse simple KEY=VALUE lines; blank lines and # comments are skipped; a UTF-8 BOM is tolerated."""
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.strip()] = value
    return values


def find_litellm() -> str | None:
    """Locate the litellm uv tool (it has the proxy extras).

    The uv tool bin dir is checked first: under `uv run`, the project venv is
    first on PATH and holds a plain litellm (an openhands-sdk dependency)
    without the proxy extras.
    """
    try:
        bin_dir = subprocess.run(
            ["uv", "tool", "dir", "--bin"], capture_output=True, text=True, check=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        bin_dir = ""
    if bin_dir:
        found = shutil.which("litellm", path=bin_dir)
        if found:
            return found
    return shutil.which("litellm")


def _setup_test_cmd(settings) -> list[str]:
    """The pytest command for the setup check: the `test_cmd` override, else the profile's without its junit flag."""
    tokens = settings.test_cmd or BUILTIN["python-pytest"].test_cmd[:-1]
    return render_cmd(tokens, Path("."), Path("."), sys.executable)


def cmd_setup(args: argparse.Namespace) -> int:
    settings = load_settings(ROOT / "factory.toml")
    repo = settings.target_repo
    if not repo.exists():
        repo.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "clone", TINYDB_URL, str(repo)], check=True)
        subprocess.run(["git", "-C", str(repo), "checkout", TINYDB_TAG], check=True)
    try:
        result = subprocess.run(
            _setup_test_cmd(settings), check=False, cwd=repo, capture_output=True, text=True, env=child_env(settings, {}),
            timeout=settings.test_timeout_s,
        )
    except subprocess.TimeoutExpired:
        print(f"TinyDB tests timed out after {settings.test_timeout_s}s", file=sys.stderr)
        return 1
    summary = (result.stdout.strip().splitlines() or [""])[-1]
    passed = re.search(r"(\d+) passed", summary)
    failed = re.search(r"(\d+) failed", summary)
    print(f"TinyDB tests: {summary}")
    if result.returncode != 0 or not passed:
        print(result.stdout[-2000:])
        print(result.stderr[-2000:], file=sys.stderr)
        return 1
    print(f"passed={passed.group(1)} failed={failed.group(1) if failed else 0}")
    return 0


def cmd_proxy(args: argparse.Namespace) -> int:
    settings = load_settings(ROOT / "factory.toml")
    port = urlparse(settings.proxy_url).port
    if port is None:
        print(f"proxy_url {settings.proxy_url!r} in factory.toml has no port", file=sys.stderr)
        return 1
    litellm = find_litellm()
    if litellm is None:
        print(
            'litellm not found. Install it with: uv tool install "litellm[proxy]"',
            file=sys.stderr,
        )
        return 1
    env_file = ROOT / ".env"
    if not env_file.exists():
        print(
            f"{env_file} not found. Copy .env.example to .env and set GROQ_API_KEY and OPENROUTER_API_KEY.",
            file=sys.stderr,
        )
        return 1
    values = parse_env_file(env_file)
    groq_key = values.get("GROQ_API_KEY")
    if not groq_key:
        print("GROQ_API_KEY is missing or empty in .env", file=sys.stderr)
        return 1
    # UTF-8 mode: the litellm startup banner has non-cp1252 characters (crashes on Windows when output is redirected).
    env = {**os.environ, "GROQ_API_KEY": groq_key, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    openrouter_key = values.get("OPENROUTER_API_KEY")
    if openrouter_key:
        env["OPENROUTER_API_KEY"] = openrouter_key
    else:
        print(
            "warning: OPENROUTER_API_KEY is missing or empty in .env; the coder alias will fail "
            "(and fall back to Groq)",
            file=sys.stderr,
        )
    try:
        return subprocess.run(
            [litellm, "--config", str(ROOT / "litellm.yaml"), "--host", "127.0.0.1", "--port", str(port)],
            check=False,
            env=env,
        ).returncode
    except KeyboardInterrupt:
        return 0


def cmd_run(args: argparse.Namespace) -> int:
    settings = load_settings(ROOT / "factory.toml")
    if args.coder:
        settings.coder = args.coder  # this run only; factory.toml is untouched
    if args.repo:
        settings.target_repo = Path(args.repo).resolve()  # this run only; a relative path means the cwd
    try:
        outcome = run_pipeline(Path(args.request), settings)
    except FactoryError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # the run log and report already record the failure
        print(f"error: run failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(f"verdict: {outcome.verdict}")
    print(f"run dir: {outcome.paths.run_dir}")
    print(f"report: {outcome.paths.report}")
    if outcome.verdict == "no_progress":
        print("warning: no_progress: the coder made no verified progress; nothing was delivered", file=sys.stderr)
        return 2
    return 0 if outcome.verdict in ("full_green", "partial") else 1


def cmd_eval(args: argparse.Namespace) -> int:
    from factory.evals import run_evals

    settings = load_settings(ROOT / "factory.toml")
    try:
        rows = run_evals(settings, args.only)
    except (FactoryError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0 if all(r.verdict != "error" for r in rows) else 1


class UIHandler(BaseHTTPRequestHandler):
    """Serves the status page at `/` and the reporter's latest snapshot at `/status.json`."""

    def __init__(self, *args, index: Path, status: Path, **kwargs):
        self.index, self.status = index, status
        super().__init__(*args, **kwargs)

    def do_GET(self) -> None:
        route = self.path.split("?", 1)[0]
        if route in ("/", "/index.html"):
            self._send(self.index.read_bytes(), "text/html; charset=utf-8")
        elif route == "/status.json":
            try:
                body = self.status.read_bytes()
            except OSError:  # no run yet, or the reporter is replacing the file
                body = b"{}"
            self._send(body, "application/json")
        else:
            self._send(b"{}", "application/json", code=404)

    def _send(self, body: bytes, content_type: str, code: int = 200) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args) -> None:  # keep the terminal quiet
        pass


def make_ui_server(settings, port: int) -> ThreadingHTTPServer:
    handler = partial(UIHandler, index=ROOT / "ui" / "index.html", status=settings.runs_root / "latest-status.json")
    return ThreadingHTTPServer(("127.0.0.1", port), handler)


def cmd_ui(args: argparse.Namespace) -> int:
    server = make_ui_server(load_settings(ROOT / "factory.toml"), args.port)
    print(f"status page: http://127.0.0.1:{server.server_address[1]}/")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="factory")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("setup", help="clone TinyDB v4.9.0 and run its test suite").set_defaults(func=cmd_setup)
    sub.add_parser("proxy", help="run the LiteLLM proxy in the foreground").set_defaults(func=cmd_proxy)
    run = sub.add_parser("run", help="run the pipeline on a feature request")
    run.add_argument("--request", required=True, help="path to the request markdown file")
    run.add_argument("--coder", choices=["openhands", "aider"], help="override the coder for this run")
    run.add_argument("--repo", help="target repo for this run (overrides target_repo in factory.toml)")
    run.set_defaults(func=cmd_run)
    ev = sub.add_parser("eval", help="run the eval requests and score them with the hidden tests")
    ev.add_argument("--only", nargs="+", metavar="STEM", help="run only these request stems, e.g. 01-pluck")
    ev.set_defaults(func=cmd_eval)
    ui = sub.add_parser("ui", help="serve the status page on 127.0.0.1")
    ui.add_argument("--port", type=int, default=8765)
    ui.set_defaults(func=cmd_ui)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
