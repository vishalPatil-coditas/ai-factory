"""Bring up what the repo's tests need before the baseline run: `.env` files, Docker Compose services, the database.

A web app + API + PostgreSQL repo has API tests that need a running database. Without one the baseline fails, and the
factory either rejects the stack or counts every API test as broken. Done once, after the dependencies are installed
(the database scripts use them) and before the first test run:

1. Every `.env.example` (repo root and up to two folders down, outside node_modules) is copied to `.env` beside it
   when that `.env` does not exist. Only the example's own values; nothing from the factory's environment.
2. With a compose file at the root and `services` on: `docker compose up -d --wait`.
3. The database scripts: `db_setup_cmds` from factory.toml when set, else the first of the root package.json scripts
   `db:reset` / `db:setup`, else `db:migrate` then `db:seed` (each one that exists), run with the repo's package
   manager. A failing step is logged; the baseline then shows what still works. Only the first of them (the reset,
   setup or migrate) is required: a seed only loads sample data, and a broken one (run 20261212-113937: its script
   was missing from the repo) must not stop a run.

A compose file whose ports are already taken usually means the operator's own copy of the services is running (the
same database, under another compose project): the half-created containers are removed (`down`) and the database
steps decide whether the database is reachable.

Every step is logged as one `services` event; nothing here raises. `ensure` wraps the steps for the run's start: when
one fails, the API tests would fail at the baseline and be counted as already broken, so the run cannot protect them
(and a pre-existing test failing at the freeze costs points). It asks the operator instead: `retry` (after fixing it,
e.g. starting Docker) or `continue` without the services; no answer, or questions switched off, stops the run.
"""

import shutil
import subprocess
from pathlib import Path

from factory.schemas import Question
from factory.stacks import pnpm_scripts

COMPOSE_FILES = ("compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml")
RESET_SCRIPTS = ("db:reset", "db:setup")
STEP_SCRIPTS = ("db:migrate", "db:seed")
TAIL_CHARS = 800
PORT_TAKEN = ("port is already allocated", "address already in use")
MAX_ASKS = 3  # questions about one failure before the run stops
GO_ON = ("continue", "skip", "go on", "ignore")


def env_files(repo: Path) -> list[str]:
    """Copy each .env.example to .env where none exists; the repo-relative paths written."""
    written = []
    for example in sorted(repo.glob("**/.env.example")):
        rel = example.relative_to(repo)
        if len(rel.parts) > 3 or "node_modules" in rel.parts:
            continue
        target = example.with_name(".env")
        if not target.exists():
            shutil.copyfile(example, target)
            written.append(target.relative_to(repo).as_posix())
    exclude = repo / ".git" / "info" / "exclude"
    if written and exclude.parent.is_dir():  # a .env the factory wrote is never committed, gitignored or not
        with exclude.open("a", encoding="utf-8", newline="\n") as f:
            f.write("".join(f"/{rel}\n" for rel in written))
    return written


def compose_file(repo: Path) -> str | None:
    return next((name for name in COMPOSE_FILES if (repo / name).is_file()), None)


def package_manager(repo: Path) -> str:
    if (repo / "pnpm-lock.yaml").exists() or (repo / "pnpm-workspace.yaml").exists():
        return "pnpm"
    if (repo / "yarn.lock").exists():
        return "yarn"
    return "npm"


def db_commands(repo: Path, configured: list[list[str]]) -> list[list[str]]:
    if configured:
        return [list(c) for c in configured if c]
    scripts = pnpm_scripts(repo)
    manager = package_manager(repo)
    reset = next((name for name in RESET_SCRIPTS if name in scripts), None)
    names = [reset] if reset else [name for name in STEP_SCRIPTS if name in scripts]
    return [[manager, "run", name] for name in names]


def _run(cmd: list[str], repo: Path, timeout_s: int, run) -> tuple[bool, str]:
    try:
        done = run(cmd, cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace",
                   timeout=timeout_s, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"{type(exc).__name__}: {exc}"
    return done.returncode == 0, ((done.stdout or "") + (done.stderr or ""))[-TAIL_CHARS:]


def prepare(repo: Path, settings, log, run=subprocess.run) -> dict:
    """Steps 1-3 above. Returns (and logs as `services`) what was done and whether each command worked."""
    repo = Path(repo)
    record: dict = {"env_files": [], "compose": None, "db": []}
    try:
        record["env_files"] = env_files(repo)
    except OSError as exc:
        record["env_error"] = str(exc)[:300]
    compose = compose_file(repo)
    if compose and settings.services:
        cmd = ["docker", "compose", "-f", compose, "up", "-d", "--wait"]
        ok, tail = _run(cmd, repo, settings.services_timeout_s, run)
        record["compose"] = {"cmd": cmd, "ok": ok, **({} if ok else {"tail": tail})}
        if not ok and any(text in tail.lower() for text in PORT_TAKEN):
            record["compose"]["running_elsewhere"] = True  # the operator's own services hold the ports
            _run(["docker", "compose", "-f", compose, "down"], repo, settings.services_timeout_s, run)
    for index, cmd in enumerate(db_commands(repo, settings.db_setup_cmds) if settings.services else []):
        ok, tail = _run(cmd, repo, settings.services_timeout_s, run)
        required = index == 0 or bool(settings.db_setup_cmds)
        record["db"].append({"cmd": cmd, "ok": ok, **({} if ok else {"tail": tail, "required": required})})
        if not ok:
            break
    log.log("stack", "services", **record)
    return record


def failed_step(record: dict) -> str:
    """"" when every step worked, else the first one that failed and the end of its output."""
    compose = record.get("compose")
    steps = [compose] if compose and not compose.get("running_elsewhere") else []
    for step in [*steps, *(record.get("db") or [])]:
        if not step.get("ok") and step.get("required", True):
            tail = " ".join(str(step.get("tail", "")).split())[-400:]
            return f"`{' '.join(step.get('cmd') or [])}` failed: {tail}"
    return ""


def ensure(repo: Path, settings, log, ask, run=subprocess.run) -> bool:
    """`prepare`, and when a step fails ask whether to retry or go on without it. False: stop the run."""
    for attempt in range(1, MAX_ASKS + 1):
        failure = failed_step(prepare(repo, settings, log, run))
        if not failure:
            return True
        question = Question(
            id=f"services-{attempt}", default_assumption="", blocking=True,
            question=(f"The database or services the tests need did not start: {failure} "
                      "Fix it (for example start Docker) and answer `retry`, or answer `continue` to go on without "
                      "them: tests that need the database then count as already failing, and the factory cannot "
                      "protect them."))
        answer = " ".join((ask(question) or "").split()).lower() if ask is not None else ""
        log.log("stack", "services_failed", attempt=attempt, failure=failure[:600], answer=answer[:100])
        if not answer:
            return False
        if answer.startswith(GO_ON):
            return True
    return False
