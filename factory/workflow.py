"""The run as a workflow graph for the control screen: stages, edges, statuses, metrics and health.

The stages follow the run diagram: problem -> intake -> analyst -> manager, then for each feature planner -> test
writer -> coder -> verifier (red: revert and retry; green: hold-out check -> scans + review -> green commit), delivery
after each feature, the trail beside it (a background stage: it never holds the run's progress), and the ship steps at
the end. Everything is derived from events.jsonl and
status.json; nothing here writes.
"""

import math
from collections import Counter

from factory.events import QUIET_KINDS
from factory.reporter import delivery_info, guardrails, usage_by_agent

STATUSES = ("idle", "pending", "running", "completed", "failed")
LOG_LIMIT = 50
ERROR_LIMIT = 20
TEXT_LIMIT = 300
HEARTBEAT_STALE_S = 120
LLM_WINDOW_S = 300
CALL_ACTIVE_S = 15
TRAIL_ACTIVE_S = 8  # the trail blinks this long after each write or push

# The stage table: the single place to add a stage. `slot` is (row, col) in the diagram's grid; `kinds` and `agents`
# say which events belong to the stage (a kind wins over an agent, so orchestrator events land on the right stage).
# A `background` stage runs beside the pipeline: its events never make it the running stage.
STAGES: list[dict] = [
    {"id": "problem", "label": "Problem + repo", "sub": "pasted on the screen", "group": None, "slot": (0, 0),
     "kinds": ("run_start", "run_resume", "budget", "budget_exceeded"), "agents": ()},
    {"id": "intake", "label": "Intake + stack", "sub": "copy, baseline tests", "group": None, "slot": (0, 1),
     "kinds": ("env_guard", "stack_try", "stack", "stack_unknown", "stack_baseline", "baseline", "pristine_changed",
               "pristine_check_failed", "reset_failed"), "agents": ("stack",)},
    {"id": "analyst", "label": "Analyst", "sub": "reads code + rules", "group": None, "slot": (0, 2),
     "kinds": ("context",), "agents": ("analyst",)},
    {"id": "manager", "label": "Manager", "sub": "splits into features", "group": None, "slot": (0, 3),
     "kinds": ("manager", "questions_posted", "questions_wait", "questions_done", "questions_skipped",
               "change_request", "change_request_failed", "change_request_planned", "change_impact",
               "change_impact_failed", "approval_requested", "approval_wait", "approval_done", "approval_skipped",
               "approval_stop", "size_stop"), "agents": ("manager", "change_impact")},
    {"id": "planner", "label": "Planner", "sub": "writes the plan", "group": "feature", "slot": (1, 0),
     "kinds": ("feature_start",), "agents": ("planner",)},
    {"id": "test_writer", "label": "Test Writer", "sub": "visible + hold-out", "group": "feature", "slot": (1, 1),
     "kinds": ("tests_written", "tests_wrong_reason", "tests_type_errors", "tests_revised", "tests_reassessed", "tests_reassess_failed",
               "tests_superseded", "tests_supersede_failed", "tests_supersede_capped"), "agents": ("test_writer",)},
    {"id": "coder", "label": "Coder", "sub": "Aider, guarded edits", "group": "feature", "slot": (1, 2),
     "kinds": ("destructive_blocked",), "agents": ("coder",)},
    {"id": "verifier", "label": "Verifier", "sub": "runs full suite", "group": "feature", "slot": (1, 3),
     "kinds": ("verify", "revert", "flaky_tests"), "agents": ("verifier",)},
    {"id": "holdout", "label": "Hold-out check", "sub": "Coder never sees", "group": "feature", "slot": (2, 3),
     "kinds": ("holdout_check",), "agents": ()},
    {"id": "scans_review", "label": "Scans + review", "sub": "3 scans, then review", "group": "feature",
     "slot": (2, 2),
     "kinds": ("secrets_found", "standards_found", "standards_waived", "security_found", "security_waived",
               "security_advisory", "review", "review_capped", "review_uncited_dropped",
               "review_partial"), "agents": ("reviewer",)},
    {"id": "commit", "label": "Green commit", "sub": "checkpoint saved", "group": "feature", "slot": (2, 1),
     "kinds": ("checkpoint", "feature_end"), "agents": ()},
    {"id": "delivery", "label": "Delivery", "sub": "branch in your repo", "group": None, "slot": (3, 1),
     "kinds": ("delivery", "push"), "agents": ()},
    {"id": "trail", "label": "Trail", "sub": "status.md every 3 min, report.md + ledger", "group": None,
     "slot": (3, 2.5), "side": True, "background": True, "kinds": (*QUIET_KINDS, "reporter_error"),
     "agents": ("reporter",)},
    {"id": "build_check", "label": "Build check", "sub": "repo's own build", "group": "ship", "slot": (4, 0),
     "kinds": ("build_check", "build_found"), "agents": ()},
    {"id": "pr", "label": "Pull request", "sub": "summary + ledger", "group": "ship", "slot": (4, 1),
     "kinds": ("pr", "pr_summary", "pr_review"), "agents": ("pr_summary",)},
    {"id": "ci_checks", "label": "CI checks", "sub": "fail → issue", "group": "ship", "slot": (4, 2),
     "kinds": ("pr_checks", "ticket", "ticket_skipped"), "agents": ()},
    {"id": "merge", "label": "Merge", "sub": "only if all green", "group": "ship", "slot": (4, 3), "optional": True,
     "kinds": ("merge",), "agents": ()},
    {"id": "deploy", "label": "Deploy", "sub": "deploy workflow", "group": "ship", "slot": (4, 4), "optional": True,
     "kinds": ("deploy",), "agents": ()},
]

GROUPS: list[dict] = [
    {"id": "feature", "label": "Each feature, in order"},
    {"id": "ship", "label": "At the end of the run, with Push on",
     "footer": "Dashed steps run only when ticked; any failed gate stops at the PR"},
]

# (source, target, kind, label); kind is flow, branch, back or side
EDGES: list[tuple[str, str, str, str | None]] = [
    ("problem", "intake", "flow", None),
    ("intake", "analyst", "flow", None),
    ("analyst", "manager", "flow", None),
    ("manager", "planner", "flow", None),
    ("planner", "test_writer", "flow", None),
    ("test_writer", "coder", "flow", None),
    ("coder", "verifier", "flow", None),
    ("verifier", "coder", "back", "red: revert and retry"),
    ("verifier", "holdout", "branch", "green"),
    ("holdout", "scans_review", "flow", None),
    ("scans_review", "commit", "flow", None),
    ("commit", "delivery", "flow", "after each feature"),
    ("group:feature", "trail", "side", None),
    ("delivery", "build_check", "flow", None),
    ("build_check", "pr", "flow", None),
    ("pr", "ci_checks", "flow", None),
    ("ci_checks", "merge", "flow", None),
    ("merge", "deploy", "flow", None),
]

# Agents that only orchestrate: their events are placed by kind, and an unplaced one is not a new stage.
INFRA_AGENTS = ("orchestrator", "runner", "ship", "reporter")
_PREFIX_STAGE = (("tests_", "test_writer"), ("questions_", "manager"), ("approval_", "manager"), ("change_", "manager"),
                 ("pristine_", "intake"), ("pr_", "pr"))
FEATURE_KINDS = ("feature_start", "feature_end", "feature_error")
SERVICE_STAGES = {"github": ("delivery", "build_check", "pr", "ci_checks", "merge", "deploy"),
                  "workspace": ("intake", "coder", "verifier", "commit", "delivery")}
_KIND_TO_STAGE = {k: s["id"] for s in STAGES for k in s["kinds"]}
_AGENT_TO_STAGE = {a: s["id"] for s in STAGES for a in s["agents"]}
_STAGE = {s["id"]: s for s in STAGES}
_ORDER = [s["id"] for s in STAGES]
_BACKGROUND = {s["id"] for s in STAGES if s.get("background")}


def _trim(value, limit: int = TEXT_LIMIT):
    if isinstance(value, str):
        text = " ".join(value.split())
        return text if len(text) <= limit else text[:limit - 3] + "..."
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    if isinstance(value, (list, tuple)) and all(isinstance(v, (str, int, float, bool)) for v in value):
        shown = ", ".join(str(v) for v in value[:20]) + (f", ... ({len(value)} in all)" if len(value) > 20 else "")
        return _trim(shown, limit)
    return _trim(str(value), limit)


def _log_line(e: dict) -> dict:
    fields = {k: _trim(v, 160) for k, v in e.items() if k not in ("ts", "agent", "kind", "run_id")}
    return {"ts": e.get("ts"), "agent": str(e.get("agent") or ""), "kind": str(e.get("kind") or ""), "fields": fields}


def _scalars(e: dict | None) -> dict:
    if not e:
        return {}
    return {k: _trim(v) for k, v in e.items() if k not in ("ts", "agent", "kind", "run_id", "feature")
            and not isinstance(v, dict)}


def _pct(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, max(0, math.ceil(p * len(ordered)) - 1))], 2)


def stage_of(e: dict) -> str | None:
    """The stage an event belongs to; `agent:<name>` for an agent no stage knows; None for plain orchestration."""
    kind, agent = str(e.get("kind") or ""), str(e.get("agent") or "")
    if kind in _KIND_TO_STAGE:
        return _KIND_TO_STAGE[kind]
    if agent in _AGENT_TO_STAGE:
        return _AGENT_TO_STAGE[agent]
    for prefix, stage in _PREFIX_STAGE:
        if kind.startswith(prefix):
            return stage
    if agent and agent not in INFRA_AGENTS:
        return "agent:" + agent
    return None


def _is_bad(e: dict) -> bool:
    kind = str(e.get("kind") or "")
    if kind.endswith(("_failed", "_error")) or kind in ("ship_error", "feature_error", "stack_unknown"):
        return True
    if e.get("ok") is False and not e.get("skipped"):
        return True
    return e.get("result") == "failed" or e.get("status") == "failed" or bool(e.get("crashed"))


def _error_text(e: dict) -> str:
    for key in ("error", "reason", "summary", "tail", "failed", "blocked"):
        if e.get(key):
            return str(_trim(e[key]))
    return str(e.get("kind") or "error")


def _feature_of_events(events: list[dict]) -> list[str | None]:
    """The feature each event belongs to: its own `feature` field, else the feature_start ... feature_end it sits in."""
    out, current = [], None
    for e in events:
        kind = e.get("kind")
        if kind == "feature_start":
            current = e.get("id")
        fid = e.get("feature") or (e.get("id") if kind in FEATURE_KINDS else None) or current
        out.append(fid)
        if kind == "feature_end" and e.get("id") == current:
            current = None
    return out


def _run_ended(events: list[dict]) -> dict | None:
    end = None
    for e in events:
        if e.get("kind") == "run_end":
            end = e
        elif e.get("kind") in ("run_resume", "run_start"):
            end = None
    return end


def build_workflow(events: list[dict], status: dict | None, *, active: bool, now: float,
                   feature: str | None = None) -> dict:
    """The graph for one run. `active` is whether the run's process is going; `feature` picks the feature whose loop
    the feature group shows (default: the running feature, else the last one)."""
    status = status if isinstance(status, dict) else {}
    events = [e for e in events if isinstance(e, dict)]
    run_end = _run_ended(events)
    running_run = active and run_end is None
    feats = _feature_of_events(events)
    stages = [stage_of(e) for e in events]

    # features, for the switcher and the default selection
    features: dict[str, dict] = {}
    for f in status.get("features") or []:
        if isinstance(f, dict) and f.get("id"):
            features[str(f["id"])] = {"id": str(f["id"]), "title": _trim(f.get("title") or "", 120),
                                      "status": f.get("status") or "pending"}
    for e in events:
        if e.get("kind") == "manager":
            for f in e.get("features") or []:
                if isinstance(f, dict) and f.get("id"):
                    features.setdefault(str(f["id"]), {"id": str(f["id"]), "title": _trim(f.get("title") or "", 120),
                                                       "status": "pending"})
        elif e.get("kind") in ("feature_start", "feature_end") and e.get("id"):
            f = features.setdefault(str(e["id"]), {"id": str(e["id"]), "title": "", "status": "pending"})
            if e.get("title"):
                f["title"] = _trim(e["title"], 120)
            f["status"] = "running" if e["kind"] == "feature_start" else (e.get("status") or f["status"])
        elif e.get("kind") in ("feature_skipped", "feature_unblocked") and e.get("id"):  # it needs one that failed
            f = features.setdefault(str(e["id"]), {"id": str(e["id"]), "title": _trim(e.get("title") or "", 120)})
            f["status"] = "skipped" if e["kind"] == "feature_skipped" else "pending"
    started = [fid for fid, e in zip(feats, events) if e.get("kind") == "feature_start" and fid]
    current_feature = None
    if started and not any(e.get("kind") == "feature_end" and e.get("id") == started[-1] for e in events):
        current_feature = started[-1]
    if not running_run and current_feature and features.get(current_feature, {}).get("status") == "running":
        features[current_feature]["status"] = "stopped"
    selected = feature if feature in features else (current_feature or (started[-1] if started else None))

    def in_scope(i: int, stage: str | None) -> bool:
        group = _STAGE[stage]["group"] if stage in _STAGE else ("feature" if feats[i] else None)
        if group == "feature":
            return feats[i] == selected and selected is not None
        return True

    # the node table: the static stages, plus a node for each agent no stage knows
    node_ids = list(_ORDER)
    extra: dict[str, str | None] = {}
    for i, sid in enumerate(stages):
        if sid and sid.startswith("agent:") and sid not in extra:
            extra[sid] = "feature" if feats[i] else None
            node_ids.append(sid)

    owned: dict[str, list[int]] = {nid: [] for nid in node_ids}
    for i, sid in enumerate(stages):
        if sid and in_scope(i, sid):
            owned[sid].append(i)

    # the running node: the stage of the last placed event, while the run goes; a background stage never is
    last_idx = next((i for i in range(len(events) - 1, -1, -1) if stages[i] and stages[i] not in _BACKGROUND), None)
    current = stages[last_idx] if (running_run and last_idx is not None) else None
    if current and not in_scope(last_idx, current):
        current = None  # the run is busy in another feature than the one on screen
    questions_open = False  # the Manager's questions, or its plan at the approval step
    for e in events:
        if e.get("kind") in ("questions_wait", "approval_wait"):
            questions_open = True
        elif e.get("kind") in ("questions_done", "questions_skipped", "approval_done", "run_end", "run_start",
                               "run_resume"):
            questions_open = False

    # failures: the stage that owned the work when a feature or the run failed
    failed: dict[str, list[str]] = {}

    def owner_at(idx: int, scope_feature: str | None) -> int | None:
        """Index of the last placed event before `idx` (in `scope_feature` when given): who held the work."""
        for j in range(idx - 1, -1, -1):
            sid = stages[j]
            if sid and sid not in _BACKGROUND and events[j].get("kind") not in FEATURE_KINDS \
                    and (scope_feature is None or feats[j] == scope_feature):
                return j
        return None

    def owner_before(idx: int, scope_feature: str | None) -> str | None:
        j = owner_at(idx, scope_feature)
        return stages[j] if j is not None else None

    for i, e in enumerate(events):
        kind = e.get("kind")
        if kind in ("feature_end", "feature_error") and feats[i] == selected and \
                (kind == "feature_error" or e.get("status") == "failed"):
            sid = owner_before(i, selected) or "commit"
            failed.setdefault(sid, []).append(_error_text(e))
        elif kind == "run_end" and e is run_end and e.get("error"):
            j = owner_at(i, None)
            sid = stages[j] if j is not None else "problem"
            if j is None or in_scope(j, sid):  # failed inside a feature not on screen: the Errors tile counts it
                failed.setdefault(sid, []).append(_error_text(e))
        elif kind == "ship_error":
            sid = owner_before(i, None) or "build_check"
            failed.setdefault(sid, []).append(_error_text(e))

    usage = usage_by_agent(events)
    llm_by_stage: dict[str, list[dict]] = {}
    for i, e in enumerate(events):
        if e.get("kind") == "llm_call" and stages[i] and in_scope(i, stages[i]):
            llm_by_stage.setdefault(stages[i], []).append(e)
    reverts = [events[i] for i in owned.get("verifier", []) if events[i].get("kind") == "revert"]
    loop_kinds = [events[i].get("kind") for i in sorted(owned.get("verifier", []) + owned.get("commit", []))
                  if events[i].get("kind") in ("verify", "revert", "checkpoint")]
    retrying = bool(loop_kinds) and loop_kinds[-1] == "revert"
    selected_ended = any(e.get("kind") in ("feature_end",) and e.get("id") == selected for e in events)
    delivery = delivery_info(events)
    guards = guardrails(events)

    nodes = []
    for nid in node_ids:
        stage = _STAGE.get(nid) or {"id": nid, "label": nid.split(":", 1)[1].replace("_", " ").title(),
                                     "sub": "agent", "group": extra.get(nid)}
        idxs = owned[nid]
        mine = [events[i] for i in idxs]
        group = stage.get("group")
        scope_open = running_run and (group != "feature" or (selected == current_feature and not selected_ended))
        last_bad = mine[-1] if mine and _is_bad(mine[-1]) else None
        errors = [_error_text(e) for e in mine if _is_bad(e)] + failed.get(nid, [])
        if nid == current and not (nid == "manager" and questions_open):
            state = "running"
        elif nid in failed or (last_bad is not None and nid != current):
            state = "failed"
        elif nid == "manager" and questions_open and running_run:
            state = "pending"
        elif mine:
            state = "completed"
        elif scope_open:
            state = "pending"
        else:
            state = "idle"
        if nid in _BACKGROUND:
            state = _background_state(mine, now, running_run)
        if nid == "pr" and mine and all(e.get("skipped") for e in mine if e.get("kind") == "pr") \
                and any(e.get("kind") == "pr" for e in mine):
            state = "idle"
        ts = [e["ts"] for e in mine if isinstance(e.get("ts"), (int, float))]
        started_ts, ended_ts = (min(ts), max(ts)) if ts else (None, None)
        if state == "running" and started_ts is not None and nid not in _BACKGROUND:
            ended_ts = None
        duration = None
        if started_ts is not None and nid not in _BACKGROUND:  # a background stage has no span, only its last send
            duration = round(((now if ended_ts is None else ended_ts) - started_ts), 1)

        calls = llm_by_stage.get(nid, [])
        lat = [float(c["latency_s"]) for c in calls if isinstance(c.get("latency_s"), (int, float))]
        metrics = {"events": len(mine)}
        if calls:
            metrics.update({"llm_calls": len(calls), "llm_failed": sum(c.get("ok") is False for c in calls),
                            "tokens": sum((c.get("prompt_tokens") or 0) + (c.get("completion_tokens") or 0)
                                          for c in calls), "latency_p50_s": _pct(lat, 0.5),
                            "latency_p95_s": _pct(lat, 0.95)})
        kinds = Counter(e.get("kind") for e in mine if e.get("kind") != "llm_call")
        if kinds:
            metrics["kinds"] = dict(kinds.most_common(8))

        inputs, outputs = _scalars(mine[0] if mine else None), _scalars(mine[-1] if mine else None)
        _specialise(nid, mine, inputs, outputs, metrics, status, delivery, guards, features, selected)

        services = []
        if calls:
            models = Counter(str(c.get("model") or c.get("alias") or "?") for c in calls)
            services.append({"id": "llm", "label": "LiteLLM gateway", "metrics": {
                "calls": len(calls), "failed": metrics["llm_failed"], "latency_p50_s": metrics["latency_p50_s"],
                "latency_p95_s": metrics["latency_p95_s"], "retries": sum(c.get("retries") or 0 for c in calls),
                "fallbacks": sum(1 for c in calls if c.get("fallbacks")), "models": dict(models.most_common(4))}})
        if nid in SERVICE_STAGES["workspace"]:
            services.append({"id": "workspace", "label": "Workspace repo", "metrics": _workspace_metrics(nid, mine)})
        if nid in SERVICE_STAGES["github"]:
            services.append({"id": "github", "label": "GitHub", "metrics": {}})
        upstream = [s for s, t, k, _ in EDGES if t == nid and k != "back"]
        downstream = [t for s, t, k, _ in EDGES if s == nid and k != "back"]

        node = {"id": nid, "label": stage["label"], "sub": stage.get("sub") or "", "group": group,
                "slot": list(stage["slot"]) if stage.get("slot") else None, "optional": bool(stage.get("optional")),
                "side": bool(stage.get("side")), "background": nid in _BACKGROUND, "status": state, "started_ts": started_ts, "ended_ts": ended_ts,
                "duration_s": duration, "metrics": metrics, "inputs": inputs, "outputs": outputs,
                "errors": errors[-ERROR_LIMIT:], "logs": [_log_line(e) for e in mine[-LOG_LIMIT:]],
                "deps": {"upstream": upstream, "downstream": downstream, "services": services}}
        if nid == "coder" and (reverts or mine):
            node["attempts"] = len(reverts) + 1
        if node["optional"] and state == "idle" and (run_end is not None or not running_run):
            node["note"] = "not ticked"
        if nid in _BACKGROUND:
            node["last_sent_ts"] = ended_ts
            node["note"] = _ago("sent", ended_ts, now) if ended_ts is not None else "no writes yet"
        nodes.append(node)

    by_id = {n["id"]: n for n in nodes}
    edges = []
    for s, t, kind, label in EDGES:
        src = by_id.get(s)
        is_active = False
        if kind == "back":
            is_active = retrying and current in ("coder", "verifier")
        elif t in _BACKGROUND:
            is_active = by_id[t]["status"] == "running"  # a pulse along the side line while a write goes out
        elif current and t == current and kind != "side":
            is_active = True
        edges.append({"id": f"{s}->{t}", "source": s, "target": t, "kind": kind, "label": label,
                      "active": is_active, "status": "failed" if (kind == "back" and retrying) else
                      (src["status"] if src else "idle"),
                      "dashed": kind == "side" or bool(by_id.get(t, {}).get("optional"))})
    for nid, group in extra.items():  # a new agent hangs off the stage before it in time
        first = owned[nid][0] if owned[nid] else None
        prev = owner_before(first, None) if first is not None else None
        if prev and not prev.startswith("agent:"):
            edges.append({"id": f"{prev}->{nid}", "source": prev, "target": nid, "kind": "flow", "label": None,
                          "active": current == nid, "status": by_id[prev]["status"], "dashed": False})

    groups = []
    for g in GROUPS:
        members = [n for n in nodes if n["group"] == g["id"]]
        meta = {}
        if g["id"] == "feature" and selected:
            f = features.get(selected, {})
            order = list(features)
            meta = {"feature": selected, "title": f.get("title") or "", "index": order.index(selected) + 1,
                    "total": len(order), "attempts": len(reverts) + 1 if owned.get("coder") else None}
        groups.append({**g, "status": aggregate(n["status"] for n in members), "meta": meta})

    return {"nodes": nodes, "edges": edges, "groups": groups, "current": current,
            "features": list(features.values()), "feature": selected, "running_feature": current_feature,
            "running": running_run, "verdict": run_end.get("verdict") if run_end else None,
            "metrics": _run_metrics(events, status, run_end, now, usage),
            "health": _run_health(events, running_run, now)}


def aggregate(statuses) -> str:
    seen = set(statuses)
    for s in ("failed", "running", "pending", "completed"):
        if s in seen:
            return s
    return "idle"


def _background_state(mine: list[dict], now: float, running_run: bool) -> str:
    """A background stage blinks only just after a write or push went out; a failed last send shows red."""
    if not mine:
        return "idle"
    last = mine[-1]
    if _is_bad(last):
        return "failed"
    ts = last.get("ts")
    if running_run and isinstance(ts, (int, float)) and now - ts <= TRAIL_ACTIVE_S:
        return "running"
    return "idle"


def _ago(verb: str, ts: float, now: float) -> str:
    s = max(0, round(now - ts))
    if s < 60:
        return f"{verb} {s}s ago"
    if s < 3600:
        return f"{verb} {s // 60}m ago"
    return f"{verb} {s // 3600}h ago"


def _workspace_metrics(nid: str, mine: list[dict]) -> dict:
    out: dict = {}
    shas = [e.get("sha") for e in mine if e.get("kind") in ("checkpoint", "delivery") and e.get("sha")]
    if shas:
        out["last_sha"] = str(shas[-1])[:12]
        out["checkpoints"] = len(shas)
    reverts = [e for e in mine if e.get("kind") == "revert"]
    if reverts:
        out["reverts"] = len(reverts)
        out["revert_reasons"] = dict(Counter(str(e.get("reason") or "?") for e in reverts))
    return out


def _specialise(nid, mine, inputs, outputs, metrics, status, delivery, guards, features, selected) -> None:
    """Fill the inputs, outputs and metrics a stage is best read by; generic first/last fields stay otherwise."""
    last = lambda kind: next((e for e in reversed(mine) if e.get("kind") == kind), None)  # noqa: E731
    if nid == "problem":
        start = last("run_start") or {}
        problem = str(start.get("problem") or "")
        inputs.clear()
        inputs.update({"problem": _trim(problem, 600) if problem else None, "repo": _trim(start.get("repo_source")),
                       "team": _trim(start.get("team"))})
        budget = last("budget") or {}
        outputs.clear()
        outputs.update({"run_id": start.get("run_id"), "budget_s": budget.get("run_budget_s"),
                        "deadline_ts": budget.get("deadline_ts")})
    elif nid == "intake":
        tried = [e.get("name") for e in mine if e.get("kind") == "stack_try"]
        if tried:
            inputs["stacks_tried"] = _trim(tried)
        base = last("baseline")
        if base:
            outputs.update({"baseline_passed": base.get("passed"), "baseline_failed": base.get("failed")})
    elif nid == "manager":
        plan = last("manager")
        if plan:
            outputs["features"] = _trim([f"{f.get('id')} {f.get('title', '')}" for f in plan.get("features") or []])
        asked = last("questions_posted")
        if asked:
            inputs["questions"] = _trim(asked.get("ids"))
        shown = last("approval_requested")
        if shown:
            done = last("approval_done") or {}
            state = {"approve": f"approved by {done.get('by') or 'a person'}", "change": "changes asked for",
                     "none": "nobody decided"}.get(done.get("action"), "waiting")
            if done.get("digest") != shown.get("digest") or (done.get("ts") or 0) < (shown.get("ts") or 0):
                state = "waiting"
            inputs["approval"] = _trim(f"round {shown.get('round')}, {state}")
    elif nid == "planner" and selected:
        f = features.get(selected, {})
        inputs.update({"feature": selected, "title": f.get("title")})
    elif nid == "test_writer":
        written = last("tests_written")
        if written:
            outputs.update({"files": _trim(written.get("files")), "holdout": _trim(written.get("holdout")),
                            "attempt": written.get("attempt")})
    elif nid == "verifier":
        runs = [e for e in mine if e.get("kind") == "verify"]
        metrics["test_runs"] = len(runs)
        metrics["reverts"] = sum(1 for e in mine if e.get("kind") == "revert")
    elif nid == "scans_review":
        metrics["scans"] = {"secrets": guards["secrets"]["blocked"], "standards": guards["standards"],
                            "security": guards["security"]}
        review = last("review")
        if review:
            outputs.update({"approved": review.get("approved"), "required_changes": _trim(review.get("required_changes"))})
    elif nid == "commit":
        cp = last("checkpoint")
        if cp:
            outputs["sha"] = str(cp.get("sha") or "")[:12]
    elif nid == "trail":
        outputs.update({"verdict": status.get("verdict"), "delivery_branch": status.get("delivery_branch"),
                        "files": "status.md, report.md"})
        sends = [e for e in mine if e.get("kind") in QUIET_KINDS]
        metrics.update({"writes": sum(e.get("kind") == "status_write" for e in sends),
                        "pushes": sum(e.get("kind") != "status_write" for e in sends),
                        "failed_sends": sum(_is_bad(e) for e in sends)})
    key = {"build_check": "build", "pr": "pr", "ci_checks": "checks", "merge": "merge", "deploy": "deploy"}.get(nid)
    if key and delivery.get(key):
        outputs.clear()
        outputs.update(_scalars(delivery[key]))


def _run_metrics(events, status, run_end, now, usage) -> dict:
    calls = [e for e in events if e.get("kind") == "llm_call"]
    lat = [float(c["latency_s"]) for c in calls if isinstance(c.get("latency_s"), (int, float))]
    first = next((e.get("ts") for e in events if isinstance(e.get("ts"), (int, float))), None)
    finish = run_end.get("ts") if run_end else now
    deadline = status.get("deadline_ts")
    if deadline is None:
        budget = next((e for e in reversed(events) if e.get("kind") == "budget"), None)
        deadline = budget.get("deadline_ts") if budget else None
    feats = status.get("features") or []
    return {
        "elapsed_s": round(finish - first) if first is not None and finish is not None else None,
        "budget_left_s": round(max(0.0, deadline - now)) if isinstance(deadline, (int, float)) and not run_end else None,
        "features_done": status.get("features_done", sum(1 for f in feats if isinstance(f, dict)
                                                         and f.get("status") == "done")),
        "features_total": len(feats) if feats else None,
        "tests_passed": status.get("tests_passed"), "tests_total": status.get("tests_total"),
        "llm_calls": len(calls),
        "tokens": sum((c.get("prompt_tokens") or 0) + (c.get("completion_tokens") or 0) for c in calls),
        "cost_usd": status.get("cost_usd"),
        "latency_p95_s": _pct(lat, 0.95),
        "errors": sum(1 for e in events if _is_bad(e)),
        "by_agent": usage,
    }


def _run_health(events, running_run, now) -> dict:
    last_ts = next((e.get("ts") for e in reversed(events) if isinstance(e.get("ts"), (int, float))
                    and e.get("kind") not in QUIET_KINDS), None)  # the trail's own lines are not progress
    recent = [e for e in events if e.get("kind") == "llm_call" and isinstance(e.get("ts"), (int, float))
              and e["ts"] >= now - LLM_WINDOW_S]
    failed = sum(1 for e in recent if e.get("ok") is False)
    since = round(now - last_ts) if last_ts is not None else None
    return {
        "process": "running" if running_run else "stopped",
        "last_event_s": since,
        "heartbeat": "none" if since is None else ("stale" if running_run and since > HEARTBEAT_STALE_S else "ok"),
        "llm_recent_calls": len(recent),
        "llm_error_rate": round(failed / len(recent), 3) if recent else None,
        "llm_active": any(e["ts"] >= now - CALL_ACTIVE_S for e in recent),
    }
