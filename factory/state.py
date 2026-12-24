"""Run state (`run_dir/state.json`): what `factory resume` needs to continue a run."""

from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ValidationError

from factory.errors import FactoryError
from factory.fsutil import write_atomic
from factory.stacks import StackProfile

STATE_FILE = "state.json"


class FeatureState(BaseModel):
    id: str
    title: str
    status: Literal["pending", "running", "done", "partial", "failed", "satisfied", "skipped"] = "pending"
    depends_on: list[str] = []  # the features this one needs; it is `skipped` when one of them was not built
    attempts: int = 0
    start_sha: str | None = None
    end_sha: str | None = None
    new_passed: int = 0
    new_total: int = 0
    holdout_passed: int = 0
    holdout_total: int = 0
    reviewer_approved: bool | None = None
    summary: str = ""
    dropped_tests: list[str] = []  # factory test files a partial attempt removed because they still failed
    dropped_test_names: list[str] = []  # the failing tests in them


class RunState(BaseModel):
    run_id: str
    problem_path: str
    repo_source: str
    pristine: str
    url: str | None
    ref: str | None
    profile: StackProfile | None = None
    build_note: str = ""  # why the run has no build check, when the start found no build that works
    start_sha: str = ""
    last_green_sha: str = ""
    delivery_branch: str = ""
    pr_number: int | None = None  # the pull request opened for the delivery branch
    pr_url: str = ""
    features: list[FeatureState] = []
    verdict: str | None = None
    size: str = "standard"  # the size the run started with, whether a flag or factory.toml chose it
    overrides: dict[str, Any] = {}  # CLI flags (--push, --coder, ...) re-applied by `factory resume`
    # tests retired because a change replaced the behaviour they check: {name, tests, sha, feature, reason}
    superseded: list[dict[str, Any]] = []
    # every decision a person made on a plan: {name ("problem" or cr-...), action, digest, round, by, note, ts}
    approvals: list[dict[str, Any]] = []
    replan_note: str = ""  # changes asked for that no plan includes yet: a resumed run plans again first


def load_state(run_dir: Path) -> RunState:
    path = Path(run_dir) / STATE_FILE
    try:
        return RunState.model_validate_json(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise FactoryError(f"cannot read {path}: {exc}") from exc
    except (ValidationError, ValueError) as exc:
        raise FactoryError(f"{path} is not a valid run state: {exc}") from exc


def save_state(run_dir: Path, state: RunState) -> None:
    write_atomic(Path(run_dir) / STATE_FILE, state.model_dump_json(indent=2))
