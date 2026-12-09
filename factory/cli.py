"""Command line entry point: `factory setup`, `factory proxy`."""

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from factory.coders.base import child_env
from factory.config import load_settings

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


def cmd_setup(args: argparse.Namespace) -> int:
    settings = load_settings(ROOT / "factory.toml")
    repo = settings.target_repo
    if not repo.exists():
        repo.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "clone", TINYDB_URL, str(repo)], check=True)
        subprocess.run(["git", "-C", str(repo), "checkout", TINYDB_TAG], check=True)
    result = subprocess.run(
        settings.test_cmd, check=False, cwd=repo, capture_output=True, text=True, env=child_env(settings, {})
    )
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
            [litellm, "--config", str(ROOT / "litellm.yaml"), "--port", "4000"], check=False, env=env
        ).returncode
    except KeyboardInterrupt:
        return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="factory")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("setup", help="clone TinyDB v4.9.0 and run its test suite").set_defaults(func=cmd_setup)
    sub.add_parser("proxy", help="run the LiteLLM proxy in the foreground").set_defaults(func=cmd_proxy)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
