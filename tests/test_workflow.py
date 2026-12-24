"""The workflow graph built from a run's events: stages, edges, statuses, the per-feature loop, metrics, health."""

from factory.workflow import EDGES, STAGES, aggregate, build_workflow, stage_of

NOW = 10_000.0


class Log:
    """Builds an event list with rising timestamps."""

    def __init__(self, start: float = NOW - 1000):
        self.ts = start
        self.events: list[dict] = []

    def __call__(self, agent: str, kind: str, **fields) -> "Log":
        self.ts += 1
        self.events.append({"ts": self.ts, "agent": agent, "kind": kind, **fields})
        return self


def start_run(log: Log) -> Log:
    log("orchestrator", "run_start", run_id="r1", problem="Add tags\nand search", repo_source="/repo", team="t")
    log("orchestrator", "budget", run_budget_s=3600, deadline_ts=NOW + 600)
    log("stack", "stack_try", name="python-pytest", ok=True)
    log("orchestrator", "baseline", passed=10, failed=0, crashed=False)
    log("analyst", "llm_call", ok=True, latency_s=2.0, prompt_tokens=100, completion_tokens=50, model="m1")
    log("orchestrator", "context", chars=1200)
    log("manager", "manager", features=[{"id": "F1", "title": "Tags"}, {"id": "F2", "title": "Search"}])
    return log


def feature(log: Log, fid: str, title: str, *, reverts: int = 0, end: str | None = "done") -> Log:
    log("orchestrator", "feature_start", id=fid, title=title, index=1, total=2)
    log("planner", "llm_call", feature=fid, ok=True, latency_s=1.0, prompt_tokens=10, completion_tokens=5)
    log("orchestrator", "tests_written", feature=fid, files=["tests/test_x.py"], holdout=["tests/test_h.py"])
    for _ in range(reverts):
        log("coder", "llm_call", feature=fid, ok=True, latency_s=3.0, prompt_tokens=10, completion_tokens=5)
        log("orchestrator", "verify", feature=fid, passed=10, failed=2, crashed=False)
        log("orchestrator", "revert", feature=fid, reason="regression")
    log("coder", "llm_call", feature=fid, ok=True, latency_s=3.0, prompt_tokens=10, completion_tokens=5)
    log("orchestrator", "verify", feature=fid, passed=12, failed=0, crashed=False)
    log("orchestrator", "holdout_check", feature=fid, passed=2, failed=0, crashed=False)
    log("orchestrator", "review", feature=fid, approved=True, required_changes=[])
    log("orchestrator", "checkpoint", feature=fid, sha="abcdef1234567")
    if end:
        log("orchestrator", "feature_end", id=fid, status=end, summary="ok" if end == "done" else "tests stay red")
    return log


def nodes_of(graph: dict) -> dict:
    return {n["id"]: n for n in graph["nodes"]}


def edges_by(graph: dict) -> dict:
    return {(e["source"], e["target"]): e for e in graph["edges"]}


def test_every_stage_of_the_diagram_is_a_node():
    g = build_workflow([], {}, active=False, now=NOW)
    nodes = nodes_of(g)
    expected = ["problem", "intake", "analyst", "manager", "planner", "test_writer", "coder", "verifier", "holdout",
                "scans_review", "commit", "delivery", "trail", "build_check", "pr", "ci_checks", "merge", "deploy"]
    assert list(nodes) == expected
    assert nodes["coder"]["label"] == "Coder" and nodes["coder"]["sub"] == "Aider, guarded edits"
    assert {n for n in nodes if nodes[n]["group"] == "feature"} == {
        "planner", "test_writer", "coder", "verifier", "holdout", "scans_review", "commit"}
    assert {n for n in nodes if nodes[n]["group"] == "ship"} == {"build_check", "pr", "ci_checks", "merge", "deploy"}
    assert nodes["merge"]["optional"] and nodes["deploy"]["optional"] and not nodes["pr"]["optional"]
    assert nodes["trail"]["side"]
    assert all(nodes[s["id"]]["slot"] == list(s["slot"]) for s in STAGES)
    assert [g_["id"] for g_ in g["groups"]] == ["feature", "ship"]


def test_edges_match_the_diagram():
    g = build_workflow([], {}, active=False, now=NOW)
    edges = {(e["source"], e["target"]): e for e in g["edges"]}
    assert edges[("verifier", "coder")]["kind"] == "back"
    assert edges[("verifier", "coder")]["label"] == "red: revert and retry"
    assert edges[("verifier", "holdout")]["label"] == "green"
    assert edges[("commit", "delivery")]["label"] == "after each feature"
    assert edges[("group:feature", "trail")]["dashed"]
    assert edges[("ci_checks", "merge")]["dashed"] and edges[("merge", "deploy")]["dashed"]
    assert len(edges) == len(EDGES)


def test_a_run_that_has_not_started_is_all_idle():
    g = build_workflow([], {}, active=False, now=NOW)
    assert {n["status"] for n in g["nodes"]} == {"idle"}
    assert g["current"] is None and g["feature"] is None
    assert g["health"]["heartbeat"] == "none"


def test_mid_run_statuses_follow_the_running_stage():
    log = feature(start_run(Log()), "F1", "Tags")
    log("orchestrator", "feature_start", id="F2", title="Search", index=2, total=2)
    log("orchestrator", "tests_written", feature="F2", files=["tests/test_s.py"])
    g = build_workflow(log.events, {}, active=True, now=NOW)
    nodes = nodes_of(g)
    assert g["current"] == "test_writer" and g["feature"] == "F2" and g["running"]
    assert nodes["test_writer"]["status"] == "running"
    for nid in ("problem", "intake", "analyst", "manager", "planner"):
        assert nodes[nid]["status"] == "completed", nid
    for nid in ("coder", "verifier", "holdout", "scans_review", "commit"):
        assert nodes[nid]["status"] == "pending", nid
    edges = {(e["source"], e["target"]): e for e in g["edges"]}
    assert edges[("planner", "test_writer")]["active"]
    assert not edges[("test_writer", "coder")]["active"]


def test_retry_loop_counts_attempts_and_lights_the_red_edge_only_while_red():
    log = feature(start_run(Log()), "F1", "Tags", reverts=2, end=None)
    g = build_workflow(log.events, {}, active=True, now=NOW)
    assert nodes_of(g)["coder"]["attempts"] == 3
    back = next(e for e in g["edges"] if e["kind"] == "back")
    assert not back["active"]  # the last verify was green and checkpointed

    log2 = start_run(Log())
    log2("orchestrator", "feature_start", id="F1", title="Tags", index=1, total=2)
    log2("coder", "llm_call", feature="F1", ok=True, latency_s=1.0)
    log2("orchestrator", "verify", feature="F1", passed=1, failed=3, crashed=False)
    log2("orchestrator", "revert", feature="F1", reason="regression")
    g2 = build_workflow(log2.events, {}, active=True, now=NOW)
    back2 = next(e for e in g2["edges"] if e["kind"] == "back")
    assert back2["active"] and back2["status"] == "failed"
    assert g2["groups"][0]["meta"]["attempts"] == 2


def test_selecting_an_earlier_feature_shows_its_finished_loop():
    log = feature(start_run(Log()), "F1", "Tags")
    log("orchestrator", "feature_start", id="F2", title="Search", index=2, total=2)
    log("planner", "llm_call", feature="F2", ok=True, latency_s=1.0)
    g = build_workflow(log.events, {}, active=True, now=NOW, feature="F1")
    nodes = nodes_of(g)
    assert g["feature"] == "F1" and g["running_feature"] == "F2"
    assert g["current"] is None  # the running stage is in F2, not on screen
    for nid in ("planner", "test_writer", "coder", "verifier", "holdout", "scans_review", "commit"):
        assert nodes[nid]["status"] == "completed", nid
    assert nodes["commit"]["outputs"]["sha"] == "abcdef123456"
    assert [f["id"] for f in g["features"]] == ["F1", "F2"]
    assert g["groups"][0]["meta"]["feature"] == "F1" and g["groups"][0]["meta"]["index"] == 1


def test_an_unknown_feature_falls_back_to_the_current_one():
    log = feature(start_run(Log()), "F1", "Tags")
    g = build_workflow(log.events, {}, active=False, now=NOW, feature="F9")
    assert g["feature"] == "F1"


def test_open_questions_make_the_manager_pending():
    log = start_run(Log())
    log("manager", "questions_posted", ids=["Q1"])
    log("manager", "questions_wait", ids=["Q1"], timeout_s=600, deadline_ts=NOW + 300)
    nodes = nodes_of(build_workflow(log.events, {}, active=True, now=NOW))
    assert nodes["manager"]["status"] == "pending"
    assert nodes["manager"]["inputs"]["questions"] == "Q1"
    log("manager", "questions_done", answered=["Q1"], defaulted=0)
    assert nodes_of(build_workflow(log.events, {}, active=True, now=NOW))["manager"]["status"] == "running"


def test_a_failed_feature_fails_the_stage_that_held_the_work():
    log = start_run(Log())
    log("orchestrator", "feature_start", id="F1", title="Tags", index=1, total=1)
    log("coder", "llm_call", feature="F1", ok=True, latency_s=1.0)
    log("orchestrator", "verify", feature="F1", passed=1, failed=3, crashed=False)
    log("orchestrator", "feature_end", id="F1", status="failed", summary="tests stay red after 6 loops")
    g = build_workflow(log.events, {}, active=True, now=NOW)
    verifier = nodes_of(g)["verifier"]
    assert verifier["status"] == "failed"
    assert "tests stay red after 6 loops" in verifier["errors"]
    assert g["groups"][0]["status"] == "failed"


def test_a_skipped_feature_is_listed_as_skipped_and_runs_no_stage():
    log = feature(start_run(Log()), "F1", "Tags", end="failed")
    log("orchestrator", "feature_skipped", id="F2", title="Search", needs=["F1"], summary="needs F1, which failed")
    g = build_workflow(log.events, None, active=True, now=NOW)
    assert [(f["id"], f["status"]) for f in g["features"]] == [("F1", "failed"), ("F2", "skipped")]
    assert g["feature"] == "F1"  # the loop on screen stays the last one that ran
    picked = build_workflow(log.events, None, active=True, now=NOW, feature="F2")
    assert {n["status"] for n in picked["nodes"] if n["group"] == "feature"} == {"idle"}
    log("orchestrator", "feature_unblocked", id="F2")
    assert build_workflow(log.events, None, active=True, now=NOW)["features"][1]["status"] == "pending"


def test_failed_ci_checks_and_optional_steps_after_the_run():
    log = feature(start_run(Log()), "F1", "Tags")
    log("orchestrator", "delivery", branch="factory/r1", ok=True, sha="abc")
    log("orchestrator", "build_check", status="passed", cmd=["make"], tail="")
    log("orchestrator", "pr", ok=True, url="https://github.com/o/r/pull/1", number=1)
    log("orchestrator", "pr_checks", result="failed", failed=["lint"], counts={})
    log("orchestrator", "ticket", failure="checks", ok=True, url="https://github.com/o/r/issues/2")
    log("orchestrator", "run_end", verdict="partial", features_done=1, features_total=1, error=None)
    g = build_workflow(log.events, {"verdict": "partial"}, active=False, now=NOW)
    nodes = nodes_of(g)
    assert nodes["delivery"]["status"] == "completed" and nodes["pr"]["status"] == "completed"
    assert nodes["pr"]["outputs"]["url"] == "https://github.com/o/r/pull/1"
    assert nodes["ci_checks"]["status"] in ("failed", "completed")
    assert nodes["merge"]["status"] == "idle" and nodes["merge"]["note"] == "not ticked"
    assert nodes["deploy"]["status"] == "idle"
    assert nodes["trail"]["status"] == "idle" and nodes["trail"]["background"] and g["verdict"] == "partial"
    assert nodes["trail"]["duration_s"] is None and nodes["trail"]["note"] == "no writes yet"
    assert not g["running"] and g["current"] is None
    assert {n["status"] for n in g["nodes"]} <= {"idle", "completed", "failed"}


def test_trail_pushes_never_take_the_running_stage():
    log = start_run(Log())
    log("orchestrator", "feature_start", id="F1", title="Tags", index=1, total=2)
    log("coder", "llm_call", feature="F1", ok=True, latency_s=3.0, prompt_tokens=10, completion_tokens=5)
    log("reporter", "floor_push", type="heartbeat", host="floor", ok=True, http_status=200)
    log("reporter", "status_write", files=["status.json", "status.md"], features_done=0, tests="0 of 0")
    g = build_workflow(log.events, {}, active=True, now=log.ts + 2)
    nodes = nodes_of(g)
    assert g["current"] == "coder" and nodes["coder"]["status"] == "running"
    trail = nodes["trail"]
    assert trail["status"] == "running" and trail["background"] and trail["note"] == "sent 2s ago"
    assert trail["metrics"]["writes"] == 1 and trail["metrics"]["pushes"] == 1
    assert [e["kind"] for e in trail["logs"]] == ["floor_push", "status_write"]
    assert edges_by(g)[("group:feature", "trail")]["active"]
    # a few seconds later the trail rests again; the coder still holds the run
    later = build_workflow(log.events, {}, active=True, now=log.ts + 60)
    assert nodes_of(later)["trail"]["status"] == "idle" and nodes_of(later)["trail"]["note"] == "sent 1m ago"
    assert later["current"] == "coder" and not edges_by(later)[("group:feature", "trail")]["active"]
    # the trail's own lines are not progress: the heartbeat counts from the coder's last event
    assert later["health"]["last_event_s"] == 62


def test_a_failed_push_marks_the_trail_failed():
    log = start_run(Log())
    log("reporter", "status_push", host="organisers", ok=False, error="HTTP 500")
    g = build_workflow(log.events, {}, active=True, now=log.ts + 30)
    assert nodes_of(g)["trail"]["status"] == "failed" and nodes_of(g)["trail"]["metrics"]["failed_sends"] == 1
    assert g["current"] == "manager"


def test_pr_checks_failed_marks_ci_checks_failed():
    log = start_run(Log())
    log("orchestrator", "pr_checks", result="failed", failed=["lint"], counts={})
    nodes = nodes_of(build_workflow(log.events, {}, active=False, now=NOW))
    assert nodes["ci_checks"]["status"] == "failed"
    assert nodes["ci_checks"]["errors"]


def test_a_skipped_pr_is_idle_not_failed():
    log = start_run(Log())
    log("orchestrator", "pr", ok=False, skipped=True, reason="push is off")
    assert nodes_of(build_workflow(log.events, {}, active=False, now=NOW))["pr"]["status"] == "idle"


def test_run_end_error_lands_on_the_stage_that_held_the_work():
    log = Log()
    log("orchestrator", "run_start", run_id="r1", problem="x", repo_source="/r")
    log("stack", "stack_try", name="?", ok=False, reason="no stack")
    log("orchestrator", "stack_unknown", error="no stack matches")
    log("orchestrator", "run_end", verdict="error", error="no stack matches", features_done=0, features_total=0)
    nodes = nodes_of(build_workflow(log.events, {}, active=False, now=NOW))
    assert nodes["intake"]["status"] == "failed"
    assert "no stack matches" in nodes["intake"]["errors"]


def test_scans_feed_the_scans_and_review_stage():
    log = start_run(Log())
    log("orchestrator", "feature_start", id="F1", title="Tags", index=1, total=1)
    log("orchestrator", "secrets_found", feature="F1", files=["a.py"])
    log("orchestrator", "security_advisory", feature="F1", findings=[])
    log("reviewer", "llm_call", feature="F1", ok=True, latency_s=1.0)
    log("orchestrator", "review", feature="F1", approved=False, required_changes=["fix it"])
    node = nodes_of(build_workflow(log.events, {}, active=True, now=NOW))["scans_review"]
    assert node["status"] == "running"
    assert node["metrics"]["scans"]["secrets"] == 1
    assert node["outputs"]["approved"] is False
    assert any(s["id"] == "llm" for s in node["deps"]["services"])


def test_an_unknown_agent_becomes_a_node_in_its_group():
    log = start_run(Log())
    log("orchestrator", "feature_start", id="F1", title="Tags", index=1, total=1)
    log("security_scanner", "scan", feature="F1", found=0)
    g = build_workflow(log.events, {}, active=True, now=NOW)
    node = nodes_of(g)["agent:security_scanner"]
    assert node["group"] == "feature" and node["slot"] is None and node["status"] == "running"
    assert node["label"] == "Security Scanner"
    assert any(e["target"] == "agent:security_scanner" for e in g["edges"])


def test_orchestrator_kinds_are_placed_by_kind():
    assert stage_of({"agent": "orchestrator", "kind": "verify"}) == "verifier"
    assert stage_of({"agent": "orchestrator", "kind": "revert"}) == "verifier"
    assert stage_of({"agent": "orchestrator", "kind": "holdout_check"}) == "holdout"
    assert stage_of({"agent": "orchestrator", "kind": "tests_reassessed"}) == "test_writer"
    assert stage_of({"agent": "orchestrator", "kind": "pr_review"}) == "pr"
    assert stage_of({"agent": "coder", "kind": "llm_call"}) == "coder"
    assert stage_of({"agent": "orchestrator", "kind": "something_new"}) is None


def test_metrics_and_health():
    log = feature(start_run(Log()), "F1", "Tags", end=None)
    log("coder", "llm_call", feature="F1", ok=False, latency_s=9.0, error="rate limited")
    log.events[-1]["ts"] = NOW - 5
    g = build_workflow(log.events, {"cost_usd": 1.25, "tests_passed": 12, "tests_total": 12,
                                    "features": [{"id": "F1", "status": "running"}]}, active=True, now=NOW)
    m, hl = g["metrics"], g["health"]
    assert m["llm_calls"] == 4 and m["tokens"] > 0 and m["cost_usd"] == 1.25
    assert m["budget_left_s"] == 600 and m["latency_p95_s"] == 9.0
    assert m["tests_passed"] == 12 and m["features_total"] == 1
    assert hl["process"] == "running" and hl["heartbeat"] == "ok" and hl["llm_active"]
    assert hl["llm_recent_calls"] == 1 and hl["llm_error_rate"] == 1.0  # only the failed call is recent
    coder = nodes_of(g)["coder"]
    assert coder["metrics"]["llm_calls"] == 2 and coder["metrics"]["llm_failed"] == 1
    assert coder["status"] == "running"


def test_a_quiet_running_run_has_a_stale_heartbeat():
    log = start_run(Log(start=NOW - 10_000))
    assert build_workflow(log.events, {}, active=True, now=NOW)["health"]["heartbeat"] == "stale"


def test_logs_are_capped_and_strings_trimmed():
    log = start_run(Log())
    for i in range(80):
        log("analyst", "context", chars=i, note="x" * 1000)
    node = nodes_of(build_workflow(log.events, {}, active=False, now=NOW))["analyst"]
    assert len(node["logs"]) == 50
    assert node["logs"][-1]["fields"]["chars"] == 79
    assert len(node["logs"][-1]["fields"]["note"]) <= 160
    assert len(node["outputs"]["note"]) <= 300


def test_aggregate_prefers_the_worst_status():
    assert aggregate(["completed", "failed", "running"]) == "failed"
    assert aggregate(["completed", "pending"]) == "pending"
    assert aggregate([]) == "idle"


def test_an_open_approval_makes_the_manager_pending():
    log = start_run(Log())
    log("manager", "approval_requested", digest="d1", round=1)
    log("manager", "approval_wait", digest="d1", timeout_s=1800, deadline_ts=NOW + 300)
    nodes = nodes_of(build_workflow(log.events, {}, active=True, now=NOW))
    assert nodes["manager"]["status"] == "pending"
    assert nodes["manager"]["inputs"]["approval"] == "round 1, waiting"
    log("manager", "approval_done", digest="d1", action="approve", by="Asha", note="")
    nodes = nodes_of(build_workflow(log.events, {}, active=True, now=NOW))
    assert nodes["manager"]["status"] == "running"
    assert nodes["manager"]["inputs"]["approval"] == "round 1, approved by Asha"


def test_the_approval_stop_stays_on_the_manager():
    log = start_run(Log())
    log("orchestrator", "approval_stop", reason="nobody decided on the plan in time")
    log("orchestrator", "size_stop", size="fix", features=3, limit=1, reason="too big for a fix")
    assert set(nodes_of(build_workflow(log.events, {}, active=True, now=NOW))) == set(
        nodes_of(build_workflow(start_run(Log()).events, {}, active=True, now=NOW)))
