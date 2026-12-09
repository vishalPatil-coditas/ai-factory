import os
import subprocess
import sys
import time

import pytest

from factory.coders import get_coder
from factory.coders.aider_coder import AiderCoder
from factory.coders.base import (
    CoderResult,
    ProcessOutcome,
    child_env,
    coder_prompt,
    run_with_timeout,
)
from factory.coders.openhands_coder import OpenHandsCoder
from factory.coders.openhands_worker import system_prompt
from factory.config import Settings
from factory.events import RunLog
from factory.schemas import Plan, Task

TASK = Task(id="t1", description="Add Table.pluck(field)", files=["tinydb/table.py"])
PLAN = Plan(
    summary="Add a pluck helper",
    acceptance_criteria=["pluck('a') returns [1, 2]", "documents without the field are skipped"],
    tasks=[TASK],
    test_plan=["test pluck"],
    assumptions=[],
)


def test_child_env_strips_keys(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_secret")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-other")
    monkeypatch.setenv("PATH_KEEP", "yes")
    env = child_env(Settings(), {"LLM_API_KEY": "sk-factory-local", "LLM_MODEL": "m"})
    assert "GROQ_API_KEY" not in env
    assert "OPENAI_API_KEY" not in env
    assert env["PATH_KEEP"] == "yes"
    assert env["LLM_API_KEY"] == "sk-factory-local"
    assert env["LLM_MODEL"] == "m"


def test_get_coder_selects(tmp_path):
    log = RunLog(tmp_path / "events.jsonl")
    assert isinstance(get_coder(Settings(coder="openhands"), log), OpenHandsCoder)
    aider = get_coder(Settings(coder="aider"), log)
    assert isinstance(aider, AiderCoder)
    with pytest.raises(NotImplementedError):
        aider.run(TASK, PLAN, tmp_path, None)


def test_coder_prompt_has_rules():
    prompt = coder_prompt(TASK, PLAN, "tests still fail on empty table")
    assert TASK.description in prompt
    for criterion in PLAN.acceptance_criteria:
        assert criterion in prompt
    assert "Do not modify test files" in prompt
    assert "tinydb/table.py" in prompt
    assert "tests still fail on empty table" in prompt


def test_coder_prompt_without_feedback():
    assert "Feedback" not in coder_prompt(TASK, PLAN, None)


def _fake_run(captured, outcome):
    def run(cmd, env, timeout, cwd=None):
        captured["cmd"] = cmd
        captured["env"] = env
        captured["timeout"] = timeout
        return outcome

    return run


def test_openhands_coder_invocation(monkeypatch, tmp_path):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_secret")
    captured = {}
    monkeypatch.setattr(
        "factory.coders.openhands_coder.run_with_timeout",
        _fake_run(captured, ProcessOutcome(returncode=0, output="done", timed_out=False)),
    )
    s = Settings(coder_timeout_s=42, proxy_url="http://127.0.0.1:4000")
    log = RunLog(tmp_path / "events.jsonl")
    result = OpenHandsCoder(s, log).run(TASK, PLAN, tmp_path / "my repo", None)
    assert result == CoderResult(ok=True, timed_out=False, log_tail="done")
    cmd = captured["cmd"]
    assert cmd[:3] == [sys.executable, "-m", "factory.coders.openhands_worker"]
    assert cmd[cmd.index("--repo") + 1] == str(tmp_path / "my repo")
    assert captured["timeout"] == 42
    env = captured["env"]
    assert "GROQ_API_KEY" not in env
    assert env["LLM_MODEL"] == "litellm_proxy/coder"
    assert env["LLM_BASE_URL"] == "http://127.0.0.1:4000"
    assert env["LLM_API_KEY"] == "sk-factory-local"
    event = log.read()[-1]
    assert event["kind"] == "coder" and event["agent"] == "coder"


def test_openhands_coder_nonzero_exit(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "factory.coders.openhands_coder.run_with_timeout",
        _fake_run({}, ProcessOutcome(returncode=1, output="Traceback boom", timed_out=False)),
    )
    result = OpenHandsCoder(Settings(), RunLog(tmp_path / "e.jsonl")).run(TASK, PLAN, tmp_path, None)
    assert not result.ok and not result.timed_out
    assert "Traceback boom" in result.log_tail


def test_openhands_coder_timeout(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "factory.coders.openhands_coder.run_with_timeout",
        _fake_run({}, ProcessOutcome(returncode=None, output="partial", timed_out=True)),
    )
    result = OpenHandsCoder(Settings(), RunLog(tmp_path / "e.jsonl")).run(TASK, PLAN, tmp_path, None)
    assert not result.ok and result.timed_out


def _alive(pid: int) -> bool:
    if sys.platform == "win32":
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True
        ).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def test_run_with_timeout_kills_process_tree(tmp_path):
    pidfile = tmp_path / "grandchild.pid"
    script = (
        "import subprocess, sys, time, pathlib\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"pathlib.Path({str(pidfile)!r}).write_text(str(p.pid))\n"
        "print('started', flush=True)\n"
        "time.sleep(60)\n"
    )
    start = time.monotonic()
    outcome = run_with_timeout([sys.executable, "-c", script], env=dict(os.environ), timeout=5)
    assert time.monotonic() - start < 30
    assert outcome.timed_out and outcome.returncode is None
    assert "started" in outcome.output
    grandchild = int(pidfile.read_text())
    deadline = time.monotonic() + 10
    while _alive(grandchild) and time.monotonic() < deadline:
        time.sleep(0.2)
    assert not _alive(grandchild)


def test_run_with_timeout_returns_output_and_code():
    outcome = run_with_timeout(
        [sys.executable, "-c", "import sys; print('out'); print('err', file=sys.stderr); sys.exit(3)"],
        env=dict(os.environ),
        timeout=30,
    )
    assert outcome.returncode == 3 and not outcome.timed_out
    assert "out" in outcome.output and "err" in outcome.output


def test_system_prompt_shell_hint_by_platform():
    win = system_prompt("win32")
    assert "PowerShell" in win and "Select-String" in win
    for platform in ("darwin", "linux"):
        unix = system_prompt(platform)
        assert "bash" in unix and "grep" in unix
        assert "PowerShell" not in unix and "Select-String" not in unix
