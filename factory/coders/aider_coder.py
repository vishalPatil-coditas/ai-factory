"""Aider coder. Stub until Task 8."""

from pathlib import Path

from factory.coders.base import CoderAdapter, CoderResult
from factory.config import Settings
from factory.events import RunLog
from factory.schemas import Plan, Task


class AiderCoder(CoderAdapter):
    def __init__(self, settings: Settings, log: RunLog):
        self.settings = settings
        self.log = log

    def run(self, task: Task, plan: Plan, repo: Path, feedback: str | None) -> CoderResult:
        raise NotImplementedError("AiderCoder is implemented in Task 8")
