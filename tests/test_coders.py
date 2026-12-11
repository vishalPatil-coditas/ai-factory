import os
import subprocess
import sys
import time
from pathlib import Path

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
from factory.coders.openhands_worker import WorkerLimits, system_prompt, worker_limits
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


def test_child_env_scrubs_token_and_secret_names(monkeypatch):
    from factory.verifier import _child_env

    for name in ("GH_TOKEN", "AWS_SECRET_ACCESS_KEY", "db_password", "my_secret_value"):
        monkeypatch.setenv(name, "leak")
    monkeypatch.setenv("PATH_KEEP", "yes")
    for env in (child_env(Settings(), {"LLM_API_KEY": "sk-factory-local"}), _child_env()):
        assert not {"GH_TOKEN", "AWS_SECRET_ACCESS_KEY", "db_password", "my_secret_value"} & set(env)
        assert env["PATH_KEEP"] == "yes"


def test_get_coder_selects(tmp_path):
    log = RunLog(tmp_path / "events.jsonl")
    assert isinstance(get_coder(Settings(coder="openhands"), log), OpenHandsCoder)
    assert isinstance(get_coder(Settings(coder="aider"), log), AiderCoder)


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


def test_coder_prompt_is_language_neutral():
    prompt = coder_prompt(TASK, PLAN, None)
    assert "Do not modify test files or test configuration" in prompt
    assert "pytest" not in prompt.lower() and "conftest" not in prompt


def test_coder_prompt_names_read_only_rules_files(tmp_path):
    rules = tmp_path / "RULES.md"
    assert "RULES.md" not in coder_prompt(TASK, PLAN, None)
    assert str(rules) in coder_prompt(TASK, PLAN, None, [rules])


def test_coder_read_files_default_empty():
    assert AiderCoder(Settings(), RunLog(Path("unused.jsonl"))).read_files == []


def test_aider_passes_read_files(monkeypatch, tmp_path):
    captured = {}
    monkeypatch.setattr("factory.coders.aider_coder.run_with_timeout",
                        _fake_run(captured, ProcessOutcome(returncode=0, output="", timed_out=False)))
    coder = AiderCoder(Settings(), RunLog(tmp_path / "e.jsonl"))
    rules = tmp_path / "run dir" / "RULES.md"
    coder.read_files = [rules]
    coder.run(TASK, PLAN, tmp_path, None)
    cmd = captured["cmd"]
    assert cmd[cmd.index("--read") + 1] == str(rules)
    assert cmd[-1:] == TASK.files  # task files still come last


def test_openhands_prompt_names_read_files(monkeypatch, tmp_path):
    captured = {}

    def run(cmd, env, timeout, cwd=None, **kw):
        captured["prompt"] = Path(cmd[cmd.index("--prompt-file") + 1]).read_text(encoding="utf-8")
        return ProcessOutcome(returncode=0, output="", timed_out=False)

    monkeypatch.setattr("factory.coders.openhands_coder.run_with_timeout", run)
    coder = OpenHandsCoder(Settings(), RunLog(tmp_path / "e.jsonl"))
    rules = tmp_path / "RULES.md"
    coder.read_files = [rules]
    coder.run(TASK, PLAN, tmp_path, None)
    assert str(rules) in captured["prompt"]


def _fake_run(captured, outcome):
    def run(cmd, env, timeout, cwd=None, **kw):
        captured["cmd"] = cmd
        captured["env"] = env
        captured["timeout"] = timeout
        captured["cwd"] = cwd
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
    assert captured["cwd"] == Path(__file__).resolve().parent.parent  # the project root, so `-m factory...` resolves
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


def test_aider_command(monkeypatch, tmp_path):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_secret")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-secret")
    captured = {}

    def run(cmd, env, timeout, cwd=None, **kw):
        captured.update(cmd=cmd, env=env, timeout=timeout, cwd=cwd)
        message_file = Path(cmd[cmd.index("--message-file") + 1])
        captured["message"] = message_file.read_text(encoding="utf-8")
        return ProcessOutcome(returncode=0, output="Applied edit", timed_out=False)

    monkeypatch.setattr("factory.coders.aider_coder.run_with_timeout", run)
    s = Settings(coder_timeout_s=42, proxy_url="http://127.0.0.1:4000")
    log = RunLog(tmp_path / "events.jsonl")
    repo = tmp_path / "my repo"
    result = AiderCoder(s, log).run(TASK, PLAN, repo, "tests fail on empty table")
    assert result == CoderResult(ok=True, timed_out=False, log_tail="Applied edit")
    cmd = captured["cmd"]
    assert Path(cmd[0]).stem == "aider"
    assert cmd[cmd.index("--model") + 1] == "openai/coder"
    assert cmd[cmd.index("--openai-api-base") + 1] == "http://127.0.0.1:4000/v1"
    assert cmd[cmd.index("--openai-api-key") + 1] == "sk-factory-local"
    assert cmd[cmd.index("--edit-format") + 1] == "diff"
    assert cmd[cmd.index("--map-tokens") + 1] == "1024"
    assert cmd[cmd.index("--line-endings") + 1] == "lf"
    for flag in (
        "--yes-always",
        "--no-auto-commits",
        "--no-check-update",
        "--no-show-model-warnings",
        "--no-analytics",
        "--no-gitignore",
    ):
        assert flag in cmd
    assert cmd[-1:] == TASK.files  # task files come last
    assert captured["cwd"] == repo
    assert captured["timeout"] == 42
    assert "GROQ_API_KEY" not in captured["env"] and "OPENROUTER_API_KEY" not in captured["env"]
    assert TASK.description in captured["message"] and "tests fail on empty table" in captured["message"]
    assert not Path(cmd[cmd.index("--message-file") + 1]).exists()  # temp prompt cleaned up
    event = log.read()[-1]
    assert event["kind"] == "coder" and event["agent"] == "coder" and event["coder"] == "aider"
    assert event["ok"] is True and event["task"] == "t1"


def test_aider_files_excluded_locally_not_via_gitignore(monkeypatch, mini_repo):
    monkeypatch.setattr(
        "factory.coders.aider_coder.run_with_timeout",
        _fake_run({}, ProcessOutcome(returncode=0, output="", timed_out=False)),
    )
    log = RunLog(mini_repo.parent / "e.jsonl")
    for _ in range(2):  # idempotent
        AiderCoder(Settings(), log).run(TASK, PLAN, mini_repo, None)
    exclude = (mini_repo / ".git" / "info" / "exclude").read_text(encoding="utf-8").splitlines()
    assert exclude.count(".aider*") == 1
    (mini_repo / ".aider.chat.history.md").write_text("x", encoding="utf-8")
    status = subprocess.run(["git", "status", "--porcelain"], cwd=mini_repo, capture_output=True, text=True).stdout
    assert status.strip() == ""
    assert not (mini_repo / ".gitignore").exists()


def test_aider_coder_nonzero_exit_and_timeout(monkeypatch, tmp_path):
    log = RunLog(tmp_path / "e.jsonl")
    monkeypatch.setattr(
        "factory.coders.aider_coder.run_with_timeout",
        _fake_run({}, ProcessOutcome(returncode=1, output="litellm.RateLimitError", timed_out=False)),
    )
    result = AiderCoder(Settings(), log).run(TASK, PLAN, tmp_path, None)
    assert not result.ok and not result.timed_out and "RateLimitError" in result.log_tail
    monkeypatch.setattr(
        "factory.coders.aider_coder.run_with_timeout",
        _fake_run({}, ProcessOutcome(returncode=None, output="partial", timed_out=True)),
    )
    result = AiderCoder(Settings(), log).run(TASK, PLAN, tmp_path, None)
    assert not result.ok and result.timed_out


def test_system_prompt_shell_hint_by_platform():
    win = system_prompt("win32")
    assert "PowerShell" in win and "Select-String" in win
    for platform in ("darwin", "linux"):
        unix = system_prompt(platform)
        assert "bash" in unix and "grep" in unix
        assert "PowerShell" not in unix and "Select-String" not in unix


def test_aider_logs_coder_token_usage_as_llm_call(monkeypatch, tmp_path):
    output = "Applied edit\nTokens: 2.3k sent, 500 received.\nTokens: 1k sent, 100 received.\n"
    monkeypatch.setattr(
        "factory.coders.aider_coder.run_with_timeout",
        lambda cmd, env, timeout, cwd=None, **kw: ProcessOutcome(returncode=0, output=output, timed_out=False),
    )
    log = RunLog(tmp_path / "events.jsonl")
    AiderCoder(Settings(), log).run(TASK, PLAN, tmp_path, None)
    usage, coder_event = log.read()
    assert usage["kind"] == "llm_call" and usage["agent"] == "coder" and usage["alias"] == "coder"
    assert (usage["prompt_tokens"], usage["completion_tokens"]) == (3300, 600)
    assert coder_event["kind"] == "coder"


def test_aider_without_token_lines_logs_no_llm_call(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "factory.coders.aider_coder.run_with_timeout",
        lambda cmd, env, timeout, cwd=None, **kw: ProcessOutcome(returncode=0, output="Applied edit", timed_out=False),
    )
    log = RunLog(tmp_path / "events.jsonl")
    AiderCoder(Settings(), log).run(TASK, PLAN, tmp_path, None)
    assert [e["kind"] for e in log.read()] == ["coder"]


def test_worker_limits_defaults():
    assert worker_limits({}) == WorkerLimits(30, 2048, 6000, 14)
    assert worker_limits({"OPENHANDS_MAX_ITERATIONS": "  "}) == WorkerLimits()


def test_worker_limits_from_env():
    env = {
        "OPENHANDS_MAX_ITERATIONS": "50",
        "OPENHANDS_MAX_OUTPUT_TOKENS": "4096",
        "OPENHANDS_MAX_MESSAGE_CHARS": "9000",
        "OPENHANDS_CONDENSER_EVENTS": "20",
        "UNRELATED": "x",
    }
    assert worker_limits(env) == WorkerLimits(50, 4096, 9000, 20)
    assert worker_limits({"OPENHANDS_MAX_ITERATIONS": "7"}) == WorkerLimits(7, 2048, 6000, 14)


@pytest.mark.parametrize("bad", ["abc", "0", "-3", "1.5"])
def test_worker_limits_reject_bad_values(bad):
    with pytest.raises(ValueError, match="OPENHANDS_MAX_OUTPUT_TOKENS"):
        worker_limits({"OPENHANDS_MAX_OUTPUT_TOKENS": bad})


def test_coder_prompt_lists_read_only_tests_and_contract(tmp_path):
    plan = PLAN.model_copy(update={"contract": ["Table.pluck(field) -> list"]})
    test = tmp_path / "tests" / "test_factory_pluck.py"
    prompt = coder_prompt(TASK, plan, None, [tmp_path / "RULES.md"], [test], tmp_path)
    assert "Make these tests pass (read-only, do not edit):\n- tests/test_factory_pluck.py" in prompt
    assert "Fixed contract (use these names exactly):\n- Table.pluck(field) -> list" in prompt
    assert "Make these tests pass" not in coder_prompt(TASK, PLAN, None)
    assert "Fixed contract (use these names exactly):\n(none)" in coder_prompt(TASK, PLAN, None)


def test_coder_prompt_rules_without_cheap_test_run():
    prompt = coder_prompt(TASK, PLAN, None)
    assert "run the existing tests" not in prompt
    assert "Export new public names" in prompt and "Do not add dependencies" in prompt
    assert prompt.rstrip().endswith("one-line summary.")  # the instructions come last


def test_aider_reads_test_files_and_suggests_no_shell_commands(monkeypatch, tmp_path):
    captured = {}
    monkeypatch.setattr("factory.coders.aider_coder.run_with_timeout",
                        _fake_run(captured, ProcessOutcome(returncode=0, output="", timed_out=False)))
    coder = AiderCoder(Settings(), RunLog(tmp_path / "e.jsonl"))
    rules = tmp_path / "RULES.md"
    test = tmp_path / "tests" / "test_factory_pluck.py"
    coder.read_files, coder.test_files = [rules], [test]
    coder.run(TASK, PLAN, tmp_path, None)
    cmd = captured["cmd"]
    reads = [cmd[i + 1] for i, arg in enumerate(cmd) if arg == "--read"]
    assert reads == [str(rules), str(test)]
    assert "--no-suggest-shell-commands" in cmd
    assert "--no-detect-urls" in cmd  # never fetch URLs named in the rules or the problem
    assert cmd[-1:] == TASK.files


def test_openhands_prompt_names_test_files(monkeypatch, tmp_path):
    captured = {}

    def run(cmd, env, timeout, cwd=None, **kw):
        captured["prompt"] = Path(cmd[cmd.index("--prompt-file") + 1]).read_text(encoding="utf-8")
        return ProcessOutcome(returncode=0, output="", timed_out=False)

    monkeypatch.setattr("factory.coders.openhands_coder.run_with_timeout", run)
    coder = OpenHandsCoder(Settings(), RunLog(tmp_path / "e.jsonl"))
    coder.test_files = [tmp_path / "tests" / "test_factory_pluck.py"]
    coder.run(TASK, PLAN, tmp_path, None)
    assert "- tests/test_factory_pluck.py" in captured["prompt"]


def test_coder_test_files_default_empty():
    assert AiderCoder(Settings(), RunLog(Path("unused.jsonl"))).test_files == []
