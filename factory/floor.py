"""Report the run to the buildathon's Factory Floor screen (`POST <url>/v1/events`, Bearer token).

The protocol (organisers' reporting guide): `pipeline` with the stage names at the start, a `heartbeat` every
`floor_interval_s` (60 s), an extra message straight away when the stage or status changes, `human_intervention` and
`artifact` when they happen, and a compulsory `done` at the end. A field left out keeps its last value on the server.

The URL and token come from `FACTORY_FLOOR_URL` and `FACTORY_FLOOR_TOKEN`, in the environment or in the project's
`.env` (the environment wins); no URL means no reporting. Both are read once when the run starts, before the run
scrubs its environment, so a run the control screen starts (with a filtered environment) still finds them in `.env`.
Every message also carries `team`: `FACTORY_FLOOR_TEAM` from the same places, else `team_name` from factory.toml,
always in lower case (`promptstorm`).

Reporting runs on a daemon thread in the run process, outside the agent loop, so it keeps going while an agent works.
It never raises into the run: every send has a 5 s timeout and its errors are logged as `floor_push` events (host and
HTTP status only, never the token). A sliding window keeps it under the server's 30 messages a minute.
"""

import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from factory.envfile import parse_env_file
from factory.events import QUIET_KINDS, RunLog
from factory.reporter import _task_line, build_status, delivery_info, human_input
from factory.workflow import CALL_ACTIVE_S, INFRA_AGENTS, STAGES, stage_of

AGENT = "reporter"
PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = PROJECT_ROOT / ".env"  # patched in tests
URL_VAR, TOKEN_VAR = "FACTORY_FLOOR_URL", "FACTORY_FLOOR_TOKEN"
REPO_VAR, DEPLOY_VAR = "FACTORY_FLOOR_REPO_URL", "FACTORY_FLOOR_DEPLOY_URL"  # optional link overrides
TEAM_VAR = "FACTORY_FLOOR_TEAM"  # the team id sent in every message; lower case

TIMEOUT_S = 5.0
DEBOUNCE_S = 5.0  # an immediate (stage change) message waits this long so a burst of events becomes one message
RATE_MAX, RATE_WINDOW_S = 20, 60.0  # the server allows 30 a minute; keep a margin
DONE_TRIES, DONE_BACKOFF_S = 3, 2.0
JOIN_S = 10.0
NOW_MAX, MESSAGE_MAX, ERROR_MAX = 200, 200, 300
MAX_LINKS = 5

STAGE_LABEL = {s["id"]: s["label"] for s in STAGES if not s.get("side")}  # the trail is a side output, not a step
FIRST_STAGE = next(iter(STAGE_LABEL.values()))
_QUIET_KINDS = QUIET_KINDS  # our own log lines: not progress, and they must not wake us
_INTERVENTION_KINDS = ("questions_done", "change_request", "run_resume", "approval_done")

Opener = Callable[..., Any]  # urllib.request.urlopen(request, timeout=...)


@dataclass(frozen=True)
class FloorConfig:
    url: str
    token: str
    interval_s: float = 60.0
    repo_url: str = ""
    deploy_url: str = ""
    team: str = ""  # lower case; added to every message when set


def load_floor_config(interval_s: float = 60.0, env_file: Path | None = None,
                      environ: dict[str, str] | None = None, team: str = "") -> FloorConfig | None:
    """The Factory Floor settings from the environment, then `.env`; None when no URL is set (reporting off).

    `team` is the fallback team id when `FACTORY_FLOOR_TEAM` is not set; either way it is sent in lower case."""
    environ = os.environ if environ is None else environ
    path = ENV_FILE if env_file is None else Path(env_file)
    try:
        from_file = parse_env_file(path) if path.is_file() else {}
    except (OSError, UnicodeDecodeError):
        from_file = {}

    def value(name: str) -> str:
        return (environ.get(name) or from_file.get(name) or "").strip()

    url = value(URL_VAR)
    if not url:
        return None
    return FloorConfig(url=url, token=value(TOKEN_VAR), interval_s=max(1.0, float(interval_s)),
                       repo_url=value(REPO_VAR), deploy_url=value(DEPLOY_VAR),
                       team=(value(TEAM_VAR) or team or "").strip().lower())


# ---- payloads (pure functions of the events and the status) ----

def floor_stages() -> list[str]:
    """The factory's steps, in order, as the screen shows them: the stage table's labels."""
    return list(STAGE_LABEL.values())


def current_stage(events: list[dict]) -> str:
    for e in reversed(events):
        label = STAGE_LABEL.get(stage_of(e) or "")
        if label:
            return label
    return FIRST_STAGE


def floor_status(status: dict) -> str:
    """working, blocked, waiting_on_human or done: the four every team uses."""
    verdict = status.get("verdict")
    if verdict == "error":
        return "blocked"
    if verdict is not None:
        return "done"
    if status.get("questions") or status.get("approval"):
        return "waiting_on_human"
    if str(status.get("stuck_on") or "").startswith("error"):
        return "blocked"
    return "working"


def _one_line(text: object, limit: int) -> str:
    return " ".join(str(text).split())[:limit]


def interventions(events: list[dict]) -> int:
    """Running total of times a person answered, resumed, decided on a plan or asked for a change."""
    human = human_input(events)
    changes = sum(1 for e in events if e.get("kind") == "change_request")
    return len(human["answered"]) + human["resumes"] + human.get("decisions", 0) + changes


def usage(events: list[dict], prices: dict[str, float] | None = None) -> dict:
    """`{llm_calls, by_model: [...]}`: running totals per model that answered (or the alias asked for)."""
    prices = prices or {}
    rows: dict[str, dict] = {}
    calls = 0
    for e in events:
        if e.get("kind") != "llm_call":
            continue
        calls += 1
        name = str(e.get("model") or e.get("alias") or "unknown")
        row = rows.setdefault(name, {"model": name, "input_tokens": 0, "output_tokens": 0, "_cost": 0.0,
                                     "_priced": False})
        inp, out = e.get("prompt_tokens") or 0, e.get("completion_tokens") or 0
        row["input_tokens"] += inp
        row["output_tokens"] += out
        price = prices.get(str(e.get("alias")))
        if price is not None:
            row["_cost"] += (inp + out) * price / 1_000_000
            row["_priced"] = True
    by_model = []
    for row in rows.values():
        entry = {k: v for k, v in row.items() if not k.startswith("_")}
        if row["_priced"]:  # unknown prices are left out: the server works them out from the model
            entry["cost_usd"] = round(row["_cost"], 4)
        by_model.append(entry)
    return {"llm_calls": calls, "by_model": by_model}


def links(events: list[dict], cfg: FloorConfig) -> dict[str, str]:
    out: dict[str, str] = {}
    start = next((e for e in events if e.get("kind") == "run_start"), None)
    repo = cfg.repo_url or str((start or {}).get("repo_source") or "")
    if repo.startswith(("http://", "https://")):
        out["repo"] = repo
    info = delivery_info(events)
    pr = info.get("pr") or {}
    if pr.get("ok") and str(pr.get("url") or "").startswith("http"):
        out["pr"] = str(pr["url"])
    deploy = info.get("deploy") or {}
    if cfg.deploy_url:
        out["deploy"] = cfg.deploy_url
    elif deploy.get("ok") and str(deploy.get("url") or "").startswith("http"):
        out["deploy"] = str(deploy["url"])
    return dict(list(out.items())[:MAX_LINKS])


def agents_active(events: list[dict], now_ts: float) -> int:
    return len({e.get("agent") for e in events
                if e.get("ts", 0) >= now_ts - CALL_ACTIVE_S and e.get("agent") not in INFRA_AGENTS})


def heartbeat(events: list[dict], status: dict, cfg: FloorConfig, prices: dict[str, float] | None = None,
              now_ts: float | None = None) -> dict:
    now_ts = time.time() if now_ts is None else now_ts
    stage, state = current_stage(events), floor_status(status)
    line = f"{stage}: {_task_line(status)}"
    stuck = status.get("stuck_on")
    if stuck and stuck != "nothing":
        line += f" ({stuck})"
    payload: dict[str, Any] = {"type": "heartbeat", "stage": stage, "status": state, "now": _one_line(line, NOW_MAX)}
    if status.get("task_total") is not None:
        payload["progress"] = {"done": status.get("features_done") or 0, "total": status["task_total"]}
    passed, total = status.get("tests_passed"), status.get("tests_total")
    if isinstance(passed, int) and isinstance(total, int):
        payload["tests"] = {"passed": passed, "failed": max(0, total - passed)}
    active = agents_active(events, now_ts)
    payload["agents_active"] = max(active, 1) if state == "working" else active
    payload["human_interventions"] = interventions(events)
    payload["usage"] = usage(events, prices)
    found = links(events, cfg)
    if found:
        payload["links"] = found
    return payload


def pipeline_event(events: list[dict]) -> dict:
    return {"type": "pipeline", "stages": floor_stages(), "stage": current_stage(events)}


def done_event(final: dict, verdict: str, status: dict) -> dict:
    """The compulsory `done`, with the last heartbeat's numbers so the tile shows the final state."""
    parts = [f"verdict {verdict}"]
    if status.get("task_total") is not None:
        parts.append(f"{status.get('features_done') or 0}/{status['task_total']} features done")
    skipped = sum(f.get("status") == "skipped" for f in status.get("features") or [])
    if skipped:
        parts.append(f"{skipped} skipped")
    tests = final.get("tests")
    if tests:
        parts.append(f"{tests['passed']}/{tests['passed'] + tests['failed']} tests passing")
    out = {**final, "type": "done", "status": "done", "message": _one_line(", ".join(parts), MESSAGE_MAX)}
    out["now"] = _one_line(f"Finished: {out['message']}", NOW_MAX)
    out["agents_active"] = 0
    return out


def intervention_event(e: dict, total: int) -> dict:
    kind = e.get("kind")
    if kind == "questions_done":
        message = f"answered {len(e.get('answered') or [])} question(s)"
    elif kind == "run_resume":
        message = "a person resumed the run"
    elif kind == "approval_done":
        message = "a person " + ("approved the plan" if e.get("action") == "approve" else "asked for changes to the plan")
    else:
        message = "a person sent a change request"
    return {"type": "human_intervention", "message": message, "human_interventions": total}


def artifact_event(e: dict) -> dict | None:
    kind, url = e.get("kind"), str(e.get("url") or "")
    if not e.get("ok") or not url.startswith("http"):
        return None
    if kind == "pr":
        return {"type": "artifact", "message": f"pull request #{e.get('number')}: {url}"[:MESSAGE_MAX],
                "links": {"pr": url}}
    if kind == "deploy":
        return {"type": "artifact", "message": f"deployed: {url}"[:MESSAGE_MAX], "links": {"deploy": url}}
    return None


# ---- sending ----

def _host(url: str) -> str:
    try:
        return urllib.parse.urlsplit(url).hostname or "?"
    except ValueError:
        return "?"


def post(cfg: FloorConfig, payload: dict, opener: Opener | None = None,
         timeout: float = TIMEOUT_S) -> tuple[int | None, str]:
    """(HTTP status or None, error text). Never raises."""
    opener = opener or urllib.request.urlopen
    try:
        if cfg.team:
            payload = {**payload, "team": cfg.team}
        body = json.dumps(payload, default=str).encode("utf-8")
        headers = {"Content-Type": "application/json", "User-Agent": "ai-factory-floor"}
        if cfg.token:
            headers["Authorization"] = f"Bearer {cfg.token}"
        request = urllib.request.Request(cfg.url, data=body, method="POST", headers=headers)
        with opener(request, timeout=timeout) as response:
            return int(getattr(response, "status", None) or response.getcode()), ""
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")
        except Exception:
            pass
        return exc.code, _one_line(f"HTTP {exc.code} {detail}", ERROR_MAX)
    except Exception as exc:  # URLError, timeout, connection reset, bad URL, ...
        return None, _one_line(f"{type(exc).__name__}: {getattr(exc, 'reason', exc)}", ERROR_MAX)


class FloorReporter:
    """Sends pipeline, heartbeats, stage changes and interventions on a daemon thread; `finish` sends `done`."""

    def __init__(self, cfg: FloorConfig, log: RunLog, prices: dict[str, float] | None = None,
                 opener: Opener | None = None, clock: Callable[[], float] = time.monotonic,
                 debounce_s: float = DEBOUNCE_S, done_backoff_s: float | None = None):
        self.cfg, self.log, self.prices = cfg, log, prices or {}
        self.opener, self.clock = opener, clock
        self.debounce_s = debounce_s
        self.done_backoff_s = DONE_BACKOFF_S if done_backoff_s is None else done_backoff_s
        self._wake, self._stop = threading.Event(), threading.Event()
        self._queue: deque[dict] = deque()
        self._sent: deque[float] = deque()
        self._last_key: tuple[str, str] | None = None
        self._last_beat = float("-inf")
        self._last_tick = float("-inf")
        self._thread: threading.Thread | None = None

    # -- run-facing --

    def start(self) -> "FloorReporter":
        self.log.listeners.append(self.on_event)
        self._thread = threading.Thread(target=self._loop, name="factory-floor", daemon=True)
        self._thread.start()
        return self

    def on_event(self, e: dict) -> None:
        """RunLog listener: never blocks; queues interventions and artifacts, and nudges the thread."""
        kind = e.get("kind")
        if kind in _QUIET_KINDS:
            return
        nobody = (kind == "questions_done" and not e.get("answered")) or \
            (kind == "approval_done" and e.get("action") == "none")  # a wait that ran out
        if kind in _INTERVENTION_KINDS and not nobody:
            self._queue.append({"_intervention": e})
        elif kind in ("pr", "deploy"):
            artifact = artifact_event(e)
            if artifact:
                self._queue.append(artifact)
        self._wake.set()

    def finish(self, verdict: str | None, error: BaseException | None = None) -> None:
        """Stop the thread; send `done` for a finished run, or a last `blocked` heartbeat for a stopped one."""
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(JOIN_S)
        try:
            self.log.listeners.remove(self.on_event)
        except ValueError:
            pass
        self._flush_queue()
        events, status = self._snapshot()
        final = heartbeat(events, status, self.cfg, self.prices)
        if verdict is not None and error is None:
            self._send_done(done_event(final, verdict, status))
            return
        reason = f"{type(error).__name__}: {error}" if error is not None else "the run stopped"
        if isinstance(error, KeyboardInterrupt):
            reason = "stopped by a person (resumable)"
        final.update(status="blocked", now=_one_line(f"Stopped: {reason}", NOW_MAX))
        self._send(final, force=True)

    # -- the thread --

    def _loop(self) -> None:
        try:
            self._send(pipeline_event(self._events()))
            self._tick(force_beat=True)
            while not self._stop.is_set():
                wait = max(0.0, self._last_beat + self.cfg.interval_s - self.clock())
                nudged = self._wake.wait(wait)
                if self._stop.is_set():
                    break
                if nudged:  # let a burst of events settle into one message
                    settle = self._last_tick + self.debounce_s - self.clock()
                    if settle > 0 and self._stop.wait(settle):
                        break
                self._wake.clear()
                self._tick()
        except Exception as exc:  # the thread dies quietly; the run goes on, and `finish` still sends done
            self._log_push("thread", None, f"{type(exc).__name__}: {exc}")

    def _tick(self, force_beat: bool = False) -> None:
        self._last_tick = self.clock()
        self._flush_queue()
        events, status = self._snapshot()
        payload = heartbeat(events, status, self.cfg, self.prices)
        key = (payload["stage"], payload["status"])
        due = self.clock() - self._last_beat >= self.cfg.interval_s
        if key != self._last_key and self._last_key is not None:
            payload["type"] = "stage_change"
        elif not (due or force_beat):
            return
        self._last_beat = self.clock()  # a heartbeat skipped by the rate guard is simply missed
        if self._send(payload):
            self._last_key = key

    # -- helpers --

    def _events(self) -> list[dict]:
        try:
            return [e for e in self.log.read() if e.get("kind") not in _QUIET_KINDS]
        except Exception:
            return []

    def _snapshot(self) -> tuple[list[dict], dict]:
        events = self._events()
        return events, build_status(events, datetime.now(timezone.utc), prices_per_mtok=self.prices)

    def _flush_queue(self) -> None:
        while self._queue:
            item = self._queue.popleft()
            if "_intervention" in item:
                item = intervention_event(item["_intervention"], interventions(self._events()))
            self._send(item)

    def _allowed(self) -> bool:
        now = self.clock()
        while self._sent and self._sent[0] <= now - RATE_WINDOW_S:
            self._sent.popleft()
        return len(self._sent) < RATE_MAX

    def _send(self, payload: dict, force: bool = False) -> bool:
        if not force and not self._allowed():
            self._log_push(payload.get("type"), None, "skipped: rate guard")
            return False
        self._sent.append(self.clock())
        code, error = post(self.cfg, payload, self.opener)
        self._log_push(payload.get("type"), code, error)
        return code is not None and 200 <= code < 300

    def _send_done(self, payload: dict) -> None:
        for attempt in range(DONE_TRIES):
            if attempt:
                time.sleep(self.done_backoff_s * attempt)
            if self._send(payload, force=True):
                return

    def _log_push(self, kind: str | None, code: int | None, error: str) -> None:
        fields: dict[str, Any] = {"type": kind, "host": _host(self.cfg.url), "ok": code is not None and 200 <= code < 300}
        if code is not None:
            fields["http_status"] = code
        if error:
            fields["error"] = error
        try:
            self.log.log(AGENT, "floor_push", **fields)
        except Exception:
            pass


def start_floor(settings, log: RunLog, opener: Opener | None = None) -> FloorReporter | None:
    """Start reporting when FACTORY_FLOOR_URL is set; None otherwise."""
    cfg = load_floor_config(getattr(settings, "floor_interval_s", 60.0), team=getattr(settings, "team_name", ""))
    if cfg is None:
        return None
    return FloorReporter(cfg, log, getattr(settings, "prices_per_mtok", None), opener).start()
