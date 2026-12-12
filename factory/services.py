"""Bring up what the repo's tests need before the baseline run: `.env` files, Docker Compose services, the database.

A web app + API + PostgreSQL repo has API tests that need a running database. Without one the baseline fails, and the
factory either rejects the stack or counts every API test as broken. Done once, after the dependencies are installed
(the database scripts use them) and before the first test run:

1. Every `.env.example` (repo root and up to two folders down, outside node_modules) is copied to `.env` beside it
   when that `.env` does not exist. Only the example's own values; nothing from the factory's environment.
2. With a compose file at the root and `services` on: `docker compose up -d --wait`.
3. The database scripts: `db_setup_cmds` from factory.toml when set, else the first of the root package.json scripts
   `db:reset` / `db:setup`, else `db:migrate` then `db:seed` (each one that exists), run with the repo's package
   manager. A failing step is logged; the baseline then shows what still works.

Every step is best effort and logged as one `services` event; nothing here raises.
"""

import shutil
import subprocess
from pathlib import Path

from factory.stacks import pnpm_scripts

COMPOSE_FILES = ("compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml")
RESET_SCRIPTS = ("db:reset", "db:setup")
STEP_SCRIPTS = ("db:migrate", "db:seed")
TAIL_CHARS = 800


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
    for cmd in db_commands(repo, settings.db_setup_cmds) if settings.services else []:
        ok, tail = _run(cmd, repo, settings.services_timeout_s, run)
        record["db"].append({"cmd": cmd, "ok": ok, **({} if ok else {"tail": tail})})
        if not ok:
            break
    log.log("stack", "services", **record)
    return record
