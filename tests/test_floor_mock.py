"""The local Factory Floor receiver: the reporting guide's answers (202/400/401/429), merged state, finish, stall."""

import json
import threading
import urllib.error
import urllib.request

import pytest

from factory.floor_mock import RATE_LIMIT, STALL_S, FloorState, make_server, parse_tokens, validate

STAGES = ["triage", "spec", "implement", "ship"]


class Clock:
    def __init__(self, t: float = 1000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


def send(state: FloorState, event, token: str = "tok-a") -> tuple[int, dict]:
    raw = event if isinstance(event, bytes) else json.dumps(event).encode()
    return state.receive(f"Bearer {token}" if token else None, raw)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def state(clock):
    return FloorState({"tok-a": "alpha", "tok-b": "beta"}, clock)


# ---- answers ----

def test_a_missing_or_wrong_token_is_401(state):
    assert send(state, {"type": "heartbeat"}, token="")[0] == 401
    assert send(state, {"type": "heartbeat"}, token="nope")[0] == 401
    assert state.teams == {}


def test_the_smallest_message_works(state):
    code, reply = send(state, {"type": "heartbeat"})
    assert code == 202 and reply["ok"] is True


def test_pipeline_then_a_stage_is_accepted_case_ignored(state):
    assert send(state, {"type": "pipeline", "stages": STAGES, "stage": "triage"})[0] == 202
    code, reply = send(state, {"type": "heartbeat", "stage": "IMPLEMENT", "status": "working"})
    assert code == 202 and reply == {"ok": True, "stage": "implement", "status": "working", "stages": STAGES}


@pytest.mark.parametrize("event, problem", [
    ({}, "type is required"),
    ({"type": "party"}, "type must be one of"),
    ({"type": "pipeline", "stages": []}, "1 to 20"),
    ({"type": "pipeline", "stages": [f"s{i}" for i in range(21)]}, "1 to 20"),
    ({"type": "pipeline", "stages": ["x" * 31]}, "at most 30"),
    ({"type": "pipeline", "stages": ["a", "A"]}, "must not repeat"),
    ({"type": "heartbeat", "stage": "deploy"}, "not in your stages"),
    ({"type": "heartbeat", "status": "sleeping"}, "status must be one of"),
    ({"type": "heartbeat", "now": "x" * 201}, "at most 200"),
    ({"type": "heartbeat", "links": {str(i): "https://x" for i in range(6)}}, "at most 5 links"),
    ({"type": "heartbeat", "tests": {"passed": "many"}}, "tests must be"),
])
def test_bad_events_get_400_with_problems(state, event, problem):
    send(state, {"type": "pipeline", "stages": STAGES})
    code, reply = send(state, event)
    assert code == 400 and any(problem in p for p in reply["problems"]), reply


def test_a_stage_before_any_stages_is_a_problem():
    assert any("stages before" in p for p in validate({"type": "heartbeat", "stage": "x"}, []))


def test_bodies_that_are_not_json_or_too_big_are_400(state):
    assert send(state, b"{nope")[1]["problems"] == ["body is not JSON"]
    assert send(state, b" " * (32 * 1024 + 1))[1]["problems"] == ["body is over 32 KB"]


def test_over_30_a_minute_is_429_then_it_recovers(state, clock):
    codes = [send(state, {"type": "heartbeat"})[0] for _ in range(RATE_LIMIT + 1)]
    assert codes[:RATE_LIMIT] == [202] * RATE_LIMIT and codes[-1] == 429
    clock.t += 61
    assert send(state, {"type": "heartbeat"})[0] == 202


def test_a_rejected_event_changes_nothing(state):
    send(state, {"type": "pipeline", "stages": STAGES, "stage": "spec"})
    send(state, {"type": "heartbeat", "stage": "nowhere", "now": "should not land"})
    tile = state.teams["alpha"]
    assert tile["stage"] == "spec" and tile["now"] == ""


# ---- state ----

def test_fields_left_out_keep_their_last_value(state):
    send(state, {"type": "pipeline", "stages": STAGES, "stage": "triage"})
    send(state, {"type": "heartbeat", "stage": "spec", "tests": {"passed": 3, "failed": 1}, "now": "writing"})
    send(state, {"type": "heartbeat", "now": "still writing"})
    tile = state.teams["alpha"]
    assert tile["stage"] == "spec" and tile["tests"] == {"passed": 3, "failed": 1} and tile["now"] == "still writing"


def test_first_done_sets_the_finish_and_places_teams(state, clock):
    send(state, {"type": "done", "message": "shipped"}, token="tok-b")
    clock.t += 5
    send(state, {"type": "done"})
    clock.t += 5
    send(state, {"type": "done"}, token="tok-b")  # a second done keeps the first finish time
    teams = {t["team"]: t for t in state.snapshot()["teams"]}
    assert teams["beta"]["place"] == 1 and teams["alpha"]["place"] == 2
    assert teams["beta"]["finished_at"] == 1000.0 and teams["beta"]["status"] == "done"


def test_working_after_done_clears_the_finish(state):
    send(state, {"type": "done"})
    send(state, {"type": "heartbeat", "status": "working"})
    assert state.snapshot()["teams"][0]["place"] is None


def test_three_minutes_of_silence_is_stalled(state, clock):
    send(state, {"type": "heartbeat"})
    clock.t += STALL_S - 1
    assert state.snapshot()["teams"][0]["stalled"] is False
    clock.t += 2
    assert state.snapshot()["teams"][0]["stalled"] is True


def test_the_log_never_shows_the_token(state):
    send(state, {"type": "heartbeat", "now": "hi"})
    assert "tok-a" not in json.dumps(state.snapshot())


def test_parse_tokens():
    assert parse_tokens(None) == {"dev-token": "promptstorm"}
    assert parse_tokens(["alpha=t1", "t2"]) == {"t1": "alpha", "t2": "promptstorm"}


# ---- over HTTP ----

@pytest.fixture
def server():
    srv = make_server("127.0.0.1", 0, {"tok-a": "alpha"})
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()
    srv.server_close()


def http(url: str, body: dict | None = None, token: str | None = "tok-a") -> tuple[int, bytes]:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
    try:
        with urllib.request.urlopen(request, timeout=5) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def test_over_http_post_then_page_and_state(server):
    code, body = http(server + "/v1/events", {"type": "pipeline", "stages": STAGES, "stage": "triage"})
    assert code == 202 and json.loads(body)["stage"] == "triage"
    assert http(server + "/v1/events", {"type": "heartbeat"}, token="bad")[0] == 401
    code, page = http(server + "/")
    assert code == 200 and b"Factory Floor" in page
    code, raw = http(server + "/api/state")
    snap = json.loads(raw)
    assert snap["teams"][0]["team"] == "alpha" and [m["code"] for m in snap["log"]] == [401, 202]
