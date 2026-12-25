import json
import os
import subprocess
import sys
import threading
import types
import urllib.request
from pathlib import Path
from urllib.error import HTTPError

import pytest

from factory import ui_server
from factory.config import Settings
from factory.ui_server import JobManager, StartRequest, make_server


class FakeProc:
    def __init__(self, pid: int):
        self.pid = pid


class FakeSpawn:
    """Records argv and kwargs; the 'process' is this test process, so it counts as alive."""

    def __init__(self):
        self.calls: list[tuple[list[str], dict]] = []

    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        return FakeProc(os.getpid())


@pytest.fixture
def env(tmp_path):
    settings = Settings(runs_root=tmp_path / "runs")
    settings.runs_root.mkdir()
    spawn = FakeSpawn()
    jobs = JobManager(settings, spawn=spawn, project_root=tmp_path)
    server = make_server(settings, port=0, jobs=jobs)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    yield types.SimpleNamespace(base=base, settings=settings, spawn=spawn, jobs=jobs, root=tmp_path, server=server)
    server.shutdown()
    server.server_close()


def call(base, path, method="GET", body=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(base + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        resp = urllib.request.urlopen(req)
    except HTTPError as exc:
        return exc.code, exc.read()
    return resp.status, resp.read()


def call_json(base, path, method="GET", body=None):
    code, data = call(base, path, method, body)
    return code, json.loads(data)


def make_run(settings, run_id, status=None, events=None):
    d = settings.runs_root / run_id
    d.mkdir(parents=True)
    if status is not None:
        (d / "status.json").write_text(json.dumps(status), encoding="utf-8")
    if events is not None:
        (d / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
    return d


def start(env, **over):
    body = {"problem": "Build a todo app\nwith tags", "repo": "https://example.com/r.git", **over}
    return call_json(env.base, "/api/runs", "POST", body)


def test_start_spawns_cli_with_flags(env):
    code, data = start(env, ref="main", stack="python-pytest", test_cmd="pytest -q", coder="aider", push=True,
                       team="blue", no_questions=True)
    assert code == 201
    run_id = data["run_id"]
    assert run_id.endswith("-build-a-todo-app")
    argv, kwargs = env.spawn.calls[0]
    assert argv[:4] == [sys.executable, "-m", "factory.cli", "run"]
    inbox = env.settings.runs_root / "_inbox" / f"{run_id}.md"
    assert inbox.read_text(encoding="utf-8") == "Build a todo app\nwith tags"
    assert argv[argv.index("--problem") + 1] == str(inbox)
    assert "--repo=https://example.com/r.git" in argv
    assert argv[argv.index("--run-id") + 1] == run_id
    assert "--ref=main" in argv
    assert argv[argv.index("--stack") + 1] == "python-pytest"
    assert "--test-cmd=pytest -q" in argv
    assert "--coder=aider" in argv
    assert "--team=blue" in argv
    assert "--push" in argv and "--no-questions" in argv
    assert kwargs["cwd"] == env.root
    assert kwargs["stdout"].name == str(env.settings.runs_root / f"{run_id}.console.log")
    assert not any(k.endswith("_API_KEY") for k in kwargs["env"])
    if sys.platform == "win32":
        assert kwargs["creationflags"] & subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        assert kwargs["start_new_session"] is True
    active = json.loads((env.settings.runs_root / "active.json").read_text(encoding="utf-8"))
    assert active["run_id"] == run_id and active["pid"] == os.getpid()
    assert call_json(env.base, "/api/active")[1]["run_id"] == run_id


def test_start_merge_and_deploy_become_cli_flags(env):
    code, _ = start(env, push=True, merge=True, deploy=True)
    assert code == 201
    argv = env.spawn.calls[0][0]
    assert "--push" in argv and "--merge" in argv and "--deploy" in argv


def test_start_merge_without_deploy_and_prerequisite_errors_name_the_field(env):
    assert start(env, push=True, merge=True)[0] == 201
    argv = env.spawn.calls[0][0]
    assert "--merge" in argv and "--deploy" not in argv
    code, data = start(env, merge=True)
    assert code == 400 and "merge needs push" in data["error"]
    code, data = start(env, push=True, deploy=True)
    assert code == 400 and "deploy needs merge" in data["error"]
    assert len(env.spawn.calls) == 1


def test_start_passes_dash_leading_free_text_as_one_argv_item(env):
    code, _ = start(env, test_cmd="-x pytest")
    assert code == 201
    argv, _ = env.spawn.calls[0]
    assert "--test-cmd=-x pytest" in argv
    assert "--test-cmd" not in argv


def test_start_omits_optional_flags_by_default(env):
    start(env)
    argv = env.spawn.calls[0][0]
    for flag in ("--ref", "--stack", "--test-cmd", "--coder", "--team", "--push", "--merge", "--deploy",
                 "--no-questions"):
        assert flag not in argv


@pytest.mark.parametrize(
    "over",
    [
        {"problem": ""},
        {"problem": "   \n"},
        {"problem": "x" * 200_001},
        {"repo": "a\nb"},
        {"repo": ""},
        {"repo": "x" * 501},
        {"repo": "--upload-pack=evil"},
        {"stack": "cobol"},
        {"coder": "gpt"},
        {"test_cmd": "pytest 'unclosed"},
        {"push": "yes"},
        {"push": True, "merge": "yes"},
        {"push": True, "merge": True, "deploy": 1},
        {"merge": True},  # merge needs push
        {"push": True, "deploy": True},  # deploy needs merge
        {"deploy": True},
        {"ref": "a\nb"},
    ],
)
def test_start_validates_input(env, over):
    code, data = start(env, **over)
    assert code == 400 and data["error"]
    assert env.spawn.calls == []
    assert not (env.settings.runs_root / "active.json").exists()


def test_start_rejects_non_json_and_non_object(env):
    assert call(env.base, "/api/runs", "POST", raw=b"{nope")[0] == 400
    assert call(env.base, "/api/runs", "POST", body=["x"])[0] == 400


def test_busy_returns_409(env):
    assert start(env)[0] == 201
    code, data = start(env)
    assert code == 409 and "error" in data
    assert len(env.spawn.calls) == 1


def test_dead_pid_is_not_active(env, monkeypatch):
    (env.settings.runs_root / "active.json").write_text(
        json.dumps({"run_id": "old", "pid": 999999, "started_ts": 1.0}), encoding="utf-8")
    monkeypatch.setattr(ui_server, "is_pid_alive", lambda pid: False)
    assert env.jobs.active() is None
    assert call_json(env.base, "/api/active")[1] is None
    assert start(env)[0] == 201


def test_run_end_logged_is_not_active(env):
    make_run(env.settings, "r1", events=[{"ts": 100.0, "agent": "orchestrator", "kind": "run_end"}])
    (env.settings.runs_root / "active.json").write_text(
        json.dumps({"run_id": "r1", "pid": os.getpid(), "started_ts": 50.0}), encoding="utf-8")
    assert env.jobs.active() is None
    assert start(env)[0] == 201


def test_run_end_before_resume_start_is_still_active(env):
    make_run(env.settings, "r1", events=[{"ts": 100.0, "agent": "orchestrator", "kind": "run_end"}])
    (env.settings.runs_root / "active.json").write_text(
        json.dumps({"run_id": "r1", "pid": os.getpid(), "started_ts": 200.0}), encoding="utf-8")
    assert env.jobs.active()["run_id"] == "r1"


def test_corrupt_active_json_is_not_active(env):
    (env.settings.runs_root / "active.json").write_text("{not json", encoding="utf-8")
    assert env.jobs.active() is None


def test_is_pid_alive_real_processes():
    assert ui_server.is_pid_alive(os.getpid())
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    assert not ui_server.is_pid_alive(proc.pid)


def test_list_runs_newest_first(env):
    make_run(env.settings, "20260101-100000-a", {"verdict": "full_green", "features_done": 2, "elapsed_s": 60,
                                                 "features": [{"id": "f1", "title": "a", "status": "done"},
                                                              {"id": "f2", "title": "b", "status": "done"}]},
             events=[{"ts": 1000.0, "agent": "orchestrator", "kind": "run_start"}])
    make_run(env.settings, "20260102-100000-b", {"verdict": None, "elapsed_s": 5,
                                                 "features": [{"id": "f1", "title": "a", "status": "running"}]},
             events=[{"ts": 2000.0, "agent": "orchestrator", "kind": "run_start"}])
    make_run(env.settings, "20260103-100000-c")  # no status yet
    (env.settings.runs_root / "_inbox").mkdir()
    code, runs = call_json(env.base, "/api/runs")
    assert code == 200
    assert [r["run_id"] for r in runs] == ["20260103-100000-c", "20260102-100000-b", "20260101-100000-a"]
    older = runs[2]
    assert older["verdict"] == "full_green" and older["features_done"] == 2 and older["features_total"] == 2
    assert older["elapsed_s"] == 60 and older["started_ts"] == 1000.0
    assert runs[0]["verdict"] is None and runs[0]["features_total"] == 0


def test_get_run_includes_questions_and_answers(env):
    d = make_run(env.settings, "r1", {"run_id": "r1", "verdict": None, "questions": []})
    qs = [{"id": "q1", "question": "Which db?", "default_assumption": "sqlite", "blocking": True, "asked_ts": 1.0}]
    (d / "questions.json").write_text(json.dumps(qs), encoding="utf-8")
    (d / "answers.json").write_text(json.dumps({"q1": "postgres"}), encoding="utf-8")
    code, data = call_json(env.base, "/api/runs/r1")
    assert code == 200
    assert data["run_id"] == "r1" and data["questions"] == qs and data["answers"] == {"q1": "postgres"}


def test_get_run_without_files(env):
    make_run(env.settings, "r1")
    code, data = call_json(env.base, "/api/runs/r1")
    assert code == 200 and data["questions"] == [] and data["answers"] == {}
    assert data["status_ts"] is None


def test_get_run_reports_when_status_was_written(env):
    d = make_run(env.settings, "r1", {"run_id": "r1", "verdict": None, "elapsed_s": 0})
    os.utime(d / "status.json", (1234.5, 1234.5))
    code, data = call_json(env.base, "/api/runs/r1")
    assert code == 200 and data["status_ts"] == 1234.5


def test_post_answers_saved(env, monkeypatch):
    make_run(env.settings, "r1", {})
    saved = []
    fake = types.ModuleType("factory.questions")
    fake.save_answers = lambda run_dir, answers: saved.append((run_dir, answers))
    monkeypatch.setitem(sys.modules, "factory.questions", fake)
    code, data = call_json(env.base, "/api/runs/r1/answers", "POST", {"q1": "postgres"})
    assert code == 200
    assert saved == [(env.settings.runs_root / "r1", {"q1": "postgres"})]
    assert call_json(env.base, "/api/runs/r1/answers", "POST", {"q1": 5})[0] == 400
    assert call_json(env.base, "/api/runs/nope/answers", "POST", {"q1": "x"})[0] == 404


def test_post_change_queues_it_and_the_run_lists_it(env):
    make_run(env.settings, "r1", {})
    code, data = call_json(env.base, "/api/runs/r1/change", "POST", {"text": "Add a discount code.\nDetails."})
    assert code == 201 and data["name"].startswith("cr-") and data["running"] is False
    code, run = call_json(env.base, "/api/runs/r1")
    assert run["changes"] == [{"name": data["name"], "state": "waiting", "first_line": "Add a discount code."}]
    assert call_json(env.base, "/api/runs/r1/change", "POST", {"text": "  "})[0] == 400
    assert call_json(env.base, "/api/runs/r1/change", "POST", {"text": 5})[0] == 400
    assert call_json(env.base, "/api/runs/r1/change", "POST", {"text": "x", "extra": 1})[0] == 400
    assert call_json(env.base, "/api/runs/nope/change", "POST", {"text": "x"})[0] == 404


def test_events_after_paging(env):
    events = [{"ts": float(i), "agent": "a", "kind": f"k{i}"} for i in range(250)]
    make_run(env.settings, "r1", events=events)
    code, first = call_json(env.base, "/api/runs/r1/events")
    assert code == 200 and len(first["events"]) == 200 and first["next"] == 200
    assert first["events"][0]["kind"] == "k0"
    _, second = call_json(env.base, "/api/runs/r1/events?after=200")
    assert [e["kind"] for e in second["events"]] == [f"k{i}" for i in range(200, 250)]
    assert second["next"] == 250
    _, empty = call_json(env.base, "/api/runs/r1/events?after=250")
    assert empty == {"events": [], "next": 250}
    assert call_json(env.base, "/api/runs/r1/events?after=zzz")[0] == 400


def test_events_missing_log_is_empty(env):
    make_run(env.settings, "r1")
    assert call_json(env.base, "/api/runs/r1/events")[1] == {"events": [], "next": 0}


def test_status_md_and_report_404(env):
    d = make_run(env.settings, "r1")
    assert call(env.base, "/api/runs/r1/status.md")[0] == 404
    assert call(env.base, "/api/runs/r1/report.md")[0] == 404
    assert call(env.base, "/status.md")[0] == 404
    (d / "status.md").write_text("status text", encoding="utf-8")
    (d / "report.md").write_text("# report", encoding="utf-8")
    (env.settings.runs_root / "latest-status.md").write_text("latest", encoding="utf-8")
    for path, text in [("/api/runs/r1/status.md", "status text"), ("/api/runs/r1/report.md", "# report"),
                       ("/status.md", "latest")]:
        resp = urllib.request.urlopen(env.base + path)
        assert resp.headers["Content-Type"].startswith("text/plain")
        assert resp.read().decode() == text


@pytest.mark.parametrize("path", ["/api/runs/..%2f..", "/api/runs/..", "/api/runs/%2e%2e/status.md",
                                  "/api/runs/a%2fb", "/api/runs/_inbox", "/api/runs/missing"])
def test_path_traversal_rejected(env, path):
    (env.root / "secret.md").write_text("secret", encoding="utf-8")
    code, body = call(env.base, path)
    assert code in (400, 404) and b"secret" not in body


def test_body_too_large_413(env):
    code, _ = call(env.base, "/api/runs", "POST", raw=b'{"problem": "' + b"x" * (256 * 1024) + b'"}')
    assert code == 413
    assert env.spawn.calls == []


def test_stop_kills_process_tree(env, monkeypatch):
    killed = []
    monkeypatch.setattr(ui_server, "kill_pid_tree", lambda pid: killed.append(pid))
    monkeypatch.setattr(ui_server, "is_pid_alive", lambda pid: not killed)  # dead once it was killed
    run_id = start(env)[1]["run_id"]
    # stop works even before the run has created its folder
    code, data = call_json(env.base, f"/api/runs/{run_id}/stop", "POST")
    assert code == 200 and data == {"stopped": True}
    make_run(env.settings, run_id)
    assert killed == [os.getpid()]
    assert env.jobs.active() is None
    # nothing active any more: a second stop does not kill again
    assert call_json(env.base, f"/api/runs/{run_id}/stop", "POST")[1] == {"stopped": False}
    assert killed == [os.getpid()]


def test_stop_keeps_active_file_while_the_process_is_still_alive(env, monkeypatch):
    killed = []
    monkeypatch.setattr(ui_server, "kill_pid_tree", lambda pid: killed.append(pid))
    monkeypatch.setattr(ui_server, "STOP_WAIT_S", 0.2)
    run_id = start(env)[1]["run_id"]
    make_run(env.settings, run_id)
    # the fake process is this test process: it survives the (stubbed) kill
    assert env.jobs.stop(run_id) is False
    assert killed == [os.getpid()]
    assert env.jobs.active_file.exists() and env.jobs.active()["run_id"] == run_id  # a Resume is still refused
    monkeypatch.setattr(ui_server, "is_pid_alive", lambda pid: False)  # now it is gone
    assert env.jobs.stop(run_id) is False  # nothing active any more
    assert env.jobs.active() is None


class _Posix:
    """Fake POSIX process-group world for kill_pid_tree: signals are recorded, `die_on` makes the process vanish."""

    def __init__(self, monkeypatch, die_on=None, killpg_error=None):
        self.signals, self.alive, self.die_on, self.killpg_error = [], True, die_on, killpg_error
        monkeypatch.setattr(ui_server.sys, "platform", "linux")
        monkeypatch.setattr(ui_server.signal, "SIGKILL", 9, raising=False)
        monkeypatch.setattr(ui_server.os, "killpg", self.killpg, raising=False)
        monkeypatch.setattr(ui_server.os, "kill", self.kill)
        monkeypatch.setattr(ui_server.os, "waitpid", lambda pid, flags: (_ for _ in ()).throw(ChildProcessError()),
                            raising=False)

    def killpg(self, pid, sig):
        if self.killpg_error:
            raise self.killpg_error
        self._signal("pg", pid, sig)

    def kill(self, pid, sig):
        if sig == 0:
            if not self.alive:
                raise ProcessLookupError()
            return
        self._signal("pid", pid, sig)

    def _signal(self, kind, pid, sig):
        self.signals.append((kind, pid, sig))
        if sig == self.die_on:
            self.alive = False


def test_kill_pid_tree_posix_terminates_the_group_gracefully(monkeypatch):
    fake = _Posix(monkeypatch, die_on=ui_server.signal.SIGTERM)
    ui_server.kill_pid_tree(777)
    assert fake.signals == [("pg", 777, ui_server.signal.SIGTERM)]  # no SIGKILL: the group went away on TERM


def test_kill_pid_tree_posix_escalates_to_sigkill(monkeypatch):
    fake = _Posix(monkeypatch, die_on=9)
    ui_server.kill_pid_tree(777, term_wait_s=0.3)
    assert fake.signals == [("pg", 777, ui_server.signal.SIGTERM), ("pg", 777, 9)]


def test_kill_pid_tree_posix_falls_back_to_the_pid_when_there_is_no_group(monkeypatch):
    fake = _Posix(monkeypatch, die_on=ui_server.signal.SIGTERM, killpg_error=ProcessLookupError())
    ui_server.kill_pid_tree(777)
    assert fake.signals == [("pid", 777, ui_server.signal.SIGTERM)]


def test_kill_pid_tree_posix_process_already_gone(monkeypatch):
    fake = _Posix(monkeypatch, killpg_error=ProcessLookupError())
    fake.alive = False
    ui_server.kill_pid_tree(777)  # nothing to kill, nothing raised


def test_kill_pid_tree_windows_still_uses_taskkill(monkeypatch):
    calls = []
    monkeypatch.setattr(ui_server.sys, "platform", "win32")
    monkeypatch.setattr(ui_server.shutil, "which", lambda name: None)
    monkeypatch.setattr(ui_server.subprocess, "run", lambda cmd, **kw: calls.append(cmd))
    monkeypatch.setattr(ui_server.os, "killpg", lambda *a: pytest.fail("no process groups on Windows"), raising=False)
    ui_server.kill_pid_tree(777)
    assert calls == [["taskkill", "/T", "/F", "/PID", "777"]]


def test_stop_other_run_does_nothing(env, monkeypatch):
    killed = []
    monkeypatch.setattr(ui_server, "kill_pid_tree", lambda pid: killed.append(pid))
    start(env)
    make_run(env.settings, "other")
    assert call_json(env.base, "/api/runs/other/stop", "POST")[1] == {"stopped": False}
    assert killed == []


def test_resume_spawns_resume(env):
    make_run(env.settings, "r1", {"verdict": "partial"})
    code, data = call_json(env.base, "/api/runs/r1/resume", "POST")
    assert code == 200 and data == {"run_id": "r1"}
    argv, kwargs = env.spawn.calls[0]
    assert argv == [sys.executable, "-m", "factory.cli", "resume", "r1"]
    assert kwargs["cwd"] == env.root
    assert env.jobs.active()["run_id"] == "r1"
    assert call_json(env.base, "/api/runs/r1/resume", "POST")[0] == 409  # busy now


def test_resume_unknown_run_404(env):
    assert call_json(env.base, "/api/runs/nope/resume", "POST")[0] == 404
    with pytest.raises(KeyError):
        env.jobs.resume("nope")


def test_static_files_served(env):
    for path, ctype in [("/", "text/html"), ("/app.js", "javascript"), ("/app.css", "text/css")]:
        ui_dir = Path(ui_server.ROOT) / "ui"
        name = "index.html" if path == "/" else path[1:]
        if not (ui_dir / name).exists():
            continue  # app.js / app.css arrive with the front-end task
        resp = urllib.request.urlopen(env.base + path)
        assert ctype in resp.headers["Content-Type"]
        assert resp.read() == (ui_dir / name).read_bytes()
    assert call(env.base, "/nope")[0] == 404


def test_static_files_from_ui_dir(env, tmp_path, monkeypatch):
    ui = tmp_path / "uidir"
    ui.mkdir()
    (ui / "index.html").write_text("<h1>hi</h1>", encoding="utf-8")
    (ui / "app.js").write_text("var x=1", encoding="utf-8")
    (ui / "app.css").write_text("a{}", encoding="utf-8")
    monkeypatch.setattr(ui_server, "UI_DIR", ui)
    assert urllib.request.urlopen(env.base + "/").read() == b"<h1>hi</h1>"
    assert "javascript" in urllib.request.urlopen(env.base + "/app.js").headers["Content-Type"]
    assert urllib.request.urlopen(env.base + "/app.css").read() == b"a{}"


def test_status_json_compat(env):
    assert call_json(env.base, "/status.json")[1] == {}
    (env.settings.runs_root / "latest-status.json").write_text('{"run_id": "r1"}', encoding="utf-8")
    assert call_json(env.base, "/status.json")[1] == {"run_id": "r1"}


def test_default_host_is_loopback(env):
    assert env.server.server_address[0] == "127.0.0.1"


def test_start_request_dataclass_defaults():
    req = StartRequest(problem="p", repo="r")
    assert (req.ref, req.stack, req.test_cmd, req.coder, req.push, req.team, req.no_questions) == (
        None, "auto", None, None, False, None, False)
    assert (req.merge, req.deploy) == (False, False)


def test_jobmanager_start_directly_raises(env):
    env.jobs.start(StartRequest(problem="p", repo="r"))
    with pytest.raises(ui_server.Busy):
        env.jobs.start(StartRequest(problem="p", repo="r"))
    with pytest.raises(ValueError):
        JobManager(env.settings, spawn=env.spawn, project_root=env.root).start(StartRequest(problem="", repo="r"))


def test_ui_command_passes_host_and_port(monkeypatch, capsys):
    from factory import cli

    seen = {}

    class FakeServer:
        server_address = ("0.0.0.0", 4321)

        def serve_forever(self):
            raise KeyboardInterrupt

        def server_close(self):
            seen["closed"] = True

    def fake_make_server(settings, host, port):
        seen.update(host=host, port=port)
        return FakeServer()

    monkeypatch.setattr(ui_server, "make_server", fake_make_server)
    assert cli.main(["ui", "--host", "0.0.0.0", "--port", "4321"]) == 0
    assert seen == {"host": "0.0.0.0", "port": 4321, "closed": True}
    out = capsys.readouterr()
    assert "http://0.0.0.0:4321/" in out.out and "no login" in out.err
    assert cli.main(["ui"]) == 0
    assert seen["host"] == "127.0.0.1" and seen["port"] == 8765
    assert "warning" not in capsys.readouterr().err


def raw_request(env, method, path, headers, body=b""):
    import http.client

    conn = http.client.HTTPConnection("127.0.0.1", env.server.server_address[1], timeout=10)
    conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    for k, v in headers.items():
        conn.putheader(k, v)
    conn.endheaders(body)
    resp = conn.getresponse()
    code, data = resp.status, resp.read()
    conn.close()
    return code, data


GOOD = {"Host": "127.0.0.1:8765", "Content-Type": "application/json"}


def test_negative_content_length_rejected(env):
    code, _ = raw_request(env, "POST", "/api/runs", {**GOOD, "Content-Length": "-1"})
    assert code == 400
    assert env.spawn.calls == []


@pytest.mark.parametrize("ctype", ["text/plain", "application/x-www-form-urlencoded", None])
def test_non_json_post_rejected(env, ctype):
    body = json.dumps({"problem": "p", "repo": "r"}).encode()
    headers = {"Host": "127.0.0.1:8765", "Content-Length": str(len(body))}
    if ctype:
        headers["Content-Type"] = ctype
    code, _ = raw_request(env, "POST", "/api/runs", headers, body)
    assert code == 415
    assert env.spawn.calls == []


def test_json_content_type_with_charset_accepted(env):
    body = json.dumps({"problem": "p", "repo": "r"}).encode()
    code, _ = raw_request(env, "POST", "/api/runs", {"Host": "localhost:8765", "Content-Length": str(len(body)),
                                                     "Content-Type": "application/json; charset=utf-8"}, body)
    assert code == 201


@pytest.mark.parametrize("origin", ["http://evil.example", "null", "http://127.0.0.1.evil.example"])
def test_foreign_origin_403(env, origin):
    body = json.dumps({"problem": "p", "repo": "r"}).encode()
    code, _ = raw_request(env, "POST", "/api/runs", {**GOOD, "Origin": origin, "Content-Length": str(len(body))}, body)
    assert code == 403
    assert env.spawn.calls == []


@pytest.mark.parametrize("host", ["evil.example", "evil.example:8765", "192.168.1.5:8765", ""])
def test_foreign_host_403(env, host):
    for method in ("GET", "POST"):
        headers = {"Host": host, "Content-Type": "application/json", "Content-Length": "2"}
        code, _ = raw_request(env, method, "/api/runs", headers, b"{}" if method == "POST" else b"")
        assert code == 403
    assert env.spawn.calls == []


@pytest.mark.parametrize("origin", ["http://127.0.0.1:8765", "http://localhost:8765", "http://[::1]:8765"])
def test_loopback_origin_and_host_accepted(env, origin):
    body = json.dumps({"problem": "p", "repo": "r"}).encode()
    code, _ = raw_request(env, "POST", "/api/runs", {"Host": "localhost:8765", "Origin": origin,
                                                     "Content-Type": "application/json",
                                                     "Content-Length": str(len(body))}, body)
    assert code == 201
    assert raw_request(env, "GET", "/api/runs", {"Host": "[::1]:8765"})[0] == 200


def test_host_allowed_rules():
    assert ui_server._host_allowed("192.168.1.5", "0.0.0.0")  # LAN mode: IP literals are fine
    assert not ui_server._host_allowed("evil.example", "0.0.0.0")  # but names are not (rebinding)
    assert ui_server._host_allowed("laptop.local", "laptop.local")  # the configured name
    assert not ui_server._host_allowed("192.168.1.5", "127.0.0.1")
    assert not ui_server._host_allowed(None, "127.0.0.1")


def test_handler_has_socket_timeout(env):
    assert ui_server.REQUEST_TIMEOUT_S > 0
    assert env.server.RequestHandlerClass.timeout == ui_server.REQUEST_TIMEOUT_S


WF_EVENTS = [
    {"ts": 100.0, "agent": "orchestrator", "kind": "run_start", "run_id": "r1", "problem": "Add tags", "repo_source": "/r"},
    {"ts": 101.0, "agent": "manager", "kind": "manager", "features": [{"id": "F1", "title": "Tags"},
                                                                     {"id": "F2", "title": "Search"}]},
    {"ts": 102.0, "agent": "orchestrator", "kind": "feature_start", "id": "F1", "title": "Tags", "index": 1, "total": 2},
    {"ts": 103.0, "agent": "orchestrator", "kind": "checkpoint", "feature": "F1", "sha": "abc"},
    {"ts": 104.0, "agent": "orchestrator", "kind": "feature_end", "id": "F1", "status": "done"},
    {"ts": 105.0, "agent": "orchestrator", "kind": "feature_start", "id": "F2", "title": "Search", "index": 2, "total": 2},
    {"ts": 106.0, "agent": "test_writer", "kind": "tests_written", "feature": "F2", "files": ["t.py"]},
]


def test_workflow_route_returns_the_graph(env):
    make_run(env.settings, "r1", status={"cost_usd": 0.5}, events=WF_EVENTS)
    code, data = call_json(env.base, "/api/runs/r1/workflow")
    assert code == 200
    assert {"nodes", "edges", "groups", "metrics", "health", "features"} <= set(data)
    nodes = {n["id"]: n for n in data["nodes"]}
    assert data["feature"] == "F2" and nodes["test_writer"]["status"] == "completed"  # the run is not active here
    assert data["health"]["process"] == "stopped"
    assert isinstance(data["health"]["server_uptime_s"], int)
    assert data["metrics"]["cost_usd"] == 0.5


def test_workflow_route_feature_filter_and_validation(env):
    make_run(env.settings, "r1", events=WF_EVENTS)
    code, data = call_json(env.base, "/api/runs/r1/workflow?feature=F1")
    assert code == 200 and data["feature"] == "F1"
    assert {n["id"]: n for n in data["nodes"]}["commit"]["status"] == "completed"
    assert call_json(env.base, "/api/runs/r1/workflow?feature=..%2fx")[0] == 400


def test_workflow_route_without_files_and_unknown_run(env):
    make_run(env.settings, "r1")
    code, data = call_json(env.base, "/api/runs/r1/workflow")
    assert code == 200 and all(n["status"] == "idle" for n in data["nodes"])
    assert call_json(env.base, "/api/runs/missing/workflow")[0] == 404
    assert call(env.base, "/api/runs/..%2f../workflow")[0] in (400, 404)


def test_workflow_static_files_are_served(env):
    for path, ctype in (("/flow.js", "text/javascript"), ("/flow.css", "text/css")):
        resp = urllib.request.urlopen(env.base + path)
        assert resp.headers["Content-Type"].startswith(ctype)


# ---- the approval step ----

def waiting_plan(env, summary="Add a cart"):
    from factory import approval
    from factory.events import RunLog
    from factory.schemas import ManagerPlan
    from factory.spec import render_spec
    d = env.settings.runs_root / "r1"
    if not d.exists():
        make_run(env.settings, "r1", {})
    plan = ManagerPlan.model_validate({"summary": summary, "questions": [], "assumptions": [], "features": [
        {"id": "f1", "title": "Cart", "description": "A cart", "acceptance_criteria": ["items are kept"]}]})
    return d, approval.post_request(d, render_spec("r1", plan, {}, {}, ""), 1, RunLog(d / "events.jsonl"))


def decide(env, **body):
    return call_json(env.base, "/api/runs/r1/approval", "POST", body)


def test_get_run_shows_the_plan_waiting_for_approval(env):
    make_run(env.settings, "r1", {"approval": {"digest": "old"}})
    assert call_json(env.base, "/api/runs/r1")[1]["approval"] is None  # what is on disk wins over an old snapshot
    _, digest = waiting_plan(env)
    shown = call_json(env.base, "/api/runs/r1")[1]["approval"]
    assert shown["digest"] == digest and shown["state"] == "open" and shown["round"] == 1
    assert "### f1: Cart" in shown["spec"] and shown["decision"] is None


def test_post_approval_saves_the_decision(env):
    d, digest = waiting_plan(env)
    assert decide(env, digest=digest, action="approve", by="Asha") == (200, {"running": False})
    saved = json.loads((d / "approval-decision.json").read_text(encoding="utf-8"))
    assert (saved["digest"], saved["action"], saved["by"]) == (digest, "approve", "Asha")
    assert call_json(env.base, "/api/runs/r1")[1]["approval"]["decision"]["action"] == "approve"


def test_stale_approval_is_refused(env):
    from factory import approval
    d, old = waiting_plan(env)
    _, new = waiting_plan(env, "Add a smaller cart")
    code, data = decide(env, digest=old, action="approve")
    assert code == 409 and "changed" in data["error"]
    assert not (d / "approval-decision.json").exists()
    assert decide(env, digest=new, action="approve")[0] == 200
    approval.close_request(d, "approve")
    assert decide(env, digest=new, action="approve")[0] == 409


def test_bad_approval_bodies_are_refused(env):
    _, digest = waiting_plan(env)
    assert decide(env, digest=digest, action="change", note=" ")[0] == 400
    assert decide(env, digest=digest, action="maybe")[0] == 400
    assert decide(env, digest=digest)[0] == 400
    assert decide(env, digest=5, action="approve")[0] == 400
    assert decide(env, digest=digest, action="approve", extra="x")[0] == 400
    assert call_json(env.base, "/api/runs/nope/approval", "POST", {"digest": digest, "action": "approve"})[0] == 404


@pytest.mark.parametrize("value, flag", [(None, None), (True, "required"), (False, "off")])
def test_start_passes_the_approval_choice(env, value, flag):
    assert start(env, **({} if value is None else {"approval": value}))[0] == 201
    argv = env.spawn.calls[0][0]
    assert (argv[argv.index("--approval") + 1] if "--approval" in argv else None) == flag


def test_start_refuses_approval_without_questions(env):
    code, data = start(env, approval=True, no_questions=True)
    assert code == 400 and "approval" in data["error"]
    assert start(env, approval="yes")[0] == 400
    assert start(env, approval=False, no_questions=True)[0] == 201


# ---- the size of a run ----

@pytest.mark.parametrize("size", [None, "fix", "standard", "large"])
def test_start_passes_the_size(env, size):
    assert start(env, **({} if size is None else {"size": size}))[0] == 201
    argv = env.spawn.calls[0][0]
    assert (argv[argv.index("--size") + 1] if "--size" in argv else None) == size


def test_start_refuses_a_bad_size_and_a_large_run_with_nobody_there(env):
    for size in ("huge", "", 3, ["fix"]):
        code, data = start(env, size=size)
        assert code == 400 and "size" in data["error"], size
    code, data = start(env, size="large", no_questions=True)
    assert code == 400 and "approval" in data["error"]
    assert start(env, size="large", no_questions=True, approval=False)[0] == 201  # said on purpose
