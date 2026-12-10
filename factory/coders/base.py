"""Coder adapter interface, the coder prompt, and subprocess helpers."""

import os
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

from factory.config import Settings
from factory.proc import ProcessOutcome, kill_tree as _kill_tree, run_with_timeout  # noqa: F401  (re-exported)
from factory.prompts import load
from factory.schemas import Plan, Task

LOG_TAIL_CHARS = 4000


@dataclass
class CoderResult:
    ok: bool
    timed_out: bool
    log_tail: str


class CoderAdapter(ABC):
    @abstractmethod
    def run(self, task: Task, plan: Plan, repo: Path, feedback: str | None) -> CoderResult:
        """Implement `task` in `repo`; `feedback` carries failures from the previous attempt."""


def coder_prompt(task: Task, plan: Plan, feedback: str | None) -> str:
    return load(
        "coder",
        description=task.description,
        summary=plan.summary,
        criteria="\n".join(f"- {c}" for c in plan.acceptance_criteria),
        files="\n".join(f"- {f}" for f in task.files),
        feedback=f"Feedback from the previous attempt (fix these problems):\n{feedback}\n" if feedback else "",
    )


def child_env(settings: Settings, extra: dict[str, str]) -> dict[str, str]:
    """Environment for child processes: no API keys inherited, only what `extra` adds."""
    env = {k: v for k, v in os.environ.items() if k != "GROQ_API_KEY" and not k.upper().endswith("_API_KEY")}
    env.update(extra)
    return env
