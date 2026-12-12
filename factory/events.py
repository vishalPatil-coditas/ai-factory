"""Append-only JSONL run log."""

import json
import time
from collections.abc import Callable
from pathlib import Path

_SECRET_MARKERS = ("gsk_", "sk-or-")  # Groq and OpenRouter key prefixes
# The trail's own lines (status.md writes, status and Factory Floor pushes): activity worth showing, but not progress
QUIET_KINDS = ("status_write", "status_push", "floor_push")


def _scrub(value):
    """Replace any value whose JSON form contains an API key marker."""
    text = json.dumps(value, default=str)
    if any(marker in text for marker in _SECRET_MARKERS):
        return "[redacted]"
    return value


class RunLog:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.feature: str | None = None  # while set, events without a `feature` field get it (llm and coder events)
        self.listeners: list[Callable[[dict], None]] = []  # called with each event after it is written; never raise

    def log(self, agent: str, kind: str, **fields) -> None:
        event = {"ts": time.time(), "agent": agent, "kind": kind}
        if self.feature and "feature" not in fields:
            event["feature"] = self.feature
        event.update({k: _scrub(v) for k, v in fields.items()})
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(event, default=str) + "\n")
        for listener in self.listeners:
            try:
                listener(event)
            except Exception:  # a listener (e.g. the Factory Floor reporter) never fails the run
                pass

    def read(self) -> list[dict]:
        """All events; a trailing line that is still being written (invalid JSON) is skipped."""
        if not self.path.exists():
            return []
        with self.path.open(encoding="utf-8") as f:
            lines = [line for line in f if line.strip()]
        events = []
        for i, line in enumerate(lines):
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                if i != len(lines) - 1:
                    raise
        return events
