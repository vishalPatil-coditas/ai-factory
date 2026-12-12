"""Factory Floor: the organisers' big screen. Three kinds of message, each one JSON POST to `floor_url`
(`http://SERVER:8787/v1/events`) with `Authorization: Bearer <token>`; the token is read from the environment
variable that `floor_token_env` names, never from factory.toml.

1. `stages`, at the start of a run: the factory's own stage names, in order.
2. `heartbeat`, every `status_interval_s` (60 on the day) from the reporter process:
   `{"type": "heartbeat", "stage", "status", "now", "tests": {"passed", "failed"}, "human_interventions",
   "usage": {"by_model": [{"model", "input_tokens", "output_tokens"}]}}`. `status` is one of
   working, blocked, waiting_on_human, done. Tokens are running totals since the start.
3. `done`, when a run concludes: the heartbeat's fields with status `done`. The first one is the team's finish time;
   a run that stops on an error sends a `blocked` heartbeat instead, since a resume may still finish it.

The slides define the heartbeat; `stages` and `done` follow its shape. Sending never raises and never blocks long:
`status_timeout_s` per POST, a few retries with a short backoff, then the message is dropped (the next heartbeat
says the same thing again). Each send is one `floor` event (no URL, no token).
"""

import os
import time
from collections.abc import Callable
from datetime import UTC, datetime, timezone
from pathlib import Path
from typing import Any

from factory.status_push import _host, _post

AGENT = "reporter"
KIND = "floor"
STAGES = ["understand", "plan", "test", "build", "verify", "review", "deliver"]  # the reporter's stations, in order
DONE_RETRIES = 5  # "no done means not finished": try harder than for a heartbeat
NOW_CHARS = 200


def usage_by_model(events: list[dict]) -> list[dict]:
    """Running token totals per model that answered (the proxy's deployment name, else the alias asked for)."""
    totals: dict[str, dict] = {}
    for e in events:
        if e.get("kind") != "llm_call":
            continue
        model = str(e.get("model") or e.get("alias") or "unknown")
        row = totals.setdefault(model, {"model": model, "input_tokens": 0, "output_tokens": 0})
        row["input_tokens"] += e.get("prompt_tokens") or 0
        row["output_tokens"] += e.get("completion_tokens") or 0
    return sorted(totals.values(), key=lambda r: -(r["input_tokens"] + r["output_tokens"]))


def _stage(status: dict) -> str:
    station = status.get("station") or STAGES[0]
    return "deliver" if station == "done" else station


def _status_word(status: dict) -> str:
    if status.get("verdict") is not None:
        return "done"
    if status.get("questions"):
        return "waiting_on_human"
    if str(status.get("stuck_on") or "").startswith("rate limited"):
        return "blocked"
    return "working"


def _now_text(status: dict) -> str:
    from factory.reporter import _task_line  # one definition of the task line

    text = _task_line(status)
    stuck = status.get("stuck_on")
    if stuck:
        text += f" ({stuck})"
    return " ".join(text.split())[:NOW_CHARS]


def heartbeat(status: dict, events: list[dict]) -> dict:
    """The heartbeat for this status snapshot (`factory.reporter.build_status`) and the run's events."""
    passed, total = status.get("tests_passed"), status.get("tests_total")
    human = status.get("human_input") or {}
    return {
        "type": "heartbeat",
        "stage": _stage(status),
        "status": _status_word(status),
        "now": _now_text(status),
        "tests": {"passed": passed or 0, "failed": max(0, (total or 0) - (passed or 0))},
        "human_interventions": len(human.get("answered") or []) + (human.get("resumes") or 0),
        "usage": {"by_model": usage_by_model(events)},
    }


def done(status: dict, events: list[dict]) -> dict:
    payload = heartbeat(status, events)
    verdict = status.get("verdict") or "finished"
    total = status.get("task_total")
    summary = f"Finished: {verdict}, {status.get('features_done', 0)} of {'?' if total is None else total} features done"
    return {**payload, "type": "done", "stage": "deliver", "status": "done", "now": summary[:NOW_CHARS]}


def stages(names: list[str] | None = None) -> dict:
    return {"type": "stages", "stages": list(names or STAGES)}


def _log(log, **fields) -> None:
    if log is None:
        return
    try:
        log.log(AGENT, KIND, **fields)
    except Exception:
        pass


def send(payload: dict, settings, log=None, opener: Any = None, sleep: Callable[[float], None] = time.sleep,
         env: dict[str, str] | None = None) -> bool:
    """POST one message. True when the server took it. Never raises; off when `floor_url` is empty."""
    url = (getattr(settings, "floor_url", "") or "").strip()
    if not url:
        return False
    try:
        import urllib.request

        env = os.environ if env is None else env
        token = env.get(getattr(settings, "floor_token_env", "") or "", "")
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        retries = DONE_RETRIES if payload.get("type") == "done" else settings.status_retries
        code, error = _post(url, payload, headers, settings.status_timeout_s, retries,
                            opener or urllib.request.urlopen, sleep)
        ok = code is not None and 200 <= code < 300
        fields: dict[str, Any] = {"type": payload.get("type"), "ok": ok, "host": _host(url)}
        if code is not None:
            fields["http_status"] = code
        if error:
            fields["error"] = error[:300]
        if not token:
            fields["missing_env"] = settings.floor_token_env
        _log(log, **fields)
        return ok
    except Exception as exc:  # never let a failed report crash the factory
        _log(log, type=payload.get("type"), ok=False, error=f"{type(exc).__name__}: {exc}"[:300])
        return False


def send_status(run_dir: Path, settings, log=None, kind: str = "heartbeat", status: dict | None = None,
                **kw) -> bool:
    """Build a heartbeat (or `done`) from the run folder and send it. Never raises."""
    try:
        from factory.events import RunLog
        from factory.reporter import build_status

        events = RunLog(Path(run_dir) / "events.jsonl").read()
        status = status or build_status(events, datetime.now(UTC))
        payload = done(status, events) if kind == "done" else heartbeat(status, events)
        if kind == "blocked":
            payload = {**payload, "status": "blocked"}
    except Exception as exc:
        _log(log, type=kind, ok=False, error=f"{type(exc).__name__}: {exc}"[:300])
        return False
    return send(payload, settings, log, **kw)
