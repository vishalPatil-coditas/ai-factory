"""Factory settings, loaded from factory.toml."""

import sys
import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, model_validator


class Settings(BaseModel):
    runs_root: Path = Path("C:/Gen AI/factory-runs")
    target_repo: Path = Path("workspace/tinydb")
    proxy_url: str = "http://127.0.0.1:4000"
    proxy_key: str = "sk-factory-local"
    coder: Literal["openhands", "aider"] = "openhands"
    fix_loop_cap: int = 5
    test_writer_repairs: int = 2
    test_revision_after_loops: int = 2
    json_retries: int = 3
    reporter_interval_s: int = 60
    coder_timeout_s: int = 900
    test_cmd: list[str] = ["{python}", "-m", "pytest", "-q", "-p", "no:cacheprovider"]
    lint_cmd: list[str] = []
    checklist: Path = Path("checklists/standards.md")

    @model_validator(mode="after")
    def _substitute_python(self) -> "Settings":
        self.test_cmd = [sys.executable if a == "{python}" else a for a in self.test_cmd]
        return self


_PATH_FIELDS = ("runs_root", "target_repo", "checklist")


def load_settings(path: Path = Path("factory.toml")) -> Settings:
    """Load settings; relative paths resolve against the toml's folder."""
    path = Path(path)
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    settings = Settings(**data)
    base = path.resolve().parent
    for name in _PATH_FIELDS:
        value = getattr(settings, name)
        if not value.is_absolute():
            setattr(settings, name, base / value)
    return settings
