"""Command line entry point: `factory setup`, `proxy`, `run`, `resume`, `eval`, `ui`, `floor-mock`."""

import argparse
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse

from factory.approval import SPEC_FILE, read_request
from factory.coders.base import child_env
from factory.config import load_settings
from factory.envfile import parse_env_file
from factory.errors import FactoryError
from factory.intake import is_url, redact_url
from factory.runner import apply_overrides, resume_run, run_problem
from factory.sizes import SIZES
from factory.stack_setup import install
from factory.stacks import BUILTIN, render_cmd
from factory.verifier import run_tests
from factory.workspace import _git

ROOT = Path(__file__).resolve().parent.parent
TINYDB_URL = "https://github.com/msiemens/tinydb"
TINYDB_TAG = "v4.9.0"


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
    return setup_ts_shop(settings)


def setup_ts_shop(settings) -> int:
    """Prepare `workspace/ts-shop` (the TypeScript practice repo) and run its tests once through `node-jest`."""
    source = ROOT / "evals" / "repos" / "ts-shop"
    if shutil.which("npm") is None:
        print("TypeScript practice repo skipped: npm is not on PATH (install Node.js 20+ to prepare ts-shop)")
        return 0
    if not source.is_dir():
        print(f"TypeScript practice repo skipped: {source} does not exist")
        return 0
    dest = settings.workspace_root / "ts-shop"
    if not (dest / ".git").exists():
        shutil.copytree(source, dest, ignore=shutil.ignore_patterns("node_modules"), dirs_exist_ok=True)
        _git(dest, "init")
        _git(dest, "add", "-A")
        _git(dest, "-c", "user.name=factory", "-c", "user.email=factory@localhost", "commit", "--no-verify",
             "-m", "ts-shop: initial state")
    profile = BUILTIN["node-jest"]
    ok, output = install(dest, profile, settings.install_timeout_s)  # `npm ci`, then jest-junit (not saved)
    if not ok:  # no usable lockfile or a stale one: a plain install
        fallback = profile.model_copy(update={"install_cmds": [["npm", "install"], *profile.install_cmds[1:]]})
        ok, output = install(dest, fallback, settings.install_timeout_s)
    if not ok:
        print(f"ts-shop: npm install failed:\n{output[-2000:]}", file=sys.stderr)
        return 1
    with tempfile.TemporaryDirectory() as tmp:
        result = run_tests(dest, profile, Path(tmp) / "junit.xml", settings.test_timeout_s)
    print(f"ts-shop tests: passed={len(result.passed)} failed={len(result.failed)}")
    if result.crashed or result.failed or not result.passed:
        print(result.output[-2000:], file=sys.stderr)
        return 1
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
            f"{env_file} not found. Copy .env.example to .env and set OPENROUTER_API_KEY (and AIFWD_API_BASE and AIFWD_API_KEY for the last fallback).",
            file=sys.stderr,
        )
        return 1
    values = parse_env_file(env_file)
    openrouter_key = values.get("OPENROUTER_API_KEY")  # every alias in litellm.yaml runs on it
    if not openrouter_key:
        print("OPENROUTER_API_KEY is missing or empty in .env; every model in litellm.yaml needs it", file=sys.stderr)
        return 1
    aifwd_key, aifwd_base = values.get("AIFWD_API_KEY"), values.get("AIFWD_API_BASE")
    if not (aifwd_key and aifwd_base):
        print("warning: AIFWD_API_KEY or AIFWD_API_BASE is missing or empty in .env; the last fallback model is off",
              file=sys.stderr)
        # with no base URL LiteLLM would send that fallback's requests to OpenAI: a closed local port refuses them
        aifwd_key, aifwd_base = "not-set", "http://127.0.0.1:9/v1"
    # UTF-8 mode: the litellm startup banner has non-cp1252 characters (crashes on Windows when output is redirected).
    env = {**os.environ, "OPENROUTER_API_KEY": openrouter_key, "AIFWD_API_KEY": aifwd_key,
           "AIFWD_API_BASE": aifwd_base, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    try:
        return subprocess.run(
            [litellm, "--config", str(ROOT / "litellm.yaml"), "--host", "127.0.0.1", "--port", str(port)],
            check=False,
            env=env,
        ).returncode
    except KeyboardInterrupt:
        return 0


def split_command(text: str, windows: bool | None = None) -> list[str]:
    """Split a `--test-cmd` string into tokens. POSIX `shlex` treats a backslash as an escape and would eat the
    separators of a Windows path, so on Windows the split is non-POSIX and surrounding quotes are stripped."""
    windows = os.name == "nt" if windows is None else windows
    if not windows:
        return shlex.split(text)
    tokens = shlex.split(text, posix=False)
    return [t[1:-1] if len(t) >= 2 and t[0] == t[-1] and t[0] in "\"'" else t for t in tokens]


def _print_outcome(outcome) -> int:
    print(f"verdict: {outcome.verdict}")
    print(f"run dir: {outcome.paths.run_dir}")
    print(f"report: {outcome.paths.report}")
    if outcome.delivery_branch:
        print(f"delivery branch: {outcome.delivery_branch}")
    elif outcome.verdict in ("full_green", "partial"):
        repo = getattr(outcome.paths, "repo", "the run copy")
        print(f"warning: the branch delivery failed; the code is in the run copy: {repo}", file=sys.stderr)
    if outcome.verdict == "no_progress":
        print("warning: no_progress: the coder made no verified progress; nothing was delivered", file=sys.stderr)
        return 2
    if outcome.verdict == "already_satisfied":
        print("note: already_satisfied: the code already does what the problem asks; nothing was changed")
        return 0
    note = getattr(outcome, "note", "")
    if outcome.verdict == "needs_input" and note:
        print(f"warning: needs_input: nothing was built. {note}", file=sys.stderr)
    elif outcome.verdict == "needs_input" and (read_request(outcome.paths.run_dir) or {}).get("state") == "open":
        run_id = outcome.paths.run_dir.name
        print(f"warning: needs_input: nobody approved the plan in time, so nothing was built. Read "
              f"{outcome.paths.run_dir / SPEC_FILE}, then `factory approve {run_id}` (or add `--change FILE`) and "
              f"`factory resume {run_id}`", file=sys.stderr)
    elif outcome.verdict == "needs_input":
        print("warning: needs_input: the run stopped for an answer it did not get (the problem does not match the "
              "code, or the database did not start); see the report",
              file=sys.stderr)
    return 0 if outcome.verdict in ("full_green", "partial") else 1


def _guarded(fn) -> int:
    try:
        return _print_outcome(fn())
    except FactoryError as exc:
        print(f"error: {redact_url(str(exc))}", file=sys.stderr)  # git errors quote the repo URL, credentials and all
        return 1
    except KeyboardInterrupt:  # state.json keeps the run resumable
        print("interrupted: continue with `factory resume <run id>` (the run folder name)", file=sys.stderr)
        return 130
    except Exception as exc:  # the run log and report already record the failure
        print(f"error: run failed: {type(exc).__name__}: {redact_url(str(exc))}", file=sys.stderr)
        return 1


def cmd_run(args: argparse.Namespace) -> int:
    settings = load_settings(ROOT / "factory.toml")
    overrides: dict = {}  # this run only (factory.toml is untouched); saved in state.json for `factory resume`
    if args.coder:
        overrides["coder"] = args.coder
    if args.stack:
        overrides["stack"] = args.stack
    if args.test_cmd:
        overrides["test_cmd"] = split_command(args.test_cmd)
    if args.push:
        overrides["push"] = True
    if args.merge:
        overrides["merge"] = True
    if getattr(args, "push_main", False):
        overrides.update(push=True, push_target="main")
    if args.deploy:
        overrides["deploy"] = True
    if args.no_questions:
        overrides["ask_questions"] = False
    if args.approval:
        overrides["approval"] = args.approval
    if args.size:
        overrides["size"] = args.size
    if args.team:
        overrides["team_name"] = args.team
    apply_overrides(settings, overrides)
    if settings.approval == "required" and not settings.ask_questions:
        print("error: --approval waits for a person and --no-questions says nobody is there; use one of them "
              "(approval = \"required\" in factory.toml and --size large count too: add --approval off)",
              file=sys.stderr)
        return 2
    if settings.merge and settings.push_target == "main":
        print("error: --merge is for the PR flow; with push_target = main the run pushes to main itself",
              file=sys.stderr)
        return 2
    if settings.merge and not settings.push:
        print("error: --merge needs --push (the PR to merge only exists once the branch is pushed)", file=sys.stderr)
        return 2
    if settings.deploy and not settings.merge:
        print("error: --deploy needs --merge (a deploy runs on the merged code)", file=sys.stderr)
        return 2
    source = args.repo or str(settings.target_repo)
    if not is_url(source):
        source = str(Path(source).resolve())  # a relative path means the cwd
    return _guarded(lambda: run_problem(Path(args.problem), source, settings, ref=args.ref, run_id=args.run_id,
                                       overrides=overrides))


def cmd_resume(args: argparse.Namespace) -> int:
    settings = load_settings(ROOT / "factory.toml")
    return _guarded(lambda: resume_run(args.run_id, settings))


def cmd_change(args: argparse.Namespace) -> int:
    from factory.changes import submit_change

    settings = load_settings(ROOT / "factory.toml")
    run_dir = settings.runs_root / args.run_id
    if not (run_dir / "state.json").exists():
        print(f"no run {args.run_id!r} in {settings.runs_root}", file=sys.stderr)
        return 1
    try:
        name = submit_change(run_dir, Path(args.file).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"change not queued: {exc}", file=sys.stderr)
        return 1
    print(f"queued {name}: the run plans it as soon as its current feature ends (a stopped run: on Resume)")
    return 0


def cmd_approve(args: argparse.Namespace) -> int:
    from factory.approval import save_decision

    settings = load_settings(ROOT / "factory.toml")
    run_dir = settings.runs_root / args.run_id
    if not (run_dir / "state.json").exists():
        print(f"no run {args.run_id!r} in {settings.runs_root}", file=sys.stderr)
        return 1
    request = read_request(run_dir) or {}
    try:
        note = Path(args.change).read_text(encoding="utf-8") if args.change else ""
        save_decision(run_dir, request.get("digest", ""), "change" if args.change else "approve", note, args.by or "")
    except (OSError, ValueError) as exc:
        print(f"decision not saved: {exc}", file=sys.stderr)
        return 1
    print(f"{'changes asked for on' if args.change else 'approved'} plan {request['round']} of {args.run_id} "
          f"({run_dir / SPEC_FILE}); a stopped run goes on with `factory resume {args.run_id}`")
    return 0


def cmd_eval(args: argparse.Namespace) -> int:
    from factory.evals import run_evals

    settings = load_settings(ROOT / "factory.toml")
    try:
        rows = run_evals(settings, args.only)
    except (FactoryError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0 if all(r.verdict != "error" for r in rows) else 1


def cmd_ui(args: argparse.Namespace) -> int:
    from factory.ui_server import make_server

    if args.host not in ("127.0.0.1", "localhost", "::1"):
        print(f"warning: {args.host} exposes the control screen, which has no login and can start runs, "
              "to everyone who can reach this machine; use it only on a trusted network", file=sys.stderr)
    server = make_server(load_settings(ROOT / "factory.toml"), host=args.host, port=args.port)
    print(f"control screen: http://{args.host}:{server.server_address[1]}/")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def _raise_keyboard_interrupt(signum, frame) -> None:
    raise KeyboardInterrupt


def main(argv: list[str] | None = None) -> int:
    """Parse and run; SIGTERM (what the UI's Stop sends first) ends the run like Ctrl-C: children killed, resumable."""
    try:
        previous = signal.signal(signal.SIGTERM, _raise_keyboard_interrupt)
    except (ValueError, OSError):  # not the main thread
        previous = None
    try:
        return _main(argv)
    finally:
        if previous is not None:
            signal.signal(signal.SIGTERM, previous)


def cmd_floor_mock(args) -> int:
    from factory.floor_mock import parse_tokens, serve

    return serve(args.host, args.port, parse_tokens(args.token))


def _main(argv: list[str] | None) -> int:
    parser = argparse.ArgumentParser(prog="factory")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("setup", help="clone TinyDB v4.9.0 and prepare the ts-shop practice repo, running the tests of each").set_defaults(func=cmd_setup)
    sub.add_parser("proxy", help="run the LiteLLM proxy in the foreground").set_defaults(func=cmd_proxy)
    run = sub.add_parser("run", help="turn a problem statement into features and build them in a repo")
    run.add_argument("--problem", "--request", dest="problem", required=True,
                     help="path to the problem statement (markdown); --request is an alias")
    run.add_argument("--repo", help="git URL or local path (default: target_repo in factory.toml)")
    run.add_argument("--ref", help="branch, tag or sha to start from")
    run.add_argument("--stack", help="stack profile name (default: detect)")
    run.add_argument("--test-cmd", help='test command, e.g. "npm test"; use {junit} for the JUnit report path')
    run.add_argument("--coder", choices=["openhands", "aider"], help="override the coder for this run")
    run.add_argument("--push", action="store_true", help="push factory/<run_id> to the repo URL after each feature")
    run.add_argument("--push-main", action="store_true",
                     help="push factory/<run_id>, then fast-forward main to the last green commit (no PR, no merge)")
    run.add_argument("--merge", action="store_true",
                     help="merge the PR when every gate and the repo's checks pass; needs --push")
    run.add_argument("--deploy", action="store_true",
                     help="run the repo's deploy workflow after the merge; needs --merge")
    run.add_argument("--no-questions", action="store_true", help="do not wait for answers; use the assumptions")
    run.add_argument("--approval", nargs="?", const="required", choices=["required", "off"],
                     help="show the plan and wait for a person before building (overrides approval in factory.toml)")
    run.add_argument("--size", choices=list(SIZES),
                     help="how much planning and time: fix (one feature, 1 h, no approval), standard (what "
                          "factory.toml says) or large (up to 8 features, 6 h, a person approves the plan)")
    run.add_argument("--run-id", help="name of the run folder (default: timestamp and problem file name)")
    run.add_argument("--team", help="team name for the status report")
    run.set_defaults(func=cmd_run)
    res = sub.add_parser("resume", help="continue a stopped run from its last green commit")
    res.add_argument("run_id")
    res.set_defaults(func=cmd_resume)
    ch = sub.add_parser("change", help="send a change request to a run; it is built as extra features")
    ch.add_argument("run_id")
    ch.add_argument("file", help="the change request as a text or markdown file")
    ch.set_defaults(func=cmd_change)
    ap = sub.add_parser("approve", help="approve the plan a run is waiting with, or ask for changes to it")
    ap.add_argument("run_id")
    ap.add_argument("--change", metavar="FILE", help="do not approve: ask for the changes in this text file")
    ap.add_argument("--by", metavar="NAME", help="your name for the report (written down, not checked)")
    ap.set_defaults(func=cmd_approve)
    ev = sub.add_parser("eval", help="run the eval requests and score them with the hidden tests")
    ev.add_argument("--only", nargs="+", metavar="STEM", help="run only these request stems, e.g. 01-pluck")
    ev.set_defaults(func=cmd_eval)
    ui = sub.add_parser("ui", help="serve the control screen (default 127.0.0.1:8765)")
    ui.add_argument("--host", default="127.0.0.1", help="interface to bind; use 0.0.0.0 to show it on another laptop")
    ui.add_argument("--port", type=int, default=8765)
    ui.set_defaults(func=cmd_ui)
    fm = sub.add_parser("floor-mock", help="run a local Factory Floor receiver with a live page (default :8787)")
    fm.add_argument("--host", default="127.0.0.1", help="interface to bind; 0.0.0.0 to reach it from another laptop")
    fm.add_argument("--port", type=int, default=8787)
    fm.add_argument("--token", action="append", metavar="[TEAM=]TOKEN",
                    help="accepted token, repeatable; a bare token is team promptstorm (default: dev-token)")
    fm.set_defaults(func=cmd_floor_mock)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
