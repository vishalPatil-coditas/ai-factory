"""Status POSTed to a central URL: payload mapping, env headers, retries, offline queue, never failing a run."""

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from pydantic import ValidationError

from factory import reporter, runner
from factory.config import Settings
from factory.events import RunLog
from factory.status_push import OUTBOX, build_payload, push_status, resolve_headers
from tests.test_run_problem import (  # noqa: F401  (fixtures)
    ScriptedFeatures, done, events_of, go, make_hooks, problem, settings,
)

STATUS = {"run_id": "r1", "team": "grid", "features_done": 2, "task_total": 5, "task_index": 3,
          "task_title": "cart", "station": "test", "tests_passed": 14, "tests_total": 16, "commits": 23,
          "cost_usd": 0.84, "tokens": 52310, "stuck_on": "nothing", "verdict": None, "delivery_branch": None,
          "delivery": {"pr": {"url": "https://github.com/o/r/pull/7"}}}


class Server:
    """A local HTTP server that records POSTs and answers with the scripted status codes (then 200)."""

    def __init__(self, codes=()):
        self.codes = list(codes)
        self.received: list[tuple[dict, dict]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                outer.received.append((json.loads(body), dict(self.headers)))
                code = outer.codes.pop(0) if outer.codes else 200
                self.send_response(code)
                self.end_headers()

            def log_message(self, *args):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}/status?team=grid"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def server():
    s = Server()
    yield s
    s.close()


def closed_port_url() -> str:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return f"http://127.0.0.1:{port}/status"


def cfg(url, **kw) -> Settings:
    return Settings(status_url=url, status_timeout_s=2, status_retries=kw.pop("retries", 0), **kw)


# ---- payload and headers ----

def test_default_payload_has_tasks_stage_cost_commits_tests():
    p = build_payload(STATUS, {})
    assert (p["tasks_done"], p["tasks_total"], p["stage"], p["commits"]) == (2, 5, "test", 23)
    assert (p["tests_passed"], p["tests_total"], p["cost_usd"], p["team"]) == (14, 16, 0.84, "grid")
    assert p["task"] == "3 of 5 · cart" and p["sent_at"]


def test_field_mapping_paths_templates_literals_and_nesting(tmp_path):
    (tmp_path / "status.md").write_text("# status · team grid\n", encoding="utf-8")
    p = build_payload(STATUS, {"progress.done": "features_done", "progress.tests": "{tests_passed} of {tests_total}",
                               "kind": "=factory-status", "pr": "delivery.pr.url", "text": "status_md",
                               "nothing": "no.such.field"}, tmp_path)
    assert p == {"progress": {"done": 2, "tests": "14 of 16"}, "kind": "factory-status",
                 "pr": "https://github.com/o/r/pull/7", "text": "# status · team grid\n", "nothing": None}


def test_headers_read_secrets_from_the_environment_only():
    headers, missing = resolve_headers({"Authorization": "Bearer ${TOK}", "X-Team": "grid", "X-Key": "${NOPE}"},
                                       {"TOK": "abc"})
    assert headers == {"Authorization": "Bearer abc", "X-Team": "grid"} and missing == ["NOPE"]
    with pytest.raises(ValidationError, match="environment"):
        Settings(status_headers={"Authorization": "Bearer literal-token"})


# ---- sending ----

def test_post_sends_json_with_headers_and_logs_the_host_only(server, tmp_path, monkeypatch):
    monkeypatch.setenv("STATUS_TOKEN", "s3cret-value")
    log = RunLog(tmp_path / "events.jsonl")
    out = push_status(STATUS, tmp_path, cfg(server.url, status_headers={"Authorization": "Bearer ${STATUS_TOKEN}"}),
                      log)
    assert out == {"ok": True, "sent": 1, "queued": 0, "http_status": 200}
    body, headers = server.received[0]
    assert body["tasks_done"] == 2 and headers["Authorization"] == "Bearer s3cret-value"
    assert headers["Content-Type"] == "application/json"
    event = log.read()[-1]
    assert event["kind"] == "status_push" and event["host"] == "127.0.0.1" and event["ok"] is True
    assert "s3cret" not in (tmp_path / "events.jsonl").read_text() and "team=grid" not in str(event)


def test_off_when_no_url(tmp_path):
    assert push_status(STATUS, tmp_path, Settings(), RunLog(tmp_path / "e.jsonl")) is None
    assert not (tmp_path / "e.jsonl").exists()


def test_offline_queues_then_flushes_oldest_first(tmp_path):
    log = RunLog(tmp_path / "events.jsonl")
    down = cfg(closed_port_url(), retries=1)
    sleeps = []
    out = push_status({**STATUS, "commits": 1}, tmp_path, down, log, sleep=sleeps.append)
    assert out["ok"] is False and out["queued"] == 1 and "error" in out and sleeps == [1.0]
    push_status({**STATUS, "commits": 2}, tmp_path, down, log, sleep=sleeps.append)
    assert len((tmp_path / OUTBOX).read_text().splitlines()) == 2

    server = Server()
    try:
        out = push_status({**STATUS, "commits": 3}, tmp_path, cfg(server.url), log)
    finally:
        server.close()
    assert out["sent"] == 3 and out["queued"] == 0 and not (tmp_path / OUTBOX).exists()
    assert [b["commits"] for b, _ in server.received] == [1, 2, 3]


def test_server_error_is_retried_and_a_rejected_payload_is_dropped(tmp_path):
    server = Server(codes=[503, 400])
    try:
        out = push_status(STATUS, tmp_path, cfg(server.url, retries=2), None, sleep=lambda s: None)
    finally:
        server.close()
    # 503 then 400: the 400 is final, so the payload is dropped rather than jamming the queue
    assert out["dropped"] == 1 and out["queued"] == 0 and out["http_status"] == 400 and len(server.received) == 2


def test_queue_is_capped_oldest_dropped(tmp_path):
    down = cfg(closed_port_url(), status_queue_max=2)
    for n in range(4):
        out = push_status({**STATUS, "commits": n}, tmp_path, down, None)
    lines = [json.loads(x) for x in (tmp_path / OUTBOX).read_text().splitlines()]
    assert [p["commits"] for p in lines] == [2, 3] and out["queue_overflow"] == 1


def test_a_broken_opener_never_raises(tmp_path):
    def boom(request, timeout):
        raise RuntimeError("socket on fire")
    out = push_status(STATUS, tmp_path, cfg("http://example.invalid/x"), None, opener=boom)
    assert out["ok"] is False and "socket on fire" in out["error"]


# ---- in a run ----

def test_the_run_sends_its_final_status(mini_repo, settings, problem, server):
    settings.status_url = server.url
    out = go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [done()]})), n=1)
    final, _ = server.received[-1]
    assert final["verdict"] == "full_green" and final["tasks_done"] == 1
    assert events_of(out, "status_push")[-1]["ok"] is True


def test_status_push_events_are_not_progress():
    events = [{"ts": 1, "agent": "planner", "kind": "plan"},
              {"ts": 2, "agent": "reporter", "kind": "status_push", "ok": True}]
    status = reporter.build_status(events, __import__("datetime").datetime.now())
    assert status["station"] == "plan" and status["last_event"]["kind"] == "plan"


def test_a_dead_status_url_never_changes_the_verdict(mini_repo, settings, problem):
    settings.status_url, settings.status_timeout_s, settings.status_retries = closed_port_url(), 1, 0
    out = go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [done()]})), n=1)
    assert out.verdict == "full_green" and (out.paths.run_dir / OUTBOX).exists()
    assert runner.RunOutcome  # the run returned normally


def test_the_reporter_process_pushes_every_interval_until_the_run_ends(tmp_path, server, monkeypatch):
    run_dir = tmp_path / "r1"
    log = RunLog(run_dir / "events.jsonl")
    log.log("orchestrator", "run_start", run_id="r1", team="grid", pristine_sha="")
    monkeypatch.setattr(reporter, "load_settings", lambda path: Settings(status_url=server.url))
    ticks = []

    def sleep(seconds):
        ticks.append(seconds)
        if len(ticks) == 2:
            log.log("orchestrator", "run_end", verdict="full_green", features_done=0, features_total=0)

    monkeypatch.setattr(reporter.time, "sleep", sleep)
    assert reporter.main([str(run_dir), "--interval", "1", "--runs-root", str(tmp_path)]) == 0
    assert len(server.received) == 2  # two intervals; the final status is the run's own to send
    assert [e["kind"] for e in log.read()].count("status_push") == 2
