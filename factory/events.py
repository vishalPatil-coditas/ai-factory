"""Append-only JSONL run log."""

import json
import time
from pathlib import Path

_SECRET_MARKER = "gsk_"


def _scrub(value):
    """Replace any value whose JSON form contains a Groq key marker."""
    if _SECRET_MARKER in json.dumps(value, default=str):
        return "[redacted]"
    return value


class RunLog:
    def __init__(self, path: Path):
        self.path = Path(path)

    def log(self, agent: str, kind: str, **fields) -> None:
        event = {"ts": time.time(), "agent": agent, "kind": kind}
        event.update({k: _scrub(v) for k, v in fields.items()})
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(event, default=str) + "\n")

    def read(self) -> list[dict]:
        if not self.path.exists():
            return []
        with self.path.open(encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]
