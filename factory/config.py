"""Factory settings, loaded from factory.toml."""

import os
import re
import sys
import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, model_validator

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
    reporter_interval_s: int = 60
    coder_timeout_s: int = 300
    test_timeout_s: int = 600  # one pytest run (baseline, verify, scoring)
    run_budget_s: int = 2400  # wall-clock budget for a whole run; checked between coder tasks and loops
    test_cmd: list[str] = ["{python}", "-m", "pytest", "-q", "-p", "no:cacheprovider"]
    lint_cmd: list[str] = []
    checklist: Path = Path("checklists/standards.md")

    @model_validator(mode="after")
    def _substitute_python(self) -> "Settings":
        self.test_cmd = [sys.executable if a == "{python}" else a for a in self.test_cmd]
        return self


_PATH_FIELDS = ("runs_root", "target_repo", "checklist")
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
        if not _on_windows() and _DRIVE_LETTER.match(str(value)):
            raise FactoryError(
                f"{name} = {str(value)!r} is a Windows drive-letter path but this host is not Windows; "
                "use a relative path in factory.toml (relative to its folder) or set FACTORY_RUNS_ROOT"
            )
        if not value.is_absolute():
            setattr(settings, name, base / value)
    return settings
