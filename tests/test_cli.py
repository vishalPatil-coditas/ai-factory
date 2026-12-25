import signal
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from factory import cli
from factory.config import Settings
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
    captured = _proxy_setup(monkeypatch, tmp_path, "AIFWD_API_BASE=https://models.example/v1\nAIFWD_API_KEY=tok_one\nOPENROUTER_API_KEY=sk-or-two\n")
    assert cli.main(["proxy"]) == 0
    assert captured["env"]["AIFWD_API_KEY"] == "tok_one"
    assert captured["env"]["AIFWD_API_BASE"] == "https://models.example/v1"
    assert captured["env"]["OPENROUTER_API_KEY"] == "sk-or-two"
    assert captured["cmd"][0] == "litellm"


def test_cmd_proxy_binds_loopback_on_configured_port(monkeypatch, tmp_path):
    captured = _proxy_setup(monkeypatch, tmp_path, "OPENROUTER_API_KEY=sk-or-two\n")
    assert cli.main(["proxy"]) == 0
    cmd = captured["cmd"]
    assert cmd[cmd.index("--host") + 1] == "127.0.0.1"
    assert cmd[cmd.index("--port") + 1] == "4555"


def test_cmd_proxy_refuses_without_the_key_every_main_model_needs(monkeypatch, tmp_path, capsys):
    captured = _proxy_setup(monkeypatch, tmp_path, "AIFWD_API_BASE=https://models.example/v1\nAIFWD_API_KEY=tok_one\n")
    assert cli.main(["proxy"]) == 1
    err = capsys.readouterr().err
    assert "OPENROUTER_API_KEY" in err and "tok_one" not in err
    assert "cmd" not in captured


@pytest.mark.parametrize("extra", ["", "AIFWD_API_KEY=tok_one\n", "AIFWD_API_BASE=https://models.example/v1\n"])
def test_cmd_proxy_warns_without_the_last_fallback_and_sends_it_nowhere(monkeypatch, tmp_path, capsys, extra):
    monkeypatch.setenv("AIFWD_API_KEY", "from-shell")
    captured = _proxy_setup(monkeypatch, tmp_path, "OPENROUTER_API_KEY=sk-or-two\n" + extra)
    assert cli.main(["proxy"]) == 0
    err = capsys.readouterr().err
    assert "warning" in err and "AIFWD_API" in err and "tok_one" not in err and "sk-or-two" not in err
    # without a base URL LiteLLM would send an openai/ model to OpenAI: a closed local port fails at once instead
    assert captured["env"]["AIFWD_API_BASE"] == "http://127.0.0.1:9/v1"
    assert captured["env"]["AIFWD_API_KEY"] == "not-set"


def test_the_example_env_sends_no_run_data_to_the_event_screen():
    from factory.cli import ROOT, parse_env_file

    assert parse_env_file(ROOT / ".env.example").get("FACTORY_FLOOR_URL", "") == ""


def test_the_docs_name_the_port_the_proxy_uses():
    from urllib.parse import urlparse

    from factory.cli import ROOT
    from factory.config import load_settings

    port = urlparse(load_settings(ROOT / "factory.toml").proxy_url).port
    for name in ("README.md", "INSTRUCTION.md"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert f"127.0.0.1:{port}" in text and "127.0.0.1:4000" not in text and "--port 4000" not in text, name


def _outcome(tmp_path, verdict, branch="factory/r1"):
    from types import SimpleNamespace

    paths = SimpleNamespace(run_dir=tmp_path / "run", report=tmp_path / "run" / "report.md", repo=tmp_path / "run" / "repo")
    return SimpleNamespace(verdict=verdict, paths=paths, delivery_branch=branch)


def test_run_command_prints_verdict_and_exit_codes(monkeypatch, tmp_path, capsys):
    from pathlib import Path

    seen = {}

    def fake_run_problem(problem, repo, settings, **kw):
        seen.update(problem=problem, repo=repo, coder=settings.coder, kw=kw)
        return _outcome(tmp_path, seen["verdict"])

    monkeypatch.setattr(cli, "run_problem", fake_run_problem)
    for verdict, code in [("full_green", 0), ("partial", 0), ("no_progress", 2), ("error", 1), ("stack_unknown", 1),
                          ("already_satisfied", 0), ("needs_input", 1)]:
        seen["verdict"] = verdict
        assert cli.main(["run", "--problem", "req.md", "--coder", "aider"]) == code
        out = capsys.readouterr().out
        assert f"verdict: {verdict}" in out and "report.md" in out and "delivery branch: factory/r1" in out
    assert seen["problem"] == Path("req.md") and seen["coder"] == "aider"


def test_run_flags_reach_run_problem(monkeypatch, tmp_path):
    from pathlib import Path

    seen = {}

    def fake_run_problem(problem, repo, settings, **kw):
        seen.update(problem=problem, repo=repo, settings=settings, kw=kw)
        return _outcome(tmp_path, "full_green")

    monkeypatch.setattr(cli, "run_problem", fake_run_problem)
    url = "https://github.com/acme/shop.git"
    assert cli.main([
        "run", "--problem", "p.md", "--repo", url, "--ref", "v2", "--stack", "node-jest", "--test-cmd",
        'npm test -- --reporters "jest-junit"', "--coder", "aider", "--push", "--merge", "--deploy", "--no-questions",
        "--run-id", "mine", "--team", "team-z",
    ]) == 0
    s = seen["settings"]
    assert seen["problem"] == Path("p.md") and seen["repo"] == url  # a URL is passed through untouched
    assert seen["kw"] == {"ref": "v2", "run_id": "mine", "overrides": {
        "coder": "aider", "stack": "node-jest", "test_cmd": ["npm", "test", "--", "--reporters", "jest-junit"],
        "push": True, "merge": True, "deploy": True, "ask_questions": False,
        "team_name": "team-z"}}  # saved so `factory resume` re-applies them
    assert s.stack == "node-jest" and s.test_cmd == ["npm", "test", "--", "--reporters", "jest-junit"]
    assert s.coder == "aider" and s.push is True and s.ask_questions is False and s.team_name == "team-z"
    assert s.merge is True and s.deploy is True


def test_run_defaults_leave_settings_alone(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(cli, "run_problem", lambda problem, repo, settings, **kw: (
        seen.update(repo=repo, settings=settings, kw=kw), _outcome(tmp_path, "full_green"))[1])
    assert cli.main(["run", "--request", "req.md"]) == 0  # --request is an alias of --problem
    s = seen["settings"]
    assert s.push is False and s.ask_questions is True and s.stack == "auto" and s.test_cmd == []
    assert s.merge is False and s.deploy is False
    assert seen["kw"] == {"ref": None, "run_id": None, "overrides": {}}


def test_resume_command(monkeypatch, tmp_path, capsys):
    seen = {}

    def fake_resume(run_id, settings, **kw):
        seen["run_id"] = run_id
        return _outcome(tmp_path, seen["verdict"], branch="")

    monkeypatch.setattr(cli, "resume_run", fake_resume)
    for verdict, code in [("full_green", 0), ("partial", 0), ("no_progress", 2), ("error", 1)]:
        seen["verdict"] = verdict
        assert cli.main(["resume", "20261210-120000-shop"]) == code
        out = capsys.readouterr().out
        assert f"verdict: {verdict}" in out and "delivery branch" not in out
    assert seen["run_id"] == "20261210-120000-shop"


def test_run_and_resume_report_factory_error(monkeypatch, capsys):
    from factory.errors import FactoryError

    def boom(*a, **kw):
        raise FactoryError("LiteLLM proxy not reachable")

    monkeypatch.setattr(cli, "run_problem", boom)
    monkeypatch.setattr(cli, "resume_run", boom)
    assert cli.main(["run", "--problem", "req.md"]) == 1
    assert "LiteLLM proxy not reachable" in capsys.readouterr().err
    assert cli.main(["resume", "r1"]) == 1
    assert "LiteLLM proxy not reachable" in capsys.readouterr().err


def test_run_interrupt_exits_130_and_names_resume(monkeypatch, capsys):
    def interrupted(*a, **kw):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "run_problem", interrupted)
    assert cli.main(["run", "--problem", "req.md"]) == 130
    assert "factory resume" in capsys.readouterr().err


def test_no_progress_exit_code_2(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli, "run_problem", lambda *a, **kw: _outcome(tmp_path, "no_progress", branch=""))
    assert cli.main(["run", "--problem", "req.md"]) == 2
    assert "no_progress" in capsys.readouterr().err
    monkeypatch.setattr(cli, "run_problem", lambda *a, **kw: _outcome(tmp_path, "partial"))
    assert cli.main(["run", "--problem", "req.md"]) == 0
    assert capsys.readouterr().err == ""


def test_run_repo_path_is_resolved_and_defaults_to_target_repo(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(cli, "run_problem", lambda problem, repo, settings, **kw: (
        seen.append(repo), _outcome(tmp_path, "full_green"))[1])
    other = tmp_path / "other repo"
    assert cli.main(["run", "--problem", "req.md", "--repo", str(other)]) == 0
    assert cli.main(["run", "--problem", "req.md"]) == 0
    assert seen[0] == str(other.resolve())
    assert Path(seen[1]) == (cli.ROOT / "workspace" / "tinydb")  # default from factory.toml, untouched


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


def test_failed_branch_delivery_names_the_run_copy(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli, "run_problem", lambda *a, **kw: _outcome(tmp_path, "full_green", branch=""))
    assert cli.main(["run", "--problem", "req.md"]) == 0
    captured = capsys.readouterr()
    assert "delivery branch" not in captured.out
    assert "branch delivery failed" in captured.err and str(tmp_path / "run" / "repo") in captured.err
    assert "nothing was delivered" not in captured.err


@pytest.mark.parametrize("windows, text, expected", [
    (False, 'npm test -- --reporters "jest-junit"', ["npm", "test", "--", "--reporters", "jest-junit"]),
    (False, "py -m pytest 'a b'", ["py", "-m", "pytest", "a b"]),
    (False, r"C:\py\python.exe -m pytest", ["C:pypython.exe", "-m", "pytest"]),  # what POSIX splitting does to it
    (True, r"C:\py\python.exe -m pytest", ["C:\\py\\python.exe", "-m", "pytest"]),
    (True, r'"C:\Program Files\py\python.exe" -m pytest --junitxml={junit}',
     ["C:\\Program Files\\py\\python.exe", "-m", "pytest", "--junitxml={junit}"]),
    (True, 'npm test -- --reporters "jest-junit"', ["npm", "test", "--", "--reporters", "jest-junit"]),
])
def test_split_command_both_platforms(windows, text, expected):
    assert cli.split_command(text, windows=windows) == expected


def test_split_command_defaults_to_the_host_os(monkeypatch):
    monkeypatch.setattr(cli, "os", SimpleNamespace(name="nt"))  # not os.name itself: pathlib reads it
    assert cli.split_command(r"C:\a\b.exe x") == ["C:\\a\\b.exe", "x"]
    monkeypatch.setattr(cli, "os", SimpleNamespace(name="posix"))
    assert cli.split_command("a 'b c'") == ["a", "b c"]


# ---- TypeScript practice repo in `factory setup` ----

def _setup_root(tmp_path, with_ts_source=True):
    (tmp_path / "factory.toml").write_text('target_repo = "repo"\nworkspace_root = "ws"\n', encoding="utf-8")
    (tmp_path / "repo").mkdir()
    if with_ts_source:
        src = tmp_path / "evals" / "repos" / "ts-shop"
        (src / "src").mkdir(parents=True)
        (src / "package.json").write_text('{"devDependencies": {"jest": "1"}}', encoding="utf-8")
        (src / "src" / "index.ts").write_text("export const a = 1;\n", encoding="utf-8")
        (src / "node_modules").mkdir()
        (src / "node_modules" / "junk.js").write_text("x", encoding="utf-8")


def _tinydb_ok(monkeypatch):
    real_run = subprocess.run
    monkeypatch.setattr(cli.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(
        cmd, 0, stdout="4 passed in 0.1s\n", stderr="") if kw.get("capture_output") and cmd[0] != "git" else real_run(cmd, **kw))


def test_setup_skips_the_ts_repo_without_npm(monkeypatch, tmp_path, capsys):
    _setup_root(tmp_path)
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    _tinydb_ok(monkeypatch)
    monkeypatch.setattr(cli.shutil, "which", lambda name, **kw: None)
    assert cli.main(["setup"]) == 0
    out = capsys.readouterr().out
    assert "TinyDB tests" in out and "skipped" in out and "npm" in out
    assert not (tmp_path / "ws" / "ts-shop").exists()


def test_setup_prepares_ts_shop_and_prints_the_baseline(monkeypatch, tmp_path, capsys):
    from factory.verifier import TestResult
    _setup_root(tmp_path)
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    _tinydb_ok(monkeypatch)
    monkeypatch.setattr(cli.shutil, "which", lambda name, **kw: "/usr/bin/npm" if name == "npm" else None)
    installs = []

    def fake_install(repo, profile, timeout):
        installs.append((profile.name, profile.install_cmds[0]))
        return (len(installs) > 1), "npm ci failed" if len(installs) == 1 else "ok"  # npm ci fails, npm install works

    monkeypatch.setattr(cli, "install", fake_install)
    monkeypatch.setattr(cli, "run_tests", lambda repo, profile, junit, timeout: TestResult(
        {f"t{i}" for i in range(10)}, set(), False, ""))
    assert cli.main(["setup"]) == 0
    out = capsys.readouterr().out
    dest = tmp_path / "ws" / "ts-shop"
    assert (dest / ".git").exists() and (dest / "src" / "index.ts").exists()
    assert not (dest / "node_modules").exists()  # dependencies are installed, never copied
    assert [c for _, c in installs] == [["npm", "ci"], ["npm", "install"]]  # the fallback
    assert "ts-shop tests: passed=10 failed=0" in out
    log = subprocess.run(["git", "-C", str(dest), "log", "--oneline"], capture_output=True, text=True).stdout
    assert len(log.strip().splitlines()) == 1


def test_setup_fails_when_the_ts_baseline_is_red(monkeypatch, tmp_path, capsys):
    from factory.verifier import TestResult
    _setup_root(tmp_path)
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    _tinydb_ok(monkeypatch)
    monkeypatch.setattr(cli.shutil, "which", lambda name, **kw: "/usr/bin/npm" if name == "npm" else None)
    monkeypatch.setattr(cli, "install", lambda *a: (True, "ok"))
    monkeypatch.setattr(cli, "run_tests", lambda *a: TestResult({"a"}, {"b"}, False, ""))
    assert cli.main(["setup"]) == 1
    assert "ts-shop tests: passed=1 failed=1" in capsys.readouterr().out


def test_main_turns_sigterm_into_keyboard_interrupt_and_restores_the_old_handler(monkeypatch):
    calls = []
    monkeypatch.setattr(cli.signal, "signal", lambda sig, handler: calls.append((sig, handler)) or "previous")
    seen = {}

    def fake_setup(args):
        seen["calls_during"] = list(calls)
        return 0

    monkeypatch.setattr(cli, "cmd_setup", fake_setup)
    assert cli.main(["setup"]) == 0
    (sig, handler), = seen["calls_during"]
    assert sig == signal.SIGTERM
    with pytest.raises(KeyboardInterrupt):  # what `kill <pid>` / Stop now does to the CLI
        handler(signal.SIGTERM, None)
    assert calls[-1] == (signal.SIGTERM, "previous")


def test_main_runs_when_a_sigterm_handler_cannot_be_installed(monkeypatch):
    def refuse(sig, handler):
        raise ValueError("signal only works in main thread of the main interpreter")

    monkeypatch.setattr(cli.signal, "signal", refuse)
    monkeypatch.setattr(cli, "cmd_setup", lambda args: 0)
    assert cli.main(["setup"]) == 0


def test_guarded_error_text_hides_repo_credentials(capsys):
    def boom():
        raise cli.FactoryError("git command failed: git clone https://bob:s3cret@example.com/a/b.git /ws (cwd=/): nope")

    assert cli._guarded(boom) == 1
    err = capsys.readouterr().err
    assert "s3cret" not in err and "bob" not in err and "https://example.com/a/b.git" in err


def test_merge_and_deploy_need_their_prerequisites(monkeypatch, tmp_path, capsys):
    ran = []
    monkeypatch.setattr(cli, "run_problem", lambda *a, **kw: ran.append(1) or _outcome(tmp_path, "full_green"))
    assert cli.main(["run", "--problem", "p.md", "--merge"]) == 2
    assert "--merge needs --push" in capsys.readouterr().err
    assert cli.main(["run", "--problem", "p.md", "--push", "--deploy"]) == 2
    assert "--deploy needs --merge" in capsys.readouterr().err
    assert cli.main(["run", "--problem", "p.md", "--deploy"]) == 2
    assert ran == []
    assert cli.main(["run", "--problem", "p.md", "--push", "--merge"]) == 0 and len(ran) == 1


def test_merge_is_allowed_when_push_is_already_on_in_factory_toml(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(cli, "load_settings", lambda path: Settings(push=True))
    monkeypatch.setattr(cli, "run_problem", lambda problem, repo, settings, **kw: (
        seen.update(settings=settings, kw=kw), _outcome(tmp_path, "full_green"))[1])
    assert cli.main(["run", "--problem", "p.md", "--merge"]) == 0
    assert seen["settings"].merge is True and seen["kw"]["overrides"] == {"merge": True}
