"""Reporting to the Factory Floor screen: config from .env, payloads, the reporter thread, and a whole run."""

import json
import socket
import threading
import time
from datetime import datetime, timezone

import pytest

from factory import floor
from factory.events import RunLog
from factory.floor import (
    FloorConfig, FloorReporter, current_stage, done_event, floor_stages, floor_status, heartbeat, load_floor_config,
    post, usage,
)
from factory.floor_mock import make_server
from factory.reporter import build_status
from tests.test_run_problem import (  # noqa: F401  (fixtures)
    ScriptedFeatures, done, events_of, go, make_hooks, problem, settings,
)

TOKEN = "ft_secret_123"


def status_of(events):
    return build_status(events, datetime.now(timezone.utc))


@pytest.fixture
def mock():
    srv = make_server("127.0.0.1", 0, {TOKEN: "alpha"})
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    srv.url = f"http://127.0.0.1:{srv.server_port}/v1/events"
    yield srv
    srv.shutdown()
    srv.server_close()


def closed_port_url() -> str:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return f"http://127.0.0.1:{port}/v1/events"


def wait_for(predicate, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def received_types(srv) -> list[str]:
    return [m["type"] for m in reversed(srv.floor.snapshot()["log"]) if m["code"] == 202]


# ---- config ----

def test_config_reads_dotenv_and_the_environment_wins(tmp_path):
    env = tmp_path / ".env"
    env.write_text('FACTORY_FLOOR_URL=http://file:8787/v1/events\nFACTORY_FLOOR_TOKEN="from-file"\n')
    cfg = load_floor_config(60, env_file=env, environ={})
    assert cfg.url == "http://file:8787/v1/events" and cfg.token == "from-file"
    cfg = load_floor_config(30, env_file=env, environ={"FACTORY_FLOOR_TOKEN": "from-env"})
    assert cfg.token == "from-env" and cfg.interval_s == 30


def test_the_team_id_is_lower_case_and_the_env_wins_over_team_name(tmp_path):
    env = tmp_path / ".env"
    env.write_text("FACTORY_FLOOR_URL=http://x/v1/events\n")
    assert load_floor_config(env_file=env, environ={}, team="PromptStorm").team == "promptstorm"
    env.write_text("FACTORY_FLOOR_URL=http://x/v1/events\nFACTORY_FLOOR_TEAM=PromptStorm\n")
    assert load_floor_config(env_file=env, environ={}, team="Other").team == "promptstorm"
    assert load_floor_config(env_file=env, environ={}).team == "promptstorm"


def test_no_url_means_no_reporting(tmp_path):
    assert load_floor_config(env_file=tmp_path / "missing.env", environ={}) is None
    (tmp_path / ".env").write_text("FACTORY_FLOOR_URL=\n")
    assert load_floor_config(env_file=tmp_path / ".env", environ={}) is None


# ---- payloads ----

def test_stages_meet_the_guide_limits():
    stages = floor_stages()
    assert 1 <= len(stages) <= 20 and all(len(s) <= 30 for s in stages)
    assert len({s.lower() for s in stages}) == len(stages) and "Trail" not in stages


def test_the_stage_follows_the_last_event_that_names_one():
    events = [{"ts": 1, "agent": "orchestrator", "kind": "run_start"},
              {"ts": 2, "agent": "coder", "kind": "llm_call"},
              {"ts": 3, "agent": "orchestrator", "kind": "run_end", "verdict": "full_green"}]  # trail: a side output
    assert current_stage(events) == "Coder"
    assert current_stage([]) == floor_stages()[0]


def test_the_trails_own_lines_are_quiet_for_the_floor():
    assert {"status_write", "status_push", "floor_push"} <= set(floor._QUIET_KINDS)
    events = [{"ts": 1, "agent": "coder", "kind": "llm_call"},
              {"ts": 2, "agent": "reporter", "kind": "status_write", "files": ["status.md"]}]
    assert current_stage(events) == "Coder"


@pytest.mark.parametrize("status, expected", [
    ({"verdict": None, "questions": [], "stuck_on": "nothing"}, "working"),
    ({"verdict": None, "questions": [{"id": "q1"}], "stuck_on": "waiting"}, "waiting_on_human"),
    ({"verdict": None, "questions": [], "stuck_on": "rate limited by the model provider"}, "working"),
    ({"verdict": None, "questions": [], "stuck_on": "error: boom"}, "blocked"),
    ({"verdict": "error"}, "blocked"),
    ({"verdict": "partial"}, "done"),
])
def test_status_is_one_of_the_four(status, expected):
    assert floor_status(status) == expected


def test_usage_is_running_totals_per_model_with_cost_when_priced():
    events = [{"kind": "llm_call", "alias": "smart", "model": "groq/llama", "prompt_tokens": 1000,
               "completion_tokens": 200},
              {"kind": "llm_call", "alias": "smart", "model": "groq/llama", "prompt_tokens": 500},
              {"kind": "llm_call", "alias": "cheap", "prompt_tokens": 10, "completion_tokens": 5}]
    u = usage(events, {"smart": 2.0})
    assert u["llm_calls"] == 3
    llama, cheap = u["by_model"]
    assert llama == {"model": "groq/llama", "input_tokens": 1500, "output_tokens": 200, "cost_usd": 0.0034}
    assert cheap == {"model": "cheap", "input_tokens": 10, "output_tokens": 5}  # no price: the server works it out


def test_heartbeat_carries_progress_tests_and_a_short_now():
    events = [{"ts": 1, "agent": "orchestrator", "kind": "run_start", "repo_source": "https://github.com/o/r"},
              {"ts": 2, "agent": "manager", "kind": "manager", "features": [{"id": "f1", "title": "a"},
                                                                            {"id": "f2", "title": "b"}]},
              {"ts": 3, "agent": "orchestrator", "kind": "feature_start", "id": "f1", "index": 1, "total": 2,
               "title": "x" * 400},
              {"ts": 4, "agent": "verifier", "kind": "verify", "passed": 9, "failed": 3}]
    hb = heartbeat(events, status_of(events), FloorConfig("http://x", "t"), now_ts=5)
    assert hb["type"] == "heartbeat" and hb["stage"] == "Verifier" and hb["status"] == "working"
    assert hb["progress"] == {"done": 0, "total": 2} and hb["tests"] == {"passed": 9, "failed": 3}
    assert len(hb["now"]) <= 200 and hb["now"].startswith("Verifier: 1 of 2")
    assert hb["links"] == {"repo": "https://github.com/o/r"} and hb["agents_active"] >= 1


def test_done_message_sums_up_the_run():
    final = {"type": "heartbeat", "stage": "Green commit", "tests": {"passed": 44, "failed": 0}}
    d = done_event(final, "full_green", {"features_done": 7, "task_total": 7})
    assert d["type"] == "done" and d["status"] == "done"
    assert d["message"] == "verdict full_green, 7/7 features done, 44/44 tests passing"


def test_done_message_counts_skipped_features():
    features = [{"id": "f1", "status": "failed"}, {"id": "f2", "status": "skipped"}, {"id": "f3", "status": "done"}]
    d = done_event({"type": "heartbeat", "stage": "Green commit"}, "partial",
                   {"features_done": 1, "task_total": 3, "features": features})
    assert d["message"] == "verdict partial, 1/3 features done, 1 skipped"


# ---- sending ----

def test_an_unreachable_server_never_raises():
    code, error = post(FloorConfig(closed_port_url(), TOKEN), {"type": "heartbeat"}, timeout=1)
    assert code is None and error


def test_the_reporter_sends_pipeline_heartbeats_stage_changes_and_done(tmp_path, mock):
    log = RunLog(tmp_path / "events.jsonl")
    log.log("orchestrator", "run_start", run_id="r1", team="alpha")
    rep = FloorReporter(FloorConfig(mock.url, TOKEN, interval_s=0.3), log, debounce_s=0.05).start()
    assert wait_for(lambda: received_types(mock)[:2] == ["pipeline", "heartbeat"])
    log.log("planner", "plan")  # a new stage: sent straight away, not at the next heartbeat
    assert wait_for(lambda: "stage_change" in received_types(mock))
    assert wait_for(lambda: received_types(mock).count("heartbeat") >= 2)  # the interval keeps beating
    log.log("orchestrator", "questions_done", answered=["q1"], defaulted=[])
    assert wait_for(lambda: "human_intervention" in received_types(mock))
    rep.finish("full_green")
    tile = mock.floor.snapshot()["teams"][0]
    assert received_types(mock)[-1] == "done" and tile["status"] == "done" and tile["place"] == 1
    assert tile["stages"] == floor_stages() and tile["human_interventions"] == 1
    pushes = [e for e in log.read() if e["kind"] == "floor_push"]
    assert pushes and all(p["ok"] for p in pushes)
    assert TOKEN not in (tmp_path / "events.jsonl").read_text()


def test_a_stopped_run_sends_blocked_not_done(tmp_path, mock):
    log = RunLog(tmp_path / "events.jsonl")
    rep = FloorReporter(FloorConfig(mock.url, TOKEN, interval_s=60), log).start()
    assert wait_for(lambda: "heartbeat" in received_types(mock))
    rep.finish(None, KeyboardInterrupt())
    tile = mock.floor.snapshot()["teams"][0]
    assert tile["status"] == "blocked" and tile["place"] is None and "done" not in received_types(mock)


def test_a_wrong_token_is_logged_and_never_raises(tmp_path, mock):
    log = RunLog(tmp_path / "events.jsonl")
    rep = FloorReporter(FloorConfig(mock.url, "wrong", interval_s=60), log, done_backoff_s=0).start()
    rep.finish("full_green")
    codes = {e.get("http_status") for e in log.read() if e["kind"] == "floor_push"}
    assert codes == {401}


def test_every_message_carries_the_team_id(tmp_path):
    sent = []

    class Response:
        status = 202

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def opener(request, timeout):
        sent.append(json.loads(request.data))
        return Response()

    log = RunLog(tmp_path / "e.jsonl")
    rep = FloorReporter(FloorConfig("http://x/v1/events", TOKEN, team="promptstorm"), log, opener=opener).start()
    assert wait_for(lambda: len(sent) >= 2)
    rep.finish("full_green")
    assert {m["type"] for m in sent} >= {"pipeline", "heartbeat", "done"}
    assert all(m["team"] == "promptstorm" for m in sent)


def test_the_rate_guard_keeps_under_the_server_limit(tmp_path):
    sent = []

    class Response:
        status = 202

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def opener(request, timeout):
        sent.append(json.loads(request.data))
        return Response()

    rep = FloorReporter(FloorConfig("http://x/v1/events", TOKEN), RunLog(tmp_path / "e.jsonl"), opener=opener,
                        clock=lambda: 100.0)
    results = [rep._send({"type": "heartbeat"}) for _ in range(floor.RATE_MAX + 5)]
    assert results.count(True) == floor.RATE_MAX and len(sent) == floor.RATE_MAX
    assert rep._send({"type": "done"}, force=True)  # done always goes


# ---- in a run ----

def test_a_run_reports_to_the_floor_from_dotenv(mini_repo, settings, problem, mock, tmp_path, monkeypatch):
    env = tmp_path / "floor.env"
    env.write_text(f"FACTORY_FLOOR_URL={mock.url}\nFACTORY_FLOOR_TOKEN={TOKEN}\n")
    monkeypatch.setattr(floor, "ENV_FILE", env)
    out = go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [done()]})), n=1)
    assert out.verdict == "full_green"
    types = received_types(mock)
    assert types[0] == "pipeline" and types[-1] == "done"
    tile = mock.floor.snapshot()["teams"][0]
    assert tile["place"] == 1 and tile["progress"] == {"done": 1, "total": 1}
    assert "verdict full_green" in tile["message"]
    assert TOKEN not in out.paths.events.read_text()


def test_a_dead_floor_never_changes_the_verdict(mini_repo, settings, problem, monkeypatch):
    monkeypatch.setenv("FACTORY_FLOOR_URL", closed_port_url())
    monkeypatch.setattr(floor, "DONE_BACKOFF_S", 0)
    out = go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [done()]})), n=1)
    assert out.verdict == "full_green"
    assert any(e.get("ok") is False for e in events_of(out, "floor_push"))


def test_a_decision_on_a_plan_is_a_human_intervention_and_a_timeout_is_not():
    decided = {"ts": 1, "agent": "manager", "kind": "approval_done", "action": "approve", "by": "Asha", "note": ""}
    timed_out = {**decided, "action": "none", "by": ""}
    assert floor.interventions([decided, timed_out]) == 1
    assert floor.intervention_event(decided, 1)["message"] == "a person approved the plan"
    assert floor.intervention_event({**decided, "action": "change"}, 1)["message"] == \
        "a person asked for changes to the plan"
