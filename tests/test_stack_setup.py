import json
import sys
from pathlib import Path

import pytest

from factory import stack_setup
from factory.config import Settings
from factory.events import RunLog
from factory.schemas import Question
from factory.stack_setup import (
    StackResolution,
    StackUnknown,
    exclude_artifacts,
    install,
    resolve_stack,
    try_profile,
)
from factory.stacks import BUILTIN, StackProfile
from factory.workspace import changed_files, head
from tests.fakes import FakeLLM

PYTEST = BUILTIN["python-pytest"]

_PASS_SCRIPT = (
    "import sys\n"
    "open(sys.argv[1], 'w').write('<testsuite><testcase classname=\"C\" name=\"ok\"/></testsuite>')\n"
)
_FAIL_RUN_SCRIPT = "raise SystemExit(2)\n"  # crashes: not an ok exit code, no report
_EMPTY_SCRIPT = "import sys\nopen(sys.argv[1], 'w').write('<testsuite/>')\n"  # runs, but no test


def _fake(name: str = "fake", *, script: str = _PASS_SCRIPT, install_cmds=None, detect=None) -> StackProfile:
    return StackProfile(
        name=name,
        detect=detect or ["marker.txt"],
        install_cmds=install_cmds or [],
        test_cmd=["{python}", "-c", script, "{junit}"],
        test_globs=["test_*"],
        test_dirs=["tests"],
        skip_pattern="skip",
        right_reason=["Error"],
        test_decl="def test_",
        source_exts=[".py"],
    )


def _settings(**kw) -> Settings:
    return Settings(install_timeout_s=60, test_timeout_s=60, json_retries=1, **kw)


def _no_ask(question: Question) -> str | None:
    raise AssertionError(f"unexpected question: {question.question}")


@pytest.fixture
def env(tmp_path):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    return run_dir, RunLog(run_dir / "events.jsonl")


def _events(log: RunLog, kind: str) -> list[dict]:
    return [e for e in log.read() if e["kind"] == kind]


def _profile_json(profile: StackProfile) -> str:
    return profile.model_dump_json()


def test_override_used(mini_repo, env):
    run_dir, log = env
    res = resolve_stack(mini_repo, _settings(stack="python-pytest"), FakeLLM({}), log, run_dir, _no_ask)
    assert isinstance(res, StackResolution)
    assert res.source == "override" and res.profile.name == "python-pytest"
    assert len(res.baseline.passed) == 2 and not res.baseline.crashed


def test_test_cmd_override_applied(mini_repo, env):
    run_dir, log = env
    cmd = ["{python}", "-c", _PASS_SCRIPT, "{junit}"]
    res = resolve_stack(mini_repo, _settings(test_cmd=cmd), FakeLLM({}), log, run_dir, _no_ask)
    assert res.source == "override"
    assert res.profile.test_cmd == cmd
    assert res.baseline.passed == {"C::ok"}
    ev = _events(log, "stack")[0]
    assert ev["agent"] == "stack" and ev["source"] == "override"


def test_detected_python_on_mini_repo(mini_repo, env):
    run_dir, log = env
    res = resolve_stack(mini_repo, _settings(), FakeLLM({}), log, run_dir, _no_ask)
    assert res.source == "detected" and res.profile.name == "python-pytest"
    assert len(res.baseline.passed) == 2
    ev = _events(log, "stack")[0]
    assert ev["name"] == "python-pytest" and ev["source"] == "detected"
    assert ev["baseline"]["passed"] == 2 and ev["baseline"]["crashed"] is False
    assert _events(log, "stack_try")[0]["ok"] is True


def test_first_failing_profile_falls_through_to_next(mini_repo, env, monkeypatch):
    run_dir, log = env
    bad, good = _fake("bad", script=_FAIL_RUN_SCRIPT), _fake("good")
    monkeypatch.setattr(stack_setup, "detect_profiles", lambda repo: [bad, good])
    res = resolve_stack(mini_repo, _settings(), FakeLLM({}), log, run_dir, _no_ask)
    assert res.source == "detected" and res.profile.name == "good"
    tries = _events(log, "stack_try")
    assert [(t["name"], t["ok"]) for t in tries] == [("bad", False), ("good", True)]
    assert tries[0]["reason"]


def test_llm_profile_accepted_after_retry(mini_repo, env, monkeypatch):
    run_dir, log = env
    monkeypatch.setattr(stack_setup, "detect_profiles", lambda repo: [])
    llm = FakeLLM({"stack": [_profile_json(_fake("llm-bad", script=_FAIL_RUN_SCRIPT)), _profile_json(_fake("llm-good"))]})
    seen_prompts = []
    original = llm.complete

    def spy(alias, messages, agent):
        seen_prompts.append((alias, messages[0]["content"]))
        return original(alias, messages, agent)

    llm.complete = spy
    res = resolve_stack(mini_repo, _settings(), llm, log, run_dir, _no_ask)
    assert res.source == "llm" and res.profile.name == "llm-good"
    assert [a for a, _ in seen_prompts] == ["planner", "planner"]
    assert "calc.py" in seen_prompts[0][1]  # the file list is in the prompt
    assert "{junit}" in seen_prompts[0][1] and "{{" not in seen_prompts[0][1]
    assert "rejected" in seen_prompts[1][1].lower()  # the rejection reason is fed back


def test_question_answer_used(mini_repo, env, monkeypatch):
    run_dir, log = env
    monkeypatch.setattr(stack_setup, "detect_profiles", lambda repo: [])
    llm = FakeLLM({"stack": ["not json", "still not json"]})
    asked = []
    script = run_dir / "runner.py"
    script.write_text(_PASS_SCRIPT, encoding="utf-8")

    def ask(question: Question) -> str | None:
        asked.append(question)
        return f"{Path(sys.executable).as_posix()} {script.as_posix()} {{junit}}"

    res = resolve_stack(mini_repo, _settings(), llm, log, run_dir, ask)
    assert res.source == "answer"
    assert res.baseline.passed == {"C::ok"}
    assert len(asked) == 1 and asked[0].id == "stack" and asked[0].blocking
    assert "{junit}" in asked[0].question and asked[0].default_assumption == ""


def test_all_fail_raises_stack_unknown(mini_repo, env, monkeypatch):
    run_dir, log = env
    monkeypatch.setattr(stack_setup, "detect_profiles", lambda repo: [_fake("bad", script=_FAIL_RUN_SCRIPT)])
    llm = FakeLLM({"stack": ["nope", "nope"]})
    with pytest.raises(StackUnknown):
        resolve_stack(mini_repo, _settings(), llm, log, run_dir, lambda q: None)
    with pytest.raises(StackUnknown):  # an empty answer is no answer
        resolve_stack(mini_repo, _settings(), FakeLLM({"stack": ["nope", "nope"]}), log, run_dir, lambda q: "  ")


def test_zero_test_repo_empty_baseline_accepted(mini_repo, env):
    run_dir, log = env
    for p in (mini_repo / "tests").glob("*.py"):
        p.unlink()
    res = resolve_stack(mini_repo, _settings(), FakeLLM({}), log, run_dir, _no_ask)
    assert res.source == "detected"
    assert res.baseline.empty and not res.baseline.crashed
    assert _events(log, "stack")[0]["baseline"]["empty"] is True


def test_a_guessed_setup_that_runs_no_tests_in_a_repo_with_tests_is_rejected(mini_repo, env, monkeypatch):
    # run 20261212-000305: the guessed `node -e` test command ran 0 of TaskFlow's 110 tests and was accepted, so no
    # feature could ever be checked
    run_dir, log = env
    monkeypatch.setattr(stack_setup, "detect_profiles", lambda repo: [])
    llm = FakeLLM({"stack": [_profile_json(_fake("llm-empty", script=_EMPTY_SCRIPT)), _profile_json(_fake("llm-good"))]})
    res = resolve_stack(mini_repo, _settings(), llm, log, run_dir, _no_ask)
    assert res.profile.name == "llm-good" and not res.baseline.empty
    first = _events(log, "stack_try")[0]
    assert first["name"] == "llm-empty" and not first["ok"]
    assert "ran no tests" in first["reason"] and "tests/test_calc.py" in first["reason"]


def test_a_guessed_setup_that_runs_no_tests_in_a_repo_without_tests_is_kept(mini_repo, env, monkeypatch):
    run_dir, log = env
    (mini_repo / "tests" / "test_calc.py").unlink()
    (mini_repo / "tests" / "latest_notes.py").write_text("x = 1\n", encoding="utf-8")  # a test-like name, no test
    monkeypatch.setattr(stack_setup, "detect_profiles", lambda repo: [])
    llm = FakeLLM({"stack": [_profile_json(_fake("llm-empty", script=_EMPTY_SCRIPT))]})
    res = resolve_stack(mini_repo, _settings(), llm, log, run_dir, _no_ask)
    assert res.profile.name == "llm-empty" and res.baseline.empty


def test_install_excludes_artifacts_from_git(mini_repo):
    profile = BUILTIN["node-jest"]
    base = head(mini_repo)
    (mini_repo / "node_modules").mkdir()
    (mini_repo / "node_modules" / "x.js").write_text("1", encoding="utf-8")
    assert "node_modules/x.js" in changed_files(mini_repo, base)
    exclude_artifacts(mini_repo, profile)
    exclude_artifacts(mini_repo, profile)  # idempotent
    assert "node_modules/x.js" not in changed_files(mini_repo, base)
    text = (mini_repo / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    assert text.splitlines().count("node_modules/") == 1


def test_install_failure_rejects_profile(mini_repo, env, tmp_path):
    run_dir, _ = env
    failing = _fake(install_cmds=[[sys.executable, "-c", "print('boom-output'); raise SystemExit(3)"]])
    ok, output = install(mini_repo, failing, 60)
    assert not ok and "boom-output" in output
    result, reason = try_profile(mini_repo, failing, run_dir, _settings())
    assert result is None and "install" in reason.lower()


def test_install_runs_commands_in_order_in_repo(mini_repo):
    profile = _fake(install_cmds=[
        [sys.executable, "-c", "open('one.txt','w').write('1')"],
        [sys.executable, "-c", "import os; assert os.path.exists('one.txt'); open('two.txt','w').write('2')"],
    ])
    ok, _ = install(mini_repo, profile, 60)
    assert ok and (mini_repo / "two.txt").exists()


def test_install_timeout_kills_tree_and_fails(mini_repo):
    sleeper = "import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); time.sleep(60)"
    import time
    start = time.monotonic()
    ok, output = install(mini_repo, _fake(install_cmds=[[sys.executable, "-c", sleeper]]), 3)
    assert time.monotonic() - start < 25
    assert not ok and "timed out after 3s" in output


def test_try_profile_rejects_crashed_baseline(mini_repo, env):
    run_dir, _ = env
    result, reason = try_profile(mini_repo, _fake(script=_FAIL_RUN_SCRIPT), run_dir, _settings())
    assert result is None and "crash" in reason.lower()


def test_python_venv_fallback_on_import_error(mini_repo, env, monkeypatch):
    run_dir, log = env
    marker = run_dir / "venv-created"
    script = (
        "import os, sys\n"
        f"if not os.path.exists({str(marker)!r}):\n"
        "    print('ModuleNotFoundError: No module named dep'); raise SystemExit(2)\n"
        "open(sys.argv[1], 'w').write('<testsuite><testcase classname=\"C\" name=\"ok\"/></testsuite>')\n"
    )
    profile = _fake("python-pytest", script=script)
    created = []

    def fake_create(repo, venv_dir, timeout_s):
        created.append(venv_dir)
        marker.write_text("x", encoding="utf-8")
        return sys.executable, ""

    monkeypatch.setattr(stack_setup, "_create_venv", fake_create)
    monkeypatch.setattr(stack_setup, "detect_profiles", lambda repo: [profile])
    res = resolve_stack(mini_repo, _settings(), FakeLLM({}), log, run_dir, _no_ask)
    assert len(created) == 1 and created[0] == run_dir / ".venv"
    assert res.source == "detected" and res.baseline.passed == {"C::ok"}
    assert "{python}" not in res.profile.test_cmd and sys.executable in res.profile.test_cmd


def test_python_venv_not_attempted_for_other_crashes(mini_repo, env, monkeypatch):
    run_dir, _ = env
    monkeypatch.setattr(stack_setup, "_create_venv", lambda *a: pytest.fail("venv must not be created"))
    result, _ = try_profile(mini_repo, _fake("python-pytest", script=_FAIL_RUN_SCRIPT), run_dir, _settings())
    assert result is None


def test_python_venv_attempted_once_even_if_still_crashing(mini_repo, env, monkeypatch):
    run_dir, _ = env
    script = "print('ImportError: nope'); raise SystemExit(2)\n"
    calls = []
    monkeypatch.setattr(stack_setup, "_create_venv", lambda *a: calls.append(a) or (sys.executable, ""))
    result, reason = try_profile(mini_repo, _fake("python-pytest", script=script), run_dir, _settings())
    assert result is None and len(calls) == 1


def test_manifest_contents_in_llm_prompt(mini_repo, env, monkeypatch):
    run_dir, log = env
    monkeypatch.setattr(stack_setup, "detect_profiles", lambda repo: [])
    (mini_repo / "package.json").write_text(json.dumps({"name": "x" * 10, "pad": "y" * 6000}), encoding="utf-8")
    prompts = []
    llm = FakeLLM({"stack": [_profile_json(_fake("llm-good"))]})
    original = llm.complete
    llm.complete = lambda alias, messages, agent: prompts.append(messages[0]["content"]) or original(alias, messages, agent)
    resolve_stack(mini_repo, _settings(), llm, log, run_dir, _no_ask)
    assert '"name": "xxxxxxxxxx"' in prompts[0]
    assert "y" * 4500 not in prompts[0]  # truncated to 4k chars


def test_install_keeps_registry_tokens_but_drops_api_keys(mini_repo, monkeypatch):
    from factory import stack_setup
    from factory.proc import ProcessOutcome
    seen = {}

    def fake_run(cmd, env, timeout, cwd):
        seen.update(env)
        return ProcessOutcome(returncode=0, output="", timed_out=False)

    monkeypatch.setattr(stack_setup, "run_with_timeout", fake_run)
    monkeypatch.setenv("NPM_TOKEN", "npm-registry-token")
    monkeypatch.setenv("GROQ_API_KEY", "llm-key")
    ok, _ = stack_setup._run_command(["git", "--version"], mini_repo, 30)
    assert ok
    assert seen.get("NPM_TOKEN") == "npm-registry-token"
    assert "GROQ_API_KEY" not in seen


def test_a_destructive_install_command_is_refused_and_never_runs(mini_repo, tmp_path):
    marker = tmp_path / "ran.txt"
    profile = _fake(install_cmds=[[sys.executable, "-c", f"open({str(marker)!r}, 'w')", "dropdb", "shop"]])
    ok, out = install(mini_repo, profile, 60)
    assert not ok and "destructive-operation guard refused" in out and "drop-database" in out
    assert not marker.exists()


# ---- Node projects in sub-folders (Kalamio: frontend/ and server/, no root package.json) ----------------

_FAIL_ALL_SCRIPT = (  # runs, but every test fails: a report with one failure, exit code 1
    "import sys\n"
    "open(sys.argv[1], 'w').write('<testsuite><testcase classname=\"C\" name=\"bad\">"
    "<failure message=\"Failed to start forks worker\"/></testcase></testsuite>')\n"
    "raise SystemExit(1)\n"
)


def _nested_node_repo(tmp_path: Path, runner: str = "vitest") -> Path:
    from tests.conftest import _git
    repo = tmp_path / "monorepo"
    for folder in ("frontend", "server"):
        (repo / folder).mkdir(parents=True)
        (repo / folder / "package.json").write_text(
            json.dumps({"scripts": {"test": f"{runner} run"}, "devDependencies": {runner: "^3.0.0"}}), encoding="utf-8")
    (repo / "README.md").write_text("two node projects\n", encoding="utf-8")
    _git(repo, "init")
    _git(repo, "config", "user.name", "factory")
    _git(repo, "config", "user.email", "factory@example.com")
    _git(repo, "add", "-A")
    _git(repo, "commit", "--no-verify", "-m", "initial")
    return repo


def test_test_cmd_on_nested_node_projects_uses_the_node_profile_without_install(tmp_path, env):
    run_dir, log = env
    repo = _nested_node_repo(tmp_path)
    cmd = ["{python}", "-c", _PASS_SCRIPT, "{junit}"]
    res = resolve_stack(repo, _settings(test_cmd=cmd), FakeLLM({}), log, run_dir, _no_ask)
    assert res.source == "override" and res.profile.name == "node-vitest"
    assert res.profile.install_cmds == [] and res.profile.test_cmd == cmd
    assert res.profile.right_reason == BUILTIN["node-vitest"].right_reason  # not the generic "any error" pattern
    assert not (repo / "package-lock.json").exists()  # nothing was installed at the root


def test_answered_test_cmd_on_nested_node_projects_uses_the_node_profile(tmp_path, env, monkeypatch):
    run_dir, log = env
    repo = _nested_node_repo(tmp_path, runner="jest")
    script = run_dir / "runner.py"
    script.write_text(_PASS_SCRIPT, encoding="utf-8")
    answer = f"{Path(sys.executable).as_posix()} {script.as_posix()} {{junit}}"
    res = resolve_stack(repo, _settings(), FakeLLM({"stack": ["nope", "nope"]}), log, run_dir, lambda q: answer)
    assert res.source == "answer" and res.profile.name == "node-jest" and res.profile.install_cmds == []


def test_test_cmd_without_any_node_project_keeps_the_generic_profile(mini_repo, env, monkeypatch):
    run_dir, log = env
    monkeypatch.setattr(stack_setup, "detect_profiles", lambda repo: [])
    cmd = ["{python}", "-c", _PASS_SCRIPT, "{junit}"]
    res = resolve_stack(mini_repo, _settings(test_cmd=cmd), FakeLLM({}), log, run_dir, _no_ask)
    assert res.profile.name == "custom"


# ---- a guessed profile that fails every test is no profile ------------------------------------------------

def test_detected_profile_failing_every_test_is_rejected(mini_repo, env, monkeypatch):
    run_dir, log = env
    monkeypatch.setattr(stack_setup, "detect_profiles",
                        lambda repo: [_fake("all-red", script=_FAIL_ALL_SCRIPT), _fake("good")])
    res = resolve_stack(mini_repo, _settings(), FakeLLM({}), log, run_dir, _no_ask)
    assert res.source == "detected" and res.profile.name == "good"
    first = _events(log, "stack_try")[0]
    assert first["name"] == "all-red" and first["ok"] is False and "no test passes" in first["reason"]


def test_llm_profile_failing_every_test_is_rejected_and_the_operator_is_asked(mini_repo, env, monkeypatch):
    """11 Dec: a guessed `npx vitest run --root=frontend` failed all 51 files and the run went on with it."""
    run_dir, log = env
    monkeypatch.setattr(stack_setup, "detect_profiles", lambda repo: [])
    red = _profile_json(_fake("llm-red", script=_FAIL_ALL_SCRIPT))
    asked = []
    with pytest.raises(StackUnknown):
        resolve_stack(mini_repo, _settings(), FakeLLM({"stack": [red, red]}), log, run_dir,
                      lambda q: asked.append(q) or None)
    assert len(asked) == 1 and asked[0].id == "stack"
    tries = _events(log, "stack_try")
    assert [t["ok"] for t in tries] == [False, False]
    assert "no test passes" in tries[0]["reason"]
    assert "no test passes" in _events(log, "stack_try")[1]["reason"]


def test_operator_test_cmd_failing_every_test_is_still_accepted(mini_repo, env):
    run_dir, log = env
    cmd = ["{python}", "-c", _FAIL_ALL_SCRIPT, "{junit}"]
    res = resolve_stack(mini_repo, _settings(test_cmd=cmd), FakeLLM({}), log, run_dir, _no_ask)
    assert res.source == "override" and res.baseline.failed == {"C::bad"} and not res.baseline.passed


# --- the generic setup never takes a test that cannot load for "red for the right reason" ---


@pytest.mark.parametrize("detail", [
    # run 20261211-202901: a CommonJS test written into TaskFlow's ES-module client/
    "ReferenceError: require is not defined in ES module scope, you can use import instead",
    "ReferenceError: __dirname is not defined in ES module scope",
    "SyntaxError: Cannot use import statement outside a module",
    "SyntaxError: Unexpected end of input",
    "SyntaxError: invalid syntax",
])
def test_generic_rejects_a_test_file_that_cannot_load(detail):
    from factory.stack_setup import _GENERIC
    from factory.verifier import failed_for_right_reason
    assert not failed_for_right_reason(detail, _GENERIC)


@pytest.mark.parametrize("detail", [
    "AssertionError: Expected values to be strictly deep-equal",
    "Error: Cannot find module '../src/utils/duplicate.js'",
    "SyntaxError: The requested module '../src/utils/pomodoro.js' does not provide an export named 'skip'",
    "TypeError: duplicateTask is not a function",
    "ReferenceError: duplicateTask is not defined",
])
def test_generic_still_accepts_a_missing_feature(detail):
    from factory.stack_setup import _GENERIC
    from factory.verifier import failed_for_right_reason
    assert failed_for_right_reason(detail, _GENERIC)


def test_profiles_without_wrong_reason_are_unchanged():
    from factory.verifier import failed_for_right_reason
    assert all(p.wrong_reason == [] for p in BUILTIN.values())
    assert failed_for_right_reason("ReferenceError: require is not defined in ES module scope",
                                   BUILTIN["node-jest"]) == failed_for_right_reason(
        "ReferenceError: x is not defined", BUILTIN["node-jest"])


def test_an_invalid_wrong_reason_regex_is_reported():
    from factory.stack_setup import _check_regexes
    bad = PYTEST.model_copy(update={"wrong_reason": ["("]})
    assert _check_regexes(bad).startswith("invalid regex '('")


def test_an_invalid_symbol_pattern_is_reported():
    from factory.stack_setup import _check_regexes
    bad = PYTEST.model_copy(update={"symbol_patterns": ["("]})
    assert _check_regexes(bad).startswith("invalid regex '('")


def test_a_guessed_setup_accepts_assertion_failures_and_rejects_broken_files():
    # run 20261211-214126: the guessed node-test setup only accepted "missing name" errors, so every correct test of
    # a reorder (it can only fail on an assertion) was rejected three times
    from factory.stack_setup import _with_standard_reasons
    from factory.verifier import failed_for_right_reason
    guessed = PYTEST.model_copy(update={"name": "node-test", "wrong_reason": [], "right_reason": [
        "Cannot find module", "is not a function", "is not defined"]})
    before = ("testCodeFailure: Expected values to be strictly deep-equal:\n+ actual - expected\n\n"
              "  [\n    'Dashboard',\n+   'Profile',")
    assert not failed_for_right_reason(before, guessed)
    fixed = _with_standard_reasons(guessed)
    assert failed_for_right_reason(before, fixed)
    for detail in ["AssertionError: 1 == 2", "ERR_ASSERTION: values differ",
                   "org.opentest4j.AssertionFailedError: expected: <3> but was: <2>", "assert 2 == 3"]:
        assert failed_for_right_reason(detail, fixed), detail
    for detail in ["ReferenceError: require is not defined in ES module scope",
                   "SyntaxError: Unexpected token '<'", "SyntaxError: Expected ';'"]:
        assert not failed_for_right_reason(detail, fixed), detail
    assert fixed.right_reason[:3] == guessed.right_reason  # the model's own rules stay, first
    assert _with_standard_reasons(fixed) == fixed


def test_a_guessed_wrong_reason_cannot_reject_assertion_failures():
    # run 20261211-231516: the guessed node-test setup listed assertion errors as wrong reasons, which are checked
    # first, so every correct test of f2 and f3 was rejected three times
    from factory.stack_setup import _BROKEN_TEST_FILE, _with_standard_reasons
    from factory.verifier import failed_for_right_reason
    guessed = PYTEST.model_copy(update={"name": "node-node-test", "right_reason": ["AssertionError"], "wrong_reason": [
        "AssertionError", "ERR_ASSERTION", "actual.*expected", "require is not defined",
        "Cannot use import statement outside a module", "is not defined in ES module scope",
        "SyntaxError(?!.*does not provide an export named)"]})
    fixed = _with_standard_reasons(guessed)
    assert fixed.wrong_reason[:3] == ["require is not defined", "Cannot use import statement outside a module",
                                      "is not defined in ES module scope"]
    assert set(_BROKEN_TEST_FILE) <= set(fixed.wrong_reason)
    for detail in ["AssertionError: Dashboard should render exactly one TaskStatusPieChart\n\n0 !== 1",
                   "AssertionError: TaskStatusPieChart.jsx should exist",
                   "AssertionError [ERR_ASSERTION]: Expected values to be strictly equal:\n+ actual - expected"]:
        assert failed_for_right_reason(detail, fixed), detail
    assert not failed_for_right_reason("ReferenceError: require is not defined in ES module scope", fixed)
    assert _with_standard_reasons(fixed) == fixed


def test_the_guessed_setup_in_use_has_the_standard_reasons(mini_repo, env, monkeypatch):
    run_dir, log = env
    monkeypatch.setattr(stack_setup, "detect_profiles", lambda repo: [])
    res = resolve_stack(mini_repo, _settings(), FakeLLM({"stack": [_profile_json(_fake("llm-good"))]}), log, run_dir,
                        _no_ask)
    assert res.source == "llm"
    assert "AssertionError" in res.profile.right_reason and "require is not defined" in res.profile.wrong_reason


def test_a_guessed_setup_does_not_lock_dependency_files():
    # run 20261211-222201: the guessed setup protected package.json, so the Coder could never add recharts
    from factory.stack_setup import _with_standard_reasons
    from factory.stacks import is_protected_path
    guessed = PYTEST.model_copy(update={"protected_files": [
        "package.json", "client/package-lock.json", "yarn.lock", "requirements*.txt", "pom.xml",
        "jest.config.js", "vite.config.js", "conftest.py"]})
    fixed = _with_standard_reasons(guessed)
    assert fixed.protected_files == ["jest.config.js", "vite.config.js", "conftest.py"]
    assert not is_protected_path(fixed, "client/package.json")
    assert is_protected_path(fixed, "jest.config.js")


def test_a_missing_module_is_the_right_reason_for_a_guessed_setup():
    from factory.stack_setup import _with_standard_reasons
    from factory.verifier import failed_for_right_reason
    fixed = _with_standard_reasons(PYTEST.model_copy(update={"right_reason": ["nothing"], "wrong_reason": []}))
    assert failed_for_right_reason(
        "testCodeFailure: test failed\nError [ERR_MODULE_NOT_FOUND]: Cannot find module '/r/src/x.js'", fixed)


def _commit_all(repo: Path, message: str = "change") -> None:
    from factory.workspace import _git
    _git(repo, "add", "-A")
    _git(repo, "commit", "--no-verify", "-m", message)


def _other_run(env) -> tuple[Path, RunLog]:
    run_dir, _ = env
    second = run_dir.parent / "run-2"
    second.mkdir()
    return second, RunLog(second / "events.jsonl")


def test_a_setup_that_worked_is_tried_first_by_the_next_run(mini_repo, env, monkeypatch):
    # runs 20261211-231516 and 20261212-000305 guessed TaskFlow's setup twice: right (110 tests), then wrong (0)
    run_dir, log = env
    monkeypatch.setattr(stack_setup, "detect_profiles", lambda repo: [])
    first = resolve_stack(mini_repo, _settings(), FakeLLM({"stack": [_profile_json(_fake("llm-good"))]}), log,
                          run_dir, _no_ask)
    assert first.source == "llm"
    assert len(list((run_dir.parent / stack_setup.MEMORY_DIR).glob("*.json"))) == 1
    second_dir, second_log = _other_run(env)
    again = resolve_stack(mini_repo, _settings(), FakeLLM({}), second_log, second_dir, _no_ask)  # no model call
    assert again.source == "remembered" and again.profile.name == "llm-good"
    assert "AssertionError" in again.profile.right_reason  # today's standard reasons


def test_a_remembered_setup_is_not_used_after_the_manifests_change(mini_repo, env, monkeypatch):
    run_dir, log = env
    monkeypatch.setattr(stack_setup, "detect_profiles", lambda repo: [])
    resolve_stack(mini_repo, _settings(), FakeLLM({"stack": [_profile_json(_fake("llm-good"))]}), log, run_dir, _no_ask)
    (mini_repo / "requirements.txt").write_text("pytest\n", encoding="utf-8")
    _commit_all(mini_repo)
    second_dir, second_log = _other_run(env)
    again = resolve_stack(mini_repo, _settings(), FakeLLM({"stack": [_profile_json(_fake("llm-new"))]}), second_log,
                          second_dir, _no_ask)
    assert again.source == "llm" and again.profile.name == "llm-new"


def test_a_remembered_setup_that_fails_is_replaced(mini_repo, env, monkeypatch):
    run_dir, log = env
    monkeypatch.setattr(stack_setup, "detect_profiles", lambda repo: [])
    resolve_stack(mini_repo, _settings(), FakeLLM({"stack": [_profile_json(_fake("llm-old", script=_EMPTY_SCRIPT)),
                                                             _profile_json(_fake("llm-good"))]}), log, run_dir, _no_ask)
    memory = next((run_dir.parent / stack_setup.MEMORY_DIR).glob("*.json"))
    saved = json.loads(memory.read_text(encoding="utf-8"))
    saved["profile"] = _fake("llm-broken", script=_FAIL_RUN_SCRIPT).model_dump(mode="json")  # it stopped working
    memory.write_text(json.dumps(saved), encoding="utf-8")
    second_dir, second_log = _other_run(env)
    again = resolve_stack(mini_repo, _settings(), FakeLLM({"stack": [_profile_json(_fake("llm-new"))]}), second_log,
                          second_dir, _no_ask)
    assert again.profile.name == "llm-new"
    tries = _events(second_log, "stack_try")
    assert tries[0]["source"] == "remembered" and not tries[0]["ok"]
    assert json.loads(memory.read_text(encoding="utf-8"))["profile"]["name"] == "llm-new"


def test_an_override_is_not_remembered(mini_repo, env):
    run_dir, log = env
    resolve_stack(mini_repo, _settings(stack="python-pytest"), FakeLLM({}), log, run_dir, _no_ask)
    assert not (run_dir.parent / stack_setup.MEMORY_DIR).exists()


def test_the_model_sees_sub_folder_manifests_ci_files_and_test_imports(mini_repo):
    # run 20261212-000305: the model saw only the root package.json, not client/ and server/ nor ci.yml
    files = {
        "package.json": '{"scripts": {"test": "npm test --prefix server && npm test --prefix client"}}',
        "client/package.json": '{"scripts": {"test": "node --test test/*.test.js"}}',
        "server/package.json": '{"scripts": {"test": "node --test"}}',
        "node_modules/dep/package.json": '{"name": "dep"}',
        ".github/workflows/ci.yml": "jobs:\n  test:\n    steps:\n      - run: npm test --prefix client\n",
        "client/test/sidebar.test.js": "import { test } from 'node:test';\n\ntest('sidebar', () => {});\n",
    }
    for rel, text in files.items():
        (mini_repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (mini_repo / rel).write_text(text, encoding="utf-8")
    _commit_all(mini_repo)
    shown = stack_setup._manifests(mini_repo)
    for label in ("--- package.json ---", "--- client/package.json ---", "--- server/package.json ---",
                  "--- CI file .github/workflows/ci.yml ---", "--- start of test file client/test/sidebar.test.js ---",
                  "import { test } from 'node:test';"):
        assert label in shown, label
    assert "node_modules" not in shown
    assert shown.index("--- package.json ---") < shown.index("--- client/package.json ---")
