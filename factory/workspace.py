"""Git plumbing for run workspaces: clone, commit, reset, diff, snapshot."""

import os
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from factory.errors import FactoryError


@dataclass
class RunPaths:
    run_dir: Path
    repo: Path
    events: Path
    status: Path
    report: Path
    plan: Path
    context: Path
    state: Path | None = None
    problem: Path | None = None
    features: Path | None = None
    rules: Path | None = None

    def __post_init__(self) -> None:
        # derived from run_dir unless given, so older positional constructions keep working
        self.state = self.state or self.run_dir / "state.json"
        self.problem = self.problem or self.run_dir / "problem.md"
        self.features = self.features or self.run_dir / "features.json"
        self.rules = self.rules or self.run_dir / "RULES.md"


_RUN_EXCLUDES = ("__pycache__/", "*.pyc", "*.pyo", ".pytest_cache/")


def _git(cwd: Path, *args: str, env: dict[str, str] | None = None) -> str:
    """Run git; `env` entries are added to the inherited environment."""
    cmd = ["git", *args]
    try:
        result = subprocess.run(
            cmd,
            cwd=cwd,
            env={**os.environ, **env} if env else None,
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except subprocess.CalledProcessError as exc:
        raise FactoryError(
            f"git command failed: {' '.join(cmd)} (cwd={cwd}): {(exc.stderr or '').strip()}"
        ) from exc
    except OSError as exc:
        raise FactoryError(f"cannot run git ({' '.join(cmd)}, cwd={cwd}): {exc}") from exc
    return result.stdout


def create_run(src_repo: Path, runs_root: Path, run_id: str, git_name: str = "factory",
               git_email: str = "factory@localhost") -> RunPaths:
    run_dir = runs_root / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    repo = run_dir / "repo"
    _git(run_dir, "clone", "-c", "core.autocrlf=false", str(src_repo), str(repo))
    _git(repo, "remote", "remove", "origin")
    _git(repo, "config", "core.autocrlf", "false")
    _git(repo, "config", "user.name", git_name)  # every commit of the run is the factory's own
    _git(repo, "config", "user.email", git_email)
    # Build artifacts must never be committed or shown in diffs, even without a .gitignore.
    exclude = repo / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    with exclude.open("a", encoding="utf-8", newline="\n") as f:
        f.write("\n" + "\n".join(_RUN_EXCLUDES) + "\n")
    return run_paths(run_dir)


def run_paths(run_dir: Path) -> RunPaths:
    """The standard file layout of a run directory (nothing is created)."""
    run_dir = Path(run_dir)
    return RunPaths(
        run_dir=run_dir,
        repo=run_dir / "repo",
        events=run_dir / "events.jsonl",
        status=run_dir / "status.json",
        report=run_dir / "report.md",
        plan=run_dir / "plan.json",
        context=run_dir / "CONTEXT.md",
    )


def head(repo: Path) -> str:
    return _git(repo, "rev-parse", "HEAD").strip()


def commit_all(repo: Path, message: str) -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "--no-verify", "--allow-empty", "-m", message)
    return head(repo)


def commit_paths(repo: Path, paths: list[str], message: str) -> str:
    """Commit only `paths` (edits and deletions); the rest of the working tree stays uncommitted."""
    _git(repo, "add", "-A", "--", *paths)
    _git(repo, "commit", "--no-verify", "-m", message, "--", *paths)
    return head(repo)


def reset_hard(repo: Path, sha: str) -> None:
    _git(repo, "reset", "--hard", sha)
    _git(repo, "clean", "-fd")


def _untracked(repo: Path) -> list[str]:
    out = _git(repo, "ls-files", "--others", "--exclude-standard", "-z")
    return [p for p in out.split("\0") if p]


def changed_files(repo: Path, base: str) -> list[str]:
    tracked = _git(repo, "diff", "--name-only", "--no-renames", "-z", base).split("\0")
    files = {p for p in tracked if p} | set(_untracked(repo))
    return sorted(Path(p).as_posix() for p in files)


def diff_text(repo: Path, base: str) -> str:
    untracked = _untracked(repo)
    if untracked:
        _git(repo, "add", "-N", "--", *untracked)
    return _git(repo, "diff", base)


def snapshot(repo: Path) -> tuple[str, str]:
    return head(repo), _git(repo, "status", "--porcelain")


def new_run_id(request_path: Path) -> str:
    return f"{datetime.now():%Y%m%d-%H%M%S}-{request_path.stem}"
