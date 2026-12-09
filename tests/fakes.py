"""Test doubles. Unit tests never touch the network."""

from factory.llm import LLMClient


class FakeLLM(LLMClient):
    """Pops canned replies keyed by the `agent` argument."""

    def __init__(self, replies: dict[str, list[str]]):
        self.replies = {agent: list(r) for agent, r in replies.items()}
        self.calls: list[tuple[str, str]] = []

    def complete(self, alias: str, messages: list[dict], agent: str) -> str:
        self.calls.append((alias, agent))
        queue = self.replies.get(agent)
        if not queue:
            raise AssertionError(f"FakeLLM has no reply left for agent {agent!r}")
        return queue.pop(0)
