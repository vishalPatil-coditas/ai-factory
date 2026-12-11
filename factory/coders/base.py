"""Coder adapter interface, the coder prompt, and subprocess helpers."""

import os
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

from factory.config import Settings
from factory.proc import ProcessOutcome, is_secret_env_name, kill_tree as _kill_tree, run_with_timeout  # noqa: F401
from factory.prompts import bullets, load
from factory.schemas import Plan, Task

LOG_TAIL_CHARS = 4000

# A model-provider error that waiting does not fix: a rate limit (the proxy has already retried it) or a request
# larger than the model's per-minute token limit. Only Aider's own error lines count, never the model's text, so
# a feature about rate limiting cannot stop its own Coder.
PROVIDER_ERROR = re.compile(
    r"^\s*litellm\.(RateLimitError|ContextWindowExceededError)\b"
    r"|^\s*litellm\.\w+Error\b.*(rate[ _-]?limit|\b429\b|\b413\b|too large|tokens per minute|quota)"
    r"|^\s*The API provider has rate limited you",
    re.IGNORECASE,
)


@dataclass
class CoderResult:
    ok: bool
    timed_out: bool
    log_tail: str
    provider_error: str = ""  # the provider error line the Coder was stopped at, else ""


class CoderAdapter(ABC):
    # Extra read-only context such as the run's RULES.md (set by the run; Aider passes each as --read).
    # Assign a new list to an instance; never mutate this shared default.
    read_files: list[Path] = []
    # The feature's visible test files (never the hold-out ones), set per feature by the orchestrator once they are
    # committed; read-only for the Coder (Aider passes each as --read). Same rule: assign, never mutate.
    test_files: list[Path] = []

    @abstractmethod
    def run(self, task: Task, plan: Plan, repo: Path, feedback: str | None) -> CoderResult:
        """Implement `task` in `repo`; `feedback` carries failures from the previous attempt."""


def _shown(path: Path, repo: Path | None) -> str:
    """`path` relative to `repo` (forward slashes) when it is inside it, else as given."""
    if repo is not None:
        try:
            return Path(path).relative_to(repo).as_posix()
        except ValueError:
            pass
    return str(path)


def coder_prompt(task: Task, plan: Plan, feedback: str | None, read_files: list[Path] | None = None,
                 test_files: list[Path] | None = None, repo: Path | None = None) -> str:
    tests = (
        "Make these tests pass (read-only, do not edit):\n"
        + "\n".join(f"- {_shown(p, repo)}" for p in test_files) + "\n\n"
        if test_files else ""
    )
    rules = (
        "Follow the repository and organiser rules in these read-only files:\n"
        + "\n".join(f"- {p}" for p in read_files) + "\n\n"
        if read_files else ""
    )
    return load(
        "coder",
        description=task.description,
        summary=plan.summary,
        criteria=bullets(plan.acceptance_criteria),
        contract=bullets(plan.contract),
        files=bullets(task.files),
        tests=tests,
        rules=rules,
        feedback=f"Feedback from the previous attempt (fix these problems):\n{feedback}\n\n" if feedback else "",
    )


def child_env(settings: Settings, extra: dict[str, str]) -> dict[str, str]:
    """Environment for child processes: no API keys inherited, only what `extra` adds."""
    env = {k: v for k, v in os.environ.items() if k != "GROQ_API_KEY" and not is_secret_env_name(k)}
    env.update(extra)
    return env
