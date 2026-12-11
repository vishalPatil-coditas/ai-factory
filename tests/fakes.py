"""Test doubles. Unit tests never touch the network."""

from collections.abc import Callable
from pathlib import Path

from factory.coders.base import CoderAdapter, CoderResult
from factory.llm import LLMClient
from factory.schemas import Plan, Task


class FakeLLM(LLMClient):
    """Pops canned replies keyed by the `agent` argument."""

    def __init__(self, replies: dict[str, list[str]]):
        self.replies = {agent: list(r) for agent, r in replies.items()}
        self.calls: list[tuple[str, str]] = []
        self.prompts: list[tuple[str, str]] = []  # (agent, text of every message)

    def complete(self, alias: str, messages: list[dict], agent: str) -> str:
        self.calls.append((alias, agent))
        self.prompts.append((agent, "\n".join(str(m.get("content", "")) for m in messages)))
        queue = self.replies.get(agent)
        if not queue:
            raise AssertionError(f"FakeLLM has no reply left for agent {agent!r}")
        return queue.pop(0)


class FakeCoder(CoderAdapter):
    """Applies one scripted edit per `run` call; records the feedback, test files and plan of each call."""

    def __init__(self, edits: list[Callable[[Path], None]]):
        self.edits = list(edits)
        self.feedbacks: list[str | None] = []
        self.test_files_seen: list[list[Path]] = []  # the read-only test files each call was given
        self.plans: list[Plan] = []

    def run(self, task: Task, plan: Plan, repo: Path, feedback: str | None) -> CoderResult:
        self.feedbacks.append(feedback)
        self.test_files_seen.append(list(self.test_files))
        self.plans.append(plan)
        if not self.edits:
            raise AssertionError("FakeCoder has no edit left")
        self.edits.pop(0)(repo)
        return CoderResult(ok=True, timed_out=False, log_tail="")
