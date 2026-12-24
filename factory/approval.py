"""Approval channel: the run posts its plan, a person approves it or asks for changes, and only then is code written.

The same file polling as questions.py. An approval names the digest of the plan that was read, so a decision on an
older plan never lets a newer one through. The name on a decision is what someone typed; nothing checks it.
"""

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from factory.events import RunLog
from factory.fsutil import write_atomic
from factory.spec import spec_digest

SPEC_FILE = "spec.md"
REQUEST_FILE = "approval.json"  # {"digest","round","asked_ts","state"}; state is "open" until a decision was used
DECISION_FILE = "approval-decision.json"  # {"digest","action","note","by","ts"}
MAX_NOTE_CHARS = 20_000
MAX_NAME_CHARS = 80


class StaleDecision(ValueError):
    """The plan someone decided on is not the one waiting now."""


@dataclass
class Decision:
    action: Literal["approve", "change", "none"]  # none: the wait timed out
    note: str = ""
    by: str = ""


def _read(path: Path) -> dict:
    """A missing, half-written or malformed file counts as empty."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _saved_decision(run_dir: Path, digest: str) -> dict | None:
    data = _read(run_dir / DECISION_FILE)
    return data if data.get("digest") == digest and data.get("action") in ("approve", "change") else None


def post_request(run_dir: Path, spec: str, round_no: int, log: RunLog) -> str:
    """Show the plan and open it for a decision; returns its digest. A decision given for this very plan while the run
    was stopped still counts; one that was already used does not."""
    run_dir = Path(run_dir)
    digest = spec_digest(spec)
    if _read(run_dir / REQUEST_FILE).get("state") != "open":
        (run_dir / DECISION_FILE).unlink(missing_ok=True)
    write_atomic(run_dir / SPEC_FILE, spec)
    request = {"digest": digest, "round": round_no, "asked_ts": time.time(), "state": "open"}
    write_atomic(run_dir / REQUEST_FILE, json.dumps(request, indent=2))
    log.log("manager", "approval_requested", digest=digest, round=round_no)
    return digest


def close_request(run_dir: Path, state: str) -> None:
    """The run used the decision ("approve", "change") or gave up on it ("expired"): no more decisions on this plan."""
    path = Path(run_dir) / REQUEST_FILE
    write_atomic(path, json.dumps({**_read(path), "state": state}, indent=2))


def read_request(run_dir: Path) -> dict | None:
    """The last plan posted, with its text and the decision saved for it (None when there is none), for the screen."""
    run_dir = Path(run_dir)
    request = _read(run_dir / REQUEST_FILE)
    if not request.get("digest"):
        return None
    try:
        spec = (run_dir / SPEC_FILE).read_text(encoding="utf-8")
    except OSError:
        spec = ""
    return {**request, "spec": spec, "decision": _saved_decision(run_dir, request["digest"])}


def save_decision(run_dir: Path, digest: str, action: str, note: str = "", by: str = "") -> None:
    """Record a person's decision. Raises ValueError for an unusable decision, StaleDecision when
    nothing is waiting or the plan has changed."""
    run_dir = Path(run_dir)
    note, by = note.strip(), " ".join(by.split())[:MAX_NAME_CHARS]
    if action not in ("approve", "change"):
        raise ValueError("the decision must be approve or change")
    if action == "change" and not note:
        raise ValueError("say what to change in the plan")
    if len(note) > MAX_NOTE_CHARS:
        raise ValueError(f"the note is longer than {MAX_NOTE_CHARS} characters")
    request = _read(run_dir / REQUEST_FILE)
    if request.get("state") != "open":
        raise StaleDecision("no plan is waiting for approval in this run")
    if request.get("digest") != digest:
        raise StaleDecision("the plan has changed since you read it; read the new one and decide again")
    write_atomic(run_dir / DECISION_FILE, json.dumps(
        {"digest": digest, "action": action, "note": note, "by": by, "ts": time.time()}, indent=2))


def wait_for_decision(
    run_dir: Path,
    digest: str,
    timeout_s: int,
    log: RunLog,
    poll_s: float = 2.0,
    now=time.monotonic,
    sleep=time.sleep,
) -> Decision:
    """Wait (bounded) for a decision on this plan. Nobody deciding is never an approval."""
    run_dir = Path(run_dir)
    log.log("manager", "approval_wait", digest=digest, timeout_s=timeout_s, deadline_ts=time.time() + timeout_s)
    deadline = now() + timeout_s
    while (saved := _saved_decision(run_dir, digest)) is None and now() < deadline:
        sleep(poll_s)
    decision = Decision("none") if saved is None else Decision(
        saved["action"], str(saved.get("note") or ""), str(saved.get("by") or ""))
    log.log("manager", "approval_done", digest=digest, action=decision.action, by=decision.by,
            note=decision.note[:300])
    return decision
