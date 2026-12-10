import subprocess

from factory import cli
from factory.cli import parse_env_file


def test_parse_env_file(tmp_path):
    f = tmp_path / ".env"
    f.write_text(
        "# comment\n\nGROQ_API_KEY=gsk_one\n  OPENROUTER_API_KEY = 'sk-or-two' \n"
        'QUOTED="three"\nEMPTY=\nNO_EQUALS_LINE\nEQ=a=b\n',
        encoding="utf-8",
    )
    assert parse_env_file(f) == {
        "GROQ_API_KEY": "gsk_one",
        "OPENROUTER_API_KEY": "sk-or-two",
        "QUOTED": "three",
        "EMPTY": "",
        "EQ": "a=b",
    }


def test_parse_env_file_tolerates_bom(tmp_path):
    f = tmp_path / ".env"
    f.write_bytes(b"\xef\xbb\xbfGROQ_API_KEY=gsk_one\r\nOTHER=x\r\n")
    assert parse_env_file(f) == {"GROQ_API_KEY": "gsk_one", "OTHER": "x"}


def _proxy_setup(monkeypatch, tmp_path, env_text):
    (tmp_path / ".env").write_text(env_text, encoding="utf-8")
    (tmp_path / "factory.toml").write_text('proxy_url = "http://127.0.0.1:4555"\n', encoding="utf-8")
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(cli, "find_litellm", lambda: "litellm")
    captured = {}

    def fake_run(cmd, check, env):
        captured["cmd"] = cmd
        captured["env"] = env
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    return captured


def test_cmd_proxy_passes_both_keys(monkeypatch, tmp_path):
    captured = _proxy_setup(monkeypatch, tmp_path, "GROQ_API_KEY=gsk_one\nOPENROUTER_API_KEY=sk-or-two\n")
    assert cli.main(["proxy"]) == 0
    assert captured["env"]["GROQ_API_KEY"] == "gsk_one"
    assert captured["env"]["OPENROUTER_API_KEY"] == "sk-or-two"
    assert captured["cmd"][0] == "litellm"


def test_cmd_proxy_binds_loopback_on_configured_port(monkeypatch, tmp_path):
    captured = _proxy_setup(monkeypatch, tmp_path, "GROQ_API_KEY=gsk_one\n")
    assert cli.main(["proxy"]) == 0
    cmd = captured["cmd"]
    assert cmd[cmd.index("--host") + 1] == "127.0.0.1"
    assert cmd[cmd.index("--port") + 1] == "4555"


def test_cmd_proxy_missing_groq_key(monkeypatch, tmp_path, capsys):
    captured = _proxy_setup(monkeypatch, tmp_path, "OPENROUTER_API_KEY=sk-or-two\n")
    assert cli.main(["proxy"]) == 1
    err = capsys.readouterr().err
    assert "GROQ_API_KEY" in err and "sk-or-two" not in err
    assert "cmd" not in captured


def test_cmd_proxy_missing_openrouter_key_warns(monkeypatch, tmp_path, capsys):
    captured = _proxy_setup(monkeypatch, tmp_path, "GROQ_API_KEY=gsk_one\n")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    assert cli.main(["proxy"]) == 0
    err = capsys.readouterr().err
    assert "OPENROUTER_API_KEY" in err and "gsk_one" not in err
    assert "OPENROUTER_API_KEY" not in captured["env"]


def test_run_command_prints_verdict_and_exit_codes(monkeypatch, tmp_path, capsys):
    from pathlib import Path
    from types import SimpleNamespace

    seen = {}

    def fake_pipeline(request, settings, **kw):
        seen["request"], seen["coder"] = request, settings.coder
        paths = SimpleNamespace(run_dir=tmp_path / "run", report=tmp_path / "run" / "report.md")
        return SimpleNamespace(verdict=seen["verdict"], paths=paths)

    monkeypatch.setattr(cli, "run_pipeline", fake_pipeline)
    for verdict, code in [("full_green", 0), ("partial", 0), ("no_progress", 2), ("error", 1), ("baseline_red", 1)]:
        seen["verdict"] = verdict
        assert cli.main(["run", "--request", "req.md", "--coder", "aider"]) == code
        out = capsys.readouterr().out
        assert f"verdict: {verdict}" in out and "report.md" in out
    assert seen["request"] == Path("req.md") and seen["coder"] == "aider"


def test_run_command_reports_factory_error(monkeypatch, capsys):
    from factory.errors import FactoryError

    def boom(*a, **kw):
        raise FactoryError("LiteLLM proxy not reachable")

    monkeypatch.setattr(cli, "run_pipeline", boom)
    assert cli.main(["run", "--request", "req.md"]) == 1
    assert "LiteLLM proxy not reachable" in capsys.readouterr().err


def test_ui_server_serves_index_and_status(tmp_path, monkeypatch):
    import json
    import threading
    import urllib.request
    from urllib.error import HTTPError

    from factory.config import Settings

    server = cli.make_ui_server(Settings(runs_root=tmp_path), 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        assert server.server_address[0] == "127.0.0.1"
        assert b"/status.json" in urllib.request.urlopen(base + "/").read()
        assert json.loads(urllib.request.urlopen(base + "/status.json").read()) == {}  # no run yet
        (tmp_path / "latest-status.json").write_text('{"run_id": "r1"}', encoding="utf-8")
        assert json.loads(urllib.request.urlopen(base + "/status.json").read()) == {"run_id": "r1"}
        try:
            urllib.request.urlopen(base + "/nope")
        except HTTPError as exc:
            assert exc.code == 404
        else:
            raise AssertionError("expected 404")
    finally:
        server.shutdown()
        server.server_close()


def test_setup_runs_tests_with_test_timeout(monkeypatch, tmp_path):
    (tmp_path / "factory.toml").write_text(
        'target_repo = "repo"\ntest_timeout_s = 77\ncoder_timeout_s = 5\n', encoding="utf-8"
    )
    (tmp_path / "repo").mkdir()
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    seen = {}

    def fake_run(cmd, **kw):
        seen.update(kw)
        return subprocess.CompletedProcess(cmd, 0, stdout="4 passed in 0.1s\n", stderr="")

    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    assert cli.main(["setup"]) == 0
    assert seen["timeout"] == 77


def test_run_no_progress_prints_distinct_warning(monkeypatch, tmp_path, capsys):
    from types import SimpleNamespace

    paths = SimpleNamespace(run_dir=tmp_path / "run", report=tmp_path / "run" / "report.md")
    monkeypatch.setattr(cli, "run_pipeline", lambda *a, **kw: SimpleNamespace(verdict="no_progress", paths=paths))
    assert cli.main(["run", "--request", "req.md"]) == 2
    assert "no_progress" in capsys.readouterr().err
    monkeypatch.setattr(cli, "run_pipeline", lambda *a, **kw: SimpleNamespace(verdict="partial", paths=paths))
    assert cli.main(["run", "--request", "req.md"]) == 0
    assert capsys.readouterr().err == ""


def test_run_repo_overrides_target_repo_for_this_run(monkeypatch, tmp_path):
    from types import SimpleNamespace

    seen = []
    paths = SimpleNamespace(run_dir=tmp_path / "run", report=tmp_path / "run" / "report.md")

    def fake_pipeline(request, settings, **kw):
        seen.append(settings.target_repo)
        return SimpleNamespace(verdict="full_green", paths=paths)

    monkeypatch.setattr(cli, "run_pipeline", fake_pipeline)
    other = tmp_path / "other repo"
    assert cli.main(["run", "--request", "req.md", "--repo", str(other)]) == 0
    assert cli.main(["run", "--request", "req.md"]) == 0
    assert seen[0] == other.resolve()
    assert seen[1] == (cli.ROOT / "workspace" / "tinydb")  # default from factory.toml, untouched
