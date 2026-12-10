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
    assert argv[argv.index("--repo") + 1] == "https://example.com/r.git"
    assert argv[argv.index("--run-id") + 1] == run_id
    assert argv[argv.index("--ref") + 1] == "main"
    assert argv[argv.index("--stack") + 1] == "python-pytest"
    assert argv[argv.index("--test-cmd") + 1] == "pytest -q"
    assert argv[argv.index("--coder") + 1] == "aider"
    assert argv[argv.index("--team") + 1] == "blue"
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


def test_start_omits_optional_flags_by_default(env):
    start(env)
    argv = env.spawn.calls[0][0]
    for flag in ("--ref", "--stack", "--test-cmd", "--coder", "--team", "--push", "--no-questions"):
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
    assert "http://0.0.0.0:4321/" in capsys.readouterr().out
    assert cli.main(["ui"]) == 0
    assert seen["host"] == "127.0.0.1" and seen["port"] == 8765
