"""Factory settings, loaded from factory.toml."""

import os
import re
import sys
import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from factory.errors import FactoryError


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")  # a typo in factory.toml must fail loudly

    runs_root: Path = Path("../factory-runs")
    target_repo: Path = Path("workspace/tinydb")
    proxy_url: str = "http://127.0.0.1:4000"
    proxy_key: str = "sk-factory-local"
    coder: Literal["openhands", "aider"] = "openhands"
    fix_loop_cap: int = 5
    test_writer_repairs: int = 2
    test_revision_after_loops: int = 2
    json_retries: int = 3
    status_interval_s: int = 180
    coder_timeout_s: int = 300
    test_timeout_s: int = 600  # one test run (baseline, verify, scoring)
    install_timeout_s: int = 900  # one dependency install command
    run_budget_s: int = 10800  # wall-clock budget for a whole run
    feature_budget_s: int = 2400  # wall-clock budget for one feature; checked between coder tasks and loops
    stack: str = "auto"  # a profile name from factory.stacks, or "auto" to detect
    test_cmd: list[str] = []  # empty = use the stack profile's command
    lint_cmd: list[str] = []
    checklist: Path = Path("checklists/standards.md")
    question_timeout_s: int = 120
    ask_questions: bool = True
    status_export_path: Path | None = None
    team_name: str = "ai-factory"
    reviewer_max_rejections: int = 1
    max_features: int = 8
    retry_failed_features: bool = True
    push: bool = False
    build_check: bool = True  # build the finished code once at the end of a run (never changes the verdict)
    build_timeout_s: int = 600
    pr: bool = True  # with push: open (or update) a pull request for the delivery branch
    pr_review: bool = True  # post the factory's review as a comment on the pull request
    merge: bool = False  # squash-merge the pull request when every gate and the repo's checks pass (needs push)
    deploy: bool = False  # run the repo's deploy workflow after the merge (needs merge)
    deploy_workflow: str = ""  # workflow file name (deploy.yml) or name; empty = find one with "deploy" in it
    checks_timeout_s: int = 900
    deploy_timeout_s: int = 900
    pr_base: str = ""  # base branch of the pull request; empty = the run's --ref branch, else the default branch
    workspace_root: Path = Path("workspace")
    rules_dir: Path = Path("rules")
    standards_check: bool = True  # scan each green candidate for Coditas standards (Potato login, Sunset UI)
    prices_per_mtok: dict[str, float] = {}  # model alias -> USD per 1M tokens


_PATH_FIELDS = ("runs_root", "target_repo", "checklist", "workspace_root", "rules_dir", "status_export_path")
_DRIVE_LETTER = re.compile(r"^[A-Za-z]:[\\/]")


def _on_windows() -> bool:
    return sys.platform == "win32"


def load_settings(path: Path = Path("factory.toml")) -> Settings:
    """Load settings; relative paths resolve against the toml's folder."""
    path = Path(path)
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    settings = Settings(**data)
    runs_override = os.environ.get("FACTORY_RUNS_ROOT")
    if runs_override:
        settings.runs_root = Path(runs_override)
    base = path.resolve().parent
    for name in _PATH_FIELDS:
        value = getattr(settings, name)
        if value is None:
            continue
        if not _on_windows() and _DRIVE_LETTER.match(str(value)):
            raise FactoryError(
                f"{name} = {str(value)!r} is a Windows drive-letter path but this host is not Windows; "
                "use a relative path in factory.toml (relative to its folder) or set FACTORY_RUNS_ROOT"
            )
        if not value.is_absolute():
            setattr(settings, name, base / value)
    return settings
