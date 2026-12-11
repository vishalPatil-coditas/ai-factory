"""POST the run's status to a central URL (`status_url`), for organisers who collect progress from every team.

The payload is built from the same status dict as `status.json` (`factory/reporter.py`, `build_status`). Its shape is a
config edit, because the organisers' format is only known on the day:

- `status_fields = {}` sends `DEFAULT_FIELDS` (tasks done, stage, tests, commits, cost, ...).
- `status_fields = { done = "features_done", "progress.tests" = "{tests_passed} of {tests_total}", kind = "=status" }`
  maps each payload key (dots nest) to a status field path (`delivery.pr.url`), a `{field}` template (always a
  string), or a `=literal`. `status_md` is the slide-20 text and `task_line` the "3 of 7 · title" line.
- `status_headers = { Authorization = "Bearer ${STATUS_TOKEN}" }`: `${NAME}` is read from the environment at send
  time; a header that names a secret must use it (config validation). A missing variable drops that header.

Sending never blocks the run for long and never raises: each POST has `status_timeout_s` and `status_retries` (with a
short backoff); a payload that cannot be sent (no network, 5xx, 408, 429) is queued in `<run_dir>/status-outbox.jsonl`
(at most `status_queue_max`, oldest dropped) and the queue is flushed, oldest first, before the next send. A payload
the server rejects (other 4xx) is dropped, so a bad mapping cannot jam the queue. Each attempt is one `status_push`
event (host only, never the URL's query or the headers).
"""

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from factory.fsutil import write_atomic

AGENT = "reporter"
OUTBOX = "status-outbox.jsonl"
BACKOFF_S = 1.0
ERROR_MAX_CHARS = 300

DEFAULT_FIELDS = {
    "team": "team",
    "run_id": "run_id",
    "sent_at": "sent_at",
    "task": "task_line",
    "tasks_done": "features_done",
    "tasks_total": "task_total",
    "stage": "station",
    "tests_passed": "tests_passed",
    "tests_total": "tests_total",
    "commits": "commits",
    "cost_usd": "cost_usd",
    "tokens": "tokens",
    "stuck_on": "stuck_on",
    "verdict": "verdict",
    "delivery_branch": "delivery_branch",
}

_ENV = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_FIELD = re.compile(r"\{([\w.]+)\}")
Opener = Callable[..., Any]  # urllib.request.urlopen(request, timeout=...)


def _lookup(source: dict, path: str) -> Any:
    value: Any = source
    for part in path.split("."):
        if isinstance(value, dict):
            value = value.get(part)
        elif isinstance(value, list) and part.isdigit() and int(part) < len(value):
            value = value[int(part)]
        else:
            return None
    return value


def _value(source: dict, spec: str) -> Any:
    if spec.startswith("="):
        return spec[1:]
    if "{" in spec:
        return _FIELD.sub(lambda m: "" if (v := _lookup(source, m.group(1))) is None else str(v), spec)
    return _lookup(source, spec)


def _source(status: dict, run_dir: Path | None, now: datetime) -> dict:
    from factory.reporter import _task_line  # one definition of the slide's task line

    extra: dict[str, Any] = {"sent_at": now.isoformat(timespec="seconds"), "task_line": _task_line(status)}
    if run_dir is not None:
        try:
            extra["status_md"] = (Path(run_dir) / "status.md").read_text(encoding="utf-8")
        except OSError:
            extra["status_md"] = ""
    return {**status, **extra}


def build_payload(status: dict, fields: dict[str, str], run_dir: Path | None = None,
                  now: datetime | None = None) -> dict:
    """The JSON body: `fields` (or `DEFAULT_FIELDS`) applied to the status; dotted payload keys nest."""
    source = _source(status, run_dir, now or datetime.now(timezone.utc))
    payload: dict[str, Any] = {}
    for key, spec in (fields or DEFAULT_FIELDS).items():
        target = payload
        parts = key.split(".")
        for part in parts[:-1]:
            target = target.setdefault(part, {}) if isinstance(target.get(part, {}), dict) else target
        target[parts[-1]] = _value(source, spec)
    return payload


def resolve_headers(headers: dict[str, str], env: dict[str, str] | None = None) -> tuple[dict[str, str], list[str]]:
    """Headers with `${NAME}` read from the environment, and the names that were not set (their headers are left out)."""
    env = os.environ if env is None else env
    out: dict[str, str] = {}
    missing: list[str] = []
    for name, template in headers.items():
        names = _ENV.findall(template)
        absent = [n for n in names if not env.get(n)]
        if absent:
            missing += absent
            continue
        out[name] = _ENV.sub(lambda m: env[m.group(1)], template)
    return out, missing


def _host(url: str) -> str:
    try:
        return urllib.parse.urlsplit(url).hostname or "?"
    except ValueError:
        return "?"


def _transient(code: int | None) -> bool:
    return code is None or code >= 500 or code in (408, 429)


def _post_once(url: str, payload: dict, headers: dict[str, str], timeout: float, opener: Opener) -> int:
    body = json.dumps(payload, default=str).encode("utf-8")
    request = urllib.request.Request(url, data=body, method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": "ai-factory-status",
                                              **headers})
    with opener(request, timeout=timeout) as response:
        return int(getattr(response, "status", None) or response.getcode())


def _post(url: str, payload: dict, headers: dict[str, str], timeout: float, retries: int, opener: Opener,
          sleep: Callable[[float], None]) -> tuple[int | None, str]:
    """(HTTP status or None, error text). Transient failures are retried with a doubling backoff."""
    code: int | None = None
    error = ""
    for attempt in range(1 + max(0, retries)):
        if attempt:
            sleep(BACKOFF_S * 2 ** (attempt - 1))
        try:
            code, error = _post_once(url, payload, headers, timeout, opener), ""
        except urllib.error.HTTPError as exc:
            code, error = exc.code, f"HTTP {exc.code}"
        except Exception as exc:  # URLError, timeout, connection reset, ...
            code, error = None, f"{type(exc).__name__}: {getattr(exc, 'reason', exc)}"
        if code is not None and 200 <= code < 300:
            return code, ""
        if not _transient(code):
            return code, error
    return code, error


def _read_outbox(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            out.append(item)
    return out


def push_status(status: dict, run_dir: Path, settings, log=None, opener: Opener | None = None,
                sleep: Callable[[float], None] = time.sleep, env: dict[str, str] | None = None) -> dict | None:
    """Send this status (after any queued ones). Returns a small summary, None when `status_url` is empty.
    Never raises."""
    url = (getattr(settings, "status_url", "") or "").strip()
    if not url:
        return None
    try:
        return _push(status, Path(run_dir), settings, url, log, opener or urllib.request.urlopen, sleep, env)
    except Exception as exc:  # the last line of defence: a status export never fails a run
        result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:ERROR_MAX_CHARS]}
        _log(log, host=_host(url), **result)
        return result


def _log(log, **fields) -> None:
    if log is None:
        return
    try:
        log.log(AGENT, "status_push", **fields)
    except Exception:
        pass


def _push(status: dict, run_dir: Path, settings, url: str, log, opener: Opener, sleep, env) -> dict:
    outbox = run_dir / OUTBOX
    payload = build_payload(status, settings.status_fields, run_dir)
    headers, missing = resolve_headers(settings.status_headers, env)
    pending = [*_read_outbox(outbox), payload]
    sent = dropped = 0
    code: int | None = None
    error = ""
    while pending:
        code, error = _post(url, pending[0], headers, settings.status_timeout_s, settings.status_retries, opener,
                            sleep)
        if code is not None and 200 <= code < 300:
            sent += 1
        elif not _transient(code):
            dropped += 1  # the server will never take this one: do not let it block the queue
        else:
            break
        pending.pop(0)
    cap = max(0, settings.status_queue_max)
    kept = pending[-cap:] if cap else []
    if kept:
        write_atomic(outbox, "".join(json.dumps(p, default=str) + "\n" for p in kept))
    elif outbox.exists():
        outbox.unlink(missing_ok=True)
    result: dict[str, Any] = {"ok": not pending and not dropped, "sent": sent, "queued": len(kept)}
    if code is not None:
        result["http_status"] = code
    if dropped:
        result["dropped"] = dropped
    if len(pending) > len(kept):
        result["queue_overflow"] = len(pending) - len(kept)
    if error:
        result["error"] = error[:ERROR_MAX_CHARS]
    if missing:
        result["missing_env"] = sorted(set(missing))
    _log(log, host=_host(url), **result)
    return result
