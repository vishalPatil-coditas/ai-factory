import shutil
import subprocess
import sys
import time
from pathlib import Path

from factory import verifier, workspace
import pytest

from factory.proc import ProcessOutcome
from factory.stacks import BUILTIN, with_test_cmd
from factory.verifier import (
    TestResult,
    added_skip_markers,
    compile_crash_right_reason,
    failed_for_right_reason,
    is_build_artifact,
    missing_symbols,
    parse_junit_files,
    protected_violations,
    run_lint,
    run_tests,
    summarize_failures,
)

PYTEST = BUILTIN["python-pytest"]


def _run(repo: Path, tmp_path: Path) -> TestResult:
    return run_tests(repo, PYTEST, tmp_path / "junit.xml")


def test_run_tests_green(mini_repo, tmp_path):
    result = _run(mini_repo, tmp_path)
    assert len(result.passed) == 2
    assert result.failed == set()
    assert not result.crashed
    assert result.all_green


def test_run_tests_failure(mini_repo, tmp_path):
    (mini_repo / "calc.py").write_text("def add(a, b): return 0\n", encoding="utf-8")
    result = _run(mini_repo, tmp_path)
    assert any("test_add" in t and "negative" not in t for t in result.failed)
    assert not result.crashed
    assert not result.all_green


def test_run_tests_import_error_is_red(mini_repo, tmp_path):
    (mini_repo / "calc.py").write_text("def add(a, b) return a + b\n", encoding="utf-8")
    result = _run(mini_repo, tmp_path)
    assert result.crashed or result.failed
    assert not result.all_green


def test_run_tests_conftest_crash_is_red(mini_repo, tmp_path):
    (mini_repo / "conftest.py").write_text("raise RuntimeError('boom')\n", encoding="utf-8")
    result = _run(mini_repo, tmp_path)
    assert result.crashed
    assert not result.all_green


def test_run_tests_no_tests_collected_is_empty(mini_repo, tmp_path):
    # v2 (spec 5.2.3): pytest exit 5 ("no tests") is an empty baseline, not a crash
    (mini_repo / "tests" / "test_calc.py").unlink()
    result = _run(mini_repo, tmp_path)
    assert result.empty
    assert not result.crashed
    assert result.ids == set()


def test_run_tests_missing_command_is_crashed(mini_repo, tmp_path):
    result = run_tests(
        mini_repo, with_test_cmd(PYTEST, ["definitely-not-a-real-command-xyz"]), tmp_path / "junit.xml"
    )
    assert result.crashed
    assert not result.all_green


def test_run_tests_skipped_is_neither_passed_nor_failed(mini_repo, tmp_path):
    (mini_repo / "tests" / "test_calc.py").write_text(
        "import pytest\nfrom calc import add\n\n\n"
        "def test_add():\n    assert add(1, 2) == 3\n\n\n"
        "@pytest.mark.skip\ndef test_skipped():\n    pass\n",
        encoding="utf-8",
    )
    result = _run(mini_repo, tmp_path)
    assert len(result.passed) == 1
    assert result.failed == set()
    assert not any("skipped" in t for t in result.passed | result.failed)


def test_run_tests_does_not_leak_api_keys(mini_repo, tmp_path, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "secret-value")
    monkeypatch.setenv("OPENROUTER_API_KEY", "secret-value")
    monkeypatch.setenv("some_other_api_key", "secret-value")
    monkeypatch.setenv("KEEP_ME", "1")
    (mini_repo / "tests" / "test_calc.py").write_text(
        "import os\n\n\ndef test_no_key():\n"
        "    assert not [k for k in os.environ if k.upper().endswith('_API_KEY')]\n"
        "    assert os.environ['KEEP_ME'] == '1'\n",
        encoding="utf-8",
    )
    assert _run(mini_repo, tmp_path).all_green


def test_run_tests_survives_verbose_addopts(mini_repo, tmp_path):
    (mini_repo / "pytest.ini").write_text(
        "[pytest]\npythonpath = .\naddopts = --verbose\n", encoding="utf-8", newline="\n"
    )
    result = _run(mini_repo, tmp_path)
    assert len(result.passed) == 2
    assert result.all_green


def test_run_tests_keeps_only_output_tail(mini_repo, tmp_path):
    (mini_repo / "tests" / "test_calc.py").write_text(
        "def test_noisy():\n    print('x' * 20000)\n    assert False\n", encoding="utf-8"
    )
    result = run_tests(mini_repo, with_test_cmd(PYTEST, [*PYTEST.test_cmd, "-s"]), tmp_path / "junit.xml")
    assert len(result.output) <= 8000
    assert not result.all_green


def test_run_lint(mini_repo):
    assert run_lint(mini_repo, []) == (True, "")
    ok, _ = run_lint(mini_repo, [sys.executable, "-c", "pass"])
    assert ok
    ok, out = run_lint(mini_repo, [sys.executable, "-c", "print('bad style'); raise SystemExit(1)"])
    assert not ok and "bad style" in out
    ok, out = run_lint(mini_repo, ["definitely-not-a-real-command-xyz"])
    assert not ok and out


def test_protected_edit_existing_test(mini_repo):
    base = workspace.head(mini_repo)
    path = mini_repo / "tests" / "test_calc.py"
    path.write_text(path.read_text(encoding="utf-8") + "\n# edit\n", encoding="utf-8")
    violations = protected_violations(mini_repo, base, PYTEST)
    assert any("tests/test_calc.py" in v for v in violations)


def test_protected_new_test_file_anywhere(mini_repo):
    base = workspace.head(mini_repo)
    (mini_repo / "pkg").mkdir()
    (mini_repo / "pkg" / "test_x.py").write_text("def test_x(): pass\n", encoding="utf-8")
    assert any("pkg/test_x.py" in v for v in protected_violations(mini_repo, base, PYTEST))


def test_protected_other_test_file_shapes(mini_repo):
    base = workspace.head(mini_repo)
    (mini_repo / "x_test.py").write_text("y = 1\n", encoding="utf-8")
    (mini_repo / "pkg").mkdir()
    (mini_repo / "pkg" / "conftest.py").write_text("y = 1\n", encoding="utf-8")
    (mini_repo / "tests" / "helper.py").write_text("y = 1\n", encoding="utf-8")
    (mini_repo / "tox.ini").write_text("[tox]\n", encoding="utf-8")
    (mini_repo / "setup.cfg").write_text("[metadata]\n", encoding="utf-8")
    joined = "\n".join(protected_violations(mini_repo, base, PYTEST))
    for name in ("x_test.py", "pkg/conftest.py", "tests/helper.py", "tox.ini", "setup.cfg"):
        assert name in joined


def test_protected_pytest_ini_change(mini_repo):
    base = workspace.head(mini_repo)
    (mini_repo / "pytest.ini").write_text(
        "[pytest]\npythonpath = .\naddopts = -k nothing\n", encoding="utf-8", newline="\n"
    )
    assert any("pytest.ini" in v for v in protected_violations(mini_repo, base, PYTEST))


def test_protected_rename_of_test_file(mini_repo):
    base = workspace.head(mini_repo)
    (mini_repo / "tests" / "test_calc.py").rename(mini_repo / "calc_extra.py")
    subprocess.run(["git", "add", "-A"], cwd=mini_repo, check=True)
    violations = protected_violations(mini_repo, base, PYTEST)
    assert any("tests/test_calc.py" in v for v in violations)


def test_protected_pyproject_pytest_section(mini_repo):
    pyproject = mini_repo / "pyproject.toml"
    pyproject.write_text("[project]\nname = 'x'\n\n[tool.pytest.ini_options]\nx = 1\n", encoding="utf-8")
    workspace.commit_all(mini_repo, "add pyproject")
    base = workspace.head(mini_repo)
    pyproject.write_text(
        "[project]\nname = 'y'\n\n[tool.pytest.ini_options]\nx = 1\n", encoding="utf-8"
    )
    assert protected_violations(mini_repo, base, PYTEST) == []  # unrelated change is fine
    pyproject.write_text(
        "[project]\nname = 'y'\n\n[tool.pytest.ini_options]\nx = 2\n", encoding="utf-8"
    )
    assert any("pyproject.toml" in v for v in protected_violations(mini_repo, base, PYTEST))


def test_protected_pyproject_new_pytest_section(mini_repo):
    base = workspace.head(mini_repo)
    (mini_repo / "pyproject.toml").write_text(
        "[tool.pytest.ini_options]\naddopts = '-k nothing'\n", encoding="utf-8"
    )
    assert any("pyproject.toml" in v for v in protected_violations(mini_repo, base, PYTEST))


def test_protected_skip_marker(mini_repo):
    base = workspace.head(mini_repo)
    (mini_repo / "calc.py").write_text(
        "import pytest\n\n\n@pytest.mark.skip\ndef add(a, b): return a + b\n", encoding="utf-8"
    )
    assert protected_violations(mini_repo, base, PYTEST)


def test_protected_other_skip_forms(mini_repo):
    base = workspace.head(mini_repo)
    for i, line in enumerate(
        ["@pytest.mark.xfail", "pytest.skip('x')", "@unittest.skip('x')"]
    ):
        (mini_repo / f"m{i}.py").write_text(f"{line}\n", encoding="utf-8")
    assert len(protected_violations(mini_repo, base, PYTEST)) >= 3


def test_protected_removed_skip_marker_is_not_a_violation(mini_repo):
    (mini_repo / "calc.py").write_text(
        "def add(a, b): return a + b  # pytest.mark.skip\n", encoding="utf-8"
    )
    workspace.commit_all(mini_repo, "has marker")
    base = workspace.head(mini_repo)
    (mini_repo / "calc.py").write_text("def add(a, b): return a + b\n", encoding="utf-8")
    assert protected_violations(mini_repo, base, PYTEST) == []


def test_protected_clean_change(mini_repo):
    base = workspace.head(mini_repo)
    (mini_repo / "calc.py").write_text("def add(a, b):\n    return b + a\n", encoding="utf-8")
    assert protected_violations(mini_repo, base, PYTEST) == []


def test_protected_ignores_pycache_and_pyc(mini_repo, tmp_path):
    base = workspace.head(mini_repo)
    result = _run(mini_repo, tmp_path)  # pytest leaves __pycache__ behind (mini_repo has no .gitignore)
    assert result.all_green
    assert any("__pycache__" in p for p in workspace.changed_files(mini_repo, base))
    (mini_repo / "stray.pyc").write_bytes(b"\x00")
    assert protected_violations(mini_repo, base, PYTEST) == []


def test_is_build_artifact():
    assert is_build_artifact("tests/__pycache__/test_calc.cpython-312.pyc")
    assert is_build_artifact("pkg\\__pycache__\\x.py")
    assert is_build_artifact("stray.pyc")
    assert is_build_artifact("mod.pyo")
    assert not is_build_artifact("tests/test_calc.py")
    assert not is_build_artifact("calc.py")


def test_summarize_failures_truncates_and_lists_ids():
    result = TestResult(
        passed=set(), failed={"tests.test_a::test_one"}, crashed=False, output="o" * 10000 + "TAIL"
    )
    text = summarize_failures(result, max_chars=500)
    assert len(text) <= 500
    assert text.startswith("Failed tests:")
    assert "tests.test_a::test_one" in text
    assert text.endswith("TAIL")


def test_summarize_failures_reports_crash():
    result = TestResult(passed=set(), failed=set(), crashed=True, output="SyntaxError: bad")
    text = summarize_failures(result)
    assert "crash" in text.lower()
    assert "SyntaxError: bad" in text


def test_run_tests_records_failure_details(mini_repo, tmp_path):
    (mini_repo / "tests" / "test_details.py").write_text(
        "import calc\n\n\n"
        "def test_assert():\n    assert calc.add(1, 1) == 3\n\n\n"
        "def test_attr():\n    calc.nope\n\n\n"
        "def test_value():\n    int('x')\n",
        encoding="utf-8",
    )
    result = _run(mini_repo, tmp_path)
    assert result.failures["tests.test_details::test_assert"].startswith("AssertionError")
    assert result.failures["tests.test_details::test_attr"].startswith("AttributeError")
    assert result.failures["tests.test_details::test_value"].startswith("ValueError")
    assert set(result.failures) == result.failed


def test_run_tests_marks_fixture_errors(mini_repo, tmp_path):
    (mini_repo / "tests" / "test_fix.py").write_text(
        "import pytest\n\n\n@pytest.fixture\ndef fx():\n    raise AttributeError('x')\n\n\n"
        "def test_uses(fx):\n    pass\n",
        encoding="utf-8",
    )
    result = _run(mini_repo, tmp_path)
    (detail,) = result.failures.values()
    assert not failed_for_right_reason(detail, PYTEST)


def test_run_tests_marks_teardown_errors(mini_repo, tmp_path):
    (mini_repo / "tests" / "test_td.py").write_text(
        "import pytest\n\n\n@pytest.fixture\ndef fx():\n    yield\n    raise AttributeError('x')\n\n\n"
        "def test_uses(fx):\n    pass\n",
        encoding="utf-8",
    )
    result = _run(mini_repo, tmp_path)
    (detail,) = result.failures.values()
    assert detail.startswith("TeardownError")
    assert not failed_for_right_reason(detail, PYTEST)


def test_protected_test_and_testing_directories(mini_repo):
    base = workspace.head(mini_repo)
    for d in ("test", "testing", "pkg/test"):
        (mini_repo / d).mkdir(parents=True)
        (mini_repo / d / "helper.py").write_text("y = 1\n", encoding="utf-8")
    (mini_repo / "contest").mkdir()
    (mini_repo / "contest" / "helper.py").write_text("y = 1\n", encoding="utf-8")
    joined = "\n".join(protected_violations(mini_repo, base, PYTEST))
    for name in ("test/helper.py", "testing/helper.py", "pkg/test/helper.py"):
        assert f"protected file changed: {name}" in joined
    assert "contest" not in joined


@pytest.mark.parametrize(
    "detail, expected",
    [
        ("AttributeError: module 'calc' has no attribute 'mul'", True),
        ("ImportError: cannot import name 'mul' from 'calc'", True),
        ("ModuleNotFoundError: No module named 'newmod'", True),
        ("NameError: name 'mul' is not defined", True),
        ("NotImplementedError: ", True),
        ("AssertionError: assert 1 == 2", True),
        ("Failed: DID NOT RAISE <class 'ValueError'>", True),
        ("TypeError: search() got an unexpected keyword argument 'limit'", True),
        ("TypeError: mul() takes 2 positional arguments but 3 were given", True),
        ("TypeError: mul() missing 1 required positional argument: 'b'", True),
        ("TypeError: 'MemoryStorage' object is not callable", False),
        ("TypeError: unsupported operand type(s) for +: 'int' and 'str'", False),
        ("KeyError: 'x'", False),
        ("ValueError: invalid literal for int() with base 10: 'x'", False),
        ("Failed: custom message", False),
        ("SetupError: failed on setup with \"AttributeError: 'x'\"", False),
        ("TeardownError: failed on teardown with \"AttributeError: 'x'\"", False),
        ("", False),
    ],
)
def test_failed_for_right_reason(detail, expected):
    assert failed_for_right_reason(detail, PYTEST) is expected


# --- v2: profile-driven verifier ------------------------------------------------------------

FIXTURES = Path(__file__).parent / "fixtures" / "junit"
JEST = BUILTIN["node-jest"]
JAVA = BUILTIN["java-maven"]


def _fake_profile(*cmd: str, **update):
    return PYTEST.model_copy(update={"test_cmd": list(cmd), "test_env": {}, **update})


def test_parse_jest_junit():
    passed, failed, failures = parse_junit_files([FIXTURES / "jest.xml"])
    assert passed == {"Cart adds an item::Cart adds an item"}
    assert failed == {"Cart totals the prices::Cart totals the prices"}
    assert failures["Cart totals the prices::Cart totals the prices"] == (
        "Error: expect(received).toBe(expected) // Object.is equality"
    )


def test_parse_vitest_junit():
    passed, failed, failures = parse_junit_files([FIXTURES / "vitest.xml"])
    assert passed == {"src/cart.test.ts::Cart > adds an item"}
    assert failed == {"src/cart.test.ts::Cart > totals the prices"}
    assert failures["src/cart.test.ts::Cart > totals the prices"] == (
        "AssertionError: expected 4 to be 3 // Object.is equality"
    )


def test_parse_surefire_dir_merges_files(tmp_path):
    shutil.copy(FIXTURES / "surefire" / "TEST-com.example.CalcTest.xml", tmp_path)
    (tmp_path / "TEST-com.example.CartTest.xml").write_text(
        '<testsuite name="com.example.CartTest" tests="2" failures="1">'
        '<testcase name="addsItem" classname="com.example.CartTest"/>'
        '<testcase name="totals" classname="com.example.CartTest"><error message="boom" type="java.lang.IllegalStateException"/></testcase>'
        "</testsuite>",
        encoding="utf-8",
    )
    passed, failed, failures = parse_junit_files(sorted(tmp_path.glob("TEST-*.xml")))
    assert passed == {"com.example.CalcTest::addsTwoNumbers", "com.example.CartTest::addsItem"}
    assert failed == {"com.example.CalcTest::multipliesTwoNumbers", "com.example.CartTest::totals"}
    assert failures["com.example.CalcTest::multipliesTwoNumbers"] == (
        "org.opentest4j.AssertionFailedError: expected: <6> but was: <5>"
    )
    assert failures["com.example.CartTest::totals"] == "java.lang.IllegalStateException: boom"


def test_parse_gotestsum():
    passed, failed, failures = parse_junit_files([FIXTURES / "gotestsum.xml"])
    assert passed == {"example.com/calc::TestAdd"}
    assert failed == {"example.com/calc::TestMul"}
    assert "expected 6, got 5" in failures["example.com/calc::TestMul"]  # message is just "Failed"


def test_parse_dotnet():
    passed, failed, failures = parse_junit_files([FIXTURES / "dotnet.xml"])
    assert passed == {"Calc.Tests.CalcTests::Add_ReturnsSum"}
    assert failed == {"Calc.Tests.CalcTests::Mul_ReturnsProduct"}
    assert failures["Calc.Tests.CalcTests::Mul_ReturnsProduct"] == (
        "Xunit.Sdk.EqualException: Assert.Equal() Failure: Values differ"
    )


def test_parse_nextest():
    passed, failed, failures = parse_junit_files([FIXTURES / "nextest.xml"])
    assert passed == {"calc::tests::add_works"}
    assert failed == {"calc::tests::mul_works"}
    assert failures["calc::tests::mul_works"].startswith("test failure: assertion `left == right` failed")


def test_parse_rspec():
    passed, failed, failures = parse_junit_files([FIXTURES / "rspec.xml"])
    assert passed == {"spec.calc_spec::Calc adds two numbers"}
    assert failed == {"spec.calc_spec::Calc multiplies two numbers"}
    assert failures["spec.calc_spec::Calc multiplies two numbers"].startswith(
        "RSpec::Expectations::ExpectationNotMetError: expected: 6"
    )


def test_parse_testcase_without_classname_uses_file_then_suite_name(tmp_path):
    xml = tmp_path / "r.xml"
    xml.write_text(
        '<testsuites><testsuite name="suiteA"><testcase name="one" file="a.rb"/>'
        '<testcase name="two"/><testsuite name="inner"><testcase name="three"/></testsuite></testsuite></testsuites>',
        encoding="utf-8",
    )
    passed, failed, _ = parse_junit_files([xml])
    assert passed == {"a.rb::one", "suiteA::two", "inner::three"}
    assert failed == set()


def test_parse_failed_wins_over_passed_for_same_id(tmp_path):
    a, b = tmp_path / "a.xml", tmp_path / "b.xml"
    a.write_text('<testsuite><testcase classname="C" name="t"/></testsuite>', encoding="utf-8")
    b.write_text('<testsuite><testcase classname="C" name="t"><failure message="no"/></testcase></testsuite>',
                 encoding="utf-8")
    passed, failed, _ = parse_junit_files([a, b])
    assert passed == set() and failed == {"C::t"}


_FAKE_RUNNER = (
    "import os, sys\n"
    "path = os.environ['FAKE_JUNIT']\n"
    "assert sys.argv[1] == path, (sys.argv, path)\n"
    "open(path, 'w').write('<testsuite><testcase classname=\"C\" name=\"ok\"/>"
    "<testcase classname=\"C\" name=\"bad\"><failure message=\"AssertionError: x\"/></testcase></testsuite>')\n"
    "raise SystemExit(1)\n"
)


def test_run_tests_uses_profile_cmd_and_env(tmp_path):
    script = tmp_path / "fake runner.py"
    script.write_text(_FAKE_RUNNER, encoding="utf-8")
    profile = _fake_profile("{python}", str(script), "{junit}", test_env={"FAKE_JUNIT": "{junit}"})
    result = run_tests(tmp_path, profile, tmp_path / "out dir" / "junit.xml", 60)
    assert not result.crashed
    assert result.passed == {"C::ok"} and result.failed == {"C::bad"}
    assert result.ids == {"C::ok", "C::bad"}
    assert result.failures["C::bad"] == "AssertionError: x"


def test_run_tests_resolves_argv0_with_which(tmp_path, monkeypatch):
    seen = {}

    def fake_which(cmd, *args, **kwargs):
        seen.setdefault("which", []).append(cmd)
        return "C:/fake/bin/npx.CMD"

    def fake_run(cmd, env, timeout, cwd=None):
        seen["cmd"], seen["cwd"] = cmd, cwd
        return ProcessOutcome(0, "", False)

    monkeypatch.setattr(shutil, "which", fake_which)
    monkeypatch.setattr(verifier, "run_with_timeout", fake_run)
    result = run_tests(tmp_path, JEST, tmp_path / "junit.xml", 60)
    assert seen["cmd"][0] == "C:/fake/bin/npx.CMD"
    assert seen["cmd"][1:3] == ["jest", "--ci"]
    assert seen["cwd"] == tmp_path
    assert result.crashed  # no report was written


def test_run_tests_resolves_relative_argv0_against_repo(tmp_path, monkeypatch):
    seen = {}

    def fake_which(cmd, *args, **kwargs):
        seen["which"] = cmd
        return cmd

    monkeypatch.setattr(shutil, "which", fake_which)
    monkeypatch.setattr(verifier, "run_with_timeout", lambda cmd, **kw: seen.update(cmd=cmd)
                        or ProcessOutcome(0, "", False))
    run_tests(tmp_path, _fake_profile("./bin/tool", "test"), tmp_path / "junit.xml", 60)
    assert Path(seen["which"]) == tmp_path / "bin" / "tool"
    assert Path(seen["cmd"][0]) == tmp_path / "bin" / "tool"


@pytest.mark.skipif(sys.platform != "win32", reason="gradlew.bat is the Windows wrapper")
def test_run_tests_finds_gradlew_bat_in_repo_on_windows(tmp_path, monkeypatch):
    (tmp_path / "gradlew.bat").write_text("@exit /b 0\r\n", encoding="utf-8")
    seen = {}
    monkeypatch.setattr(verifier, "run_with_timeout", lambda cmd, **kw: seen.update(cmd=cmd)
                        or ProcessOutcome(0, "", False))
    run_tests(tmp_path, BUILTIN["java-gradle"], tmp_path / "junit.xml", 60)  # tokens: gradlew.bat cleanTest test
    assert Path(seen["cmd"][0]) == tmp_path / "gradlew.bat"


def test_run_tests_unresolvable_argv0_falls_back_to_raw_token(tmp_path):
    result = run_tests(tmp_path, _fake_profile("definitely-not-a-real-command-xyz"), tmp_path / "j.xml", 60)
    assert result.crashed and "definitely-not-a-real-command-xyz" in result.output


def test_run_tests_timeout_kills_grandchild_and_returns_crashed(tmp_path):
    # a shim (npx, mvn, gradlew.bat) whose child keeps the pipes open must not hang past the timeout
    script = tmp_path / "shim.py"
    script.write_text(
        "import subprocess, sys, time\n"
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "print('started', flush=True)\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )
    profile = _fake_profile("{python}", str(script))
    start = time.monotonic()
    result = run_tests(tmp_path, profile, tmp_path / "junit.xml", 3)
    assert time.monotonic() - start < 20
    assert result.crashed and not result.all_green
    assert "[verifier] test command timed out after 3s" in result.output
    assert "started" in result.output


def test_run_tests_child_env_strips_api_keys(tmp_path, monkeypatch):
    monkeypatch.setenv("SOME_API_KEY", "secret-value")
    script = tmp_path / "env_check.py"
    script.write_text(
        "import os\nprint('KEY=' + os.environ.get('SOME_API_KEY', 'absent'))\nraise SystemExit(2)\n",
        encoding="utf-8",
    )
    result = run_tests(tmp_path, _fake_profile("{python}", str(script)), tmp_path / "junit.xml", 60)
    assert "KEY=absent" in result.output


def test_empty_exit_code_is_empty_not_crash(tmp_path):
    profile = _fake_profile("{python}", "-c", "raise SystemExit(5)", empty_exit_codes=[5])
    result = run_tests(tmp_path, profile, tmp_path / "junit.xml", 60)
    assert result.empty and not result.crashed
    assert result.ids == set()


def test_unknown_exit_code_is_crash(tmp_path):
    profile = _fake_profile("{python}", "-c", "raise SystemExit(2)", empty_exit_codes=[5])
    result = run_tests(tmp_path, profile, tmp_path / "junit.xml", 60)
    assert result.crashed and not result.empty
    assert not result.all_green


def test_failing_exit_with_no_failures_in_report_is_crash(tmp_path):
    script = tmp_path / "r.py"
    script.write_text(
        "import sys\nopen(sys.argv[1], 'w').write('<testsuite><testcase classname=\"C\" name=\"ok\"/></testsuite>')\n"
        "raise SystemExit(1)\n", encoding="utf-8")
    result = run_tests(tmp_path, _fake_profile("{python}", str(script), "{junit}"), tmp_path / "j.xml", 60)
    assert result.crashed


def test_zero_testcases_report_is_empty(tmp_path):
    script = tmp_path / "r.py"
    script.write_text("import sys\nopen(sys.argv[1], 'w').write('<testsuites></testsuites>')\n", encoding="utf-8")
    result = run_tests(tmp_path, _fake_profile("{python}", str(script), "{junit}"), tmp_path / "j.xml", 60)
    assert result.empty and not result.crashed


def test_junit_glob_stale_files_deleted(tmp_path):
    reports = tmp_path / "target" / "surefire-reports"
    reports.mkdir(parents=True)
    (reports / "TEST-stale.xml").write_text(
        '<testsuite><testcase classname="Old" name="stale"/></testsuite>', encoding="utf-8")
    script = tmp_path / "r.py"
    script.write_text(
        "import pathlib\np = pathlib.Path('target/surefire-reports/TEST-new.xml')\n"
        "p.write_text('<testsuite><testcase classname=\"New\" name=\"fresh\"/></testsuite>')\n", encoding="utf-8")
    profile = _fake_profile("{python}", str(script), junit_glob="target/surefire-reports/TEST-*.xml")
    result = run_tests(tmp_path, profile, tmp_path / "unused.xml", 60)
    assert result.passed == {"New::fresh"}
    assert not (reports / "TEST-stale.xml").exists()


def test_junit_glob_without_report_is_crash(tmp_path):
    profile = _fake_profile("{python}", "-c", "pass", junit_glob="target/surefire-reports/TEST-*.xml")
    assert run_tests(tmp_path, profile, tmp_path / "unused.xml", 60).crashed


def test_green_except_known_failing():
    result = TestResult(passed={"a"}, failed={"b", "c"}, crashed=False, output="")
    assert result.green_except({"b", "c", "d"})
    assert not result.green_except({"b"})
    assert not TestResult(set(), set(), True, "").green_except(set())


def test_protected_violations_node_profile(mini_repo):
    base = workspace.head(mini_repo)
    (mini_repo / "src").mkdir()
    (mini_repo / "src" / "a.test.ts").write_text("it('x', () => {});\n", encoding="utf-8")
    (mini_repo / "jest.config.js").write_text("module.exports = {};\n", encoding="utf-8")
    (mini_repo / "node_modules" / "x").mkdir(parents=True)
    (mini_repo / "node_modules" / "x" / "x.js").write_text("module.exports = 1;\n", encoding="utf-8")
    (mini_repo / "src" / "a.ts").write_text("export const a = 1;\n", encoding="utf-8")
    joined = "\n".join(protected_violations(mini_repo, base, JEST))
    assert "protected file changed: src/a.test.ts" in joined
    assert "protected file changed: jest.config.js" in joined
    assert "node_modules" not in joined
    assert "src/a.ts" not in joined


def test_pyproject_pytest_table_only_checked_for_python_profile(mini_repo):
    (mini_repo / "pyproject.toml").write_text("[tool.other]\nx = 1\n", encoding="utf-8")
    workspace.commit_all(mini_repo, "pyproject")
    base = workspace.head(mini_repo)
    (mini_repo / "pyproject.toml").write_text(
        "[tool.other]\nx = 1\n[tool.pytest.ini_options]\naddopts = '-x'\n", encoding="utf-8")
    assert any("pyproject.toml" in v for v in protected_violations(mini_repo, base, PYTEST))
    assert protected_violations(mini_repo, base, JEST) == []


def test_skip_markers_jest(mini_repo):
    base = workspace.head(mini_repo)
    (mini_repo / "cart.test.ts").write_text(
        "it.skip('a', () => {});\nxit('b', () => {});\nit('c', () => {});\n", encoding="utf-8")
    found = added_skip_markers(mini_repo, base, JEST)
    assert len(found) == 2
    assert any("it.skip(" in f for f in found) and any("xit(" in f for f in found)
    assert added_skip_markers(mini_repo, base, PYTEST) == []  # a pytest repo does not care about it.skip


@pytest.mark.parametrize(
    "detail, profile, expected",
    [
        ("TypeError: x is not a function", JEST, True),
        ("ReferenceError: setup is not defined", JEST, True),  # left to the regex (may be a broken beforeEach)
        ("Error: Cannot find module './pluck' from 'src/pluck.test.ts'", JEST, True),
        ("SyntaxError: Unexpected token ')'", JEST, False),
        ("TypeError: Cannot read properties of undefined (reading 'x')", JEST, False),
        ("org.opentest4j.AssertionFailedError: expected: <6> but was: <5>", JAVA, True),
        ("java.lang.NullPointerException", JAVA, False),
        ("AttributeError: x", JEST, False),  # python names mean nothing to a jest profile
        ("", JEST, False),
    ],
)
def test_right_reason_per_profile(detail, profile, expected):
    assert failed_for_right_reason(detail, profile) is expected


JAVAC_NEW = (
    "[ERROR] COMPILATION ERROR :\n"
    "[ERROR] /w/src/test/java/com/x/FactoryCartTest.java:[12,9] cannot find symbol\n"
    "[ERROR]   symbol:   method pluck(java.util.List<java.lang.String>)\n"
    "[ERROR]   location: class com.x.Cart\n"
)
JAVAC_OLD = JAVAC_NEW.replace("FactoryCartTest.java", "Cart.java")


def test_compile_crash_right_reason_only_new_files():
    assert compile_crash_right_reason(JAVAC_NEW, ["src/test/java/com/x/FactoryCartTest.java"], JAVA)
    assert not compile_crash_right_reason(JAVAC_OLD, ["src/test/java/com/x/FactoryCartTest.java"], JAVA)
    assert not compile_crash_right_reason("BUILD FAILURE\nsomething else\n", ["FactoryCartTest.java"], JAVA)
    mixed = JAVAC_NEW + JAVAC_OLD
    assert not compile_crash_right_reason(mixed, ["FactoryCartTest.java"], JAVA)
    assert not compile_crash_right_reason(JAVAC_NEW, ["FactoryCartTest.java"], PYTEST)  # no compile_error regexes


def test_compile_crash_basename_is_not_a_substring_match():
    out = "[ERROR] /w/src/main/java/OldFactoryCartTest.java:[1,1] cannot find symbol\n"
    assert not compile_crash_right_reason(out, ["FactoryCartTest.java"], JAVA)


def test_compile_crash_jest_suite_failed_to_run_names_non_new_file():
    new_suite = (
        "FAIL src/factory_cart.test.ts\n"
        "  \u25cf Test suite failed to run\n\n"
        "    src/factory_cart.test.ts:3:10 - error TS2305: Module './cart' has no exported member 'pluck'.\n"
    )
    other_suite = (
        "FAIL src/other.test.ts\n"
        "  \u25cf Test suite failed to run\n\n"
        "    Cannot find module './gone' from 'src/other.test.ts'\n"
    )
    new_files = ["src/factory_cart.test.ts"]
    assert compile_crash_right_reason(new_suite, new_files, JEST)
    assert not compile_crash_right_reason(other_suite, new_files, JEST)
    assert not compile_crash_right_reason(new_suite + "\n" + other_suite, new_files, JEST)


def test_compile_crash_windows_paths_use_basenames():
    out = "[ERROR] C:\\w\\src\\test\\java\\FactoryCartTest.java:[1,1] cannot find symbol\n"
    assert compile_crash_right_reason(out, ["src\\test\\java\\FactoryCartTest.java"], JAVA)


def test_missing_symbols_tsc_and_javac():
    tsc = (
        "src/factory_cart.test.ts:3:10 - error TS2305: Module '\"./cart\"' has no exported member 'pluck'.\n"
        "src/factory_cart.test.ts:9:14 - error TS2339: Property 'total' does not exist on type 'Cart'.\n"
        "src/factory_cart.test.ts:12:3 - error TS2304: Cannot find name 'Basket'.\n"
    )
    assert missing_symbols(tsc, JEST) == ["pluck", "total", "Basket"]
    assert missing_symbols(JAVAC_NEW, JAVA) == ["pluck"]
    both = JAVAC_NEW + "[ERROR]   symbol:   class Basket\n" + JAVAC_NEW
    assert missing_symbols(both, JAVA) == ["pluck", "Basket"]  # deduplicated, in order
    assert missing_symbols("all fine", JAVA) == []
    assert missing_symbols(tsc, PYTEST) == []


def test_missing_symbols_go_csharp_rust():
    assert missing_symbols("./factory_x_test.go:10:5: undefined: Pluck\n", BUILTIN["go"]) == ["Pluck"]
    assert missing_symbols("error CS0103: The name 'Pluck' does not exist in the current context",
                           BUILTIN["dotnet"]) == ["Pluck"]
    assert missing_symbols("error[E0425]: cannot find function `pluck` in this scope",
                           BUILTIN["rust-cargo"]) == ["pluck"]


def test_is_build_artifact_default_is_python():
    assert is_build_artifact("a/__pycache__/x.pyc")
    assert not is_build_artifact("node_modules/x.js")  # no profile: python rules only


def test_parse_jest_ts_suite_error_is_clean_and_right_reason():
    # Real jest-junit output: a TS compile error in a new test file is reported twice under one id,
    # once as plain text and once JSON-quoted with ANSI colour codes.
    passed, failed, failures = parse_junit_files([FIXTURES / "jest-ts-suite-error.xml"])
    test_id = "Test suite failed to run::tests\\factory_shipping.test.ts"
    assert failed == {test_id} and not passed
    detail = failures[test_id]
    assert "\x1b" not in detail and "\\u001b" not in detail
    assert "has no exported member 'calculateShipping'" in detail
    assert failed_for_right_reason(detail, BUILTIN["node-jest"])


@pytest.mark.parametrize("detail, ok", [
    ("Test suite failed to run\ntests/a.test.ts:1:10 - error TS2305: Module '\"../src\"' has no exported member 'foo'.", True),
    ("Test suite failed to run\ntests/a.test.ts:3:5 - error TS2304: Cannot find name 'foo'.", True),
    ("Test suite failed to run\ntests/a.test.ts:3:5 - error TS2724: '\"../src\"' has no exported member named 'fo'.", True),
    ("Test suite failed to run\ntests/a.test.ts:3:5 - error TS1005: ';' expected.", False),
    ("Test suite failed to run\ntests/a.test.ts:3:5 - error TS2322: Type 'string' is not assignable to type 'number'.", False),
])
def test_node_jest_right_reason_ts_compile_errors(detail, ok):
    assert failed_for_right_reason(detail, BUILTIN["node-jest"]) is ok


def test_run_tests_jest_suite_error_is_a_crash(tmp_path, monkeypatch):
    # jest-junit turns a suite that does not compile into a fake testcase; that is a build failure,
    # not a failed test with an id of its own.
    console = "FAIL tests/factory_shipping.test.ts\n  \u25cf Test suite failed to run\n"

    def fake_run(cmd, env, timeout, cwd=None):
        shutil.copy(FIXTURES / "jest-ts-suite-error.xml", env["JEST_JUNIT_OUTPUT_FILE"])
        return ProcessOutcome(1, console, False)

    monkeypatch.setattr(verifier, "run_with_timeout", fake_run)
    result = run_tests(tmp_path, JEST, tmp_path / "junit.xml", 60)
    assert result.crashed and not result.all_green
    assert result.failed == {"Test suite failed to run::tests\\factory_shipping.test.ts"}
    assert "has no exported member 'calculateShipping'" in next(iter(result.failures.values()))
    assert "Test suite failed to run" in result.output


def test_run_tests_jest_real_failures_are_not_a_crash(tmp_path, monkeypatch):
    def fake_run(cmd, env, timeout, cwd=None):
        shutil.copy(FIXTURES / "jest.xml", env["JEST_JUNIT_OUTPUT_FILE"])
        return ProcessOutcome(1, "", False)

    monkeypatch.setattr(verifier, "run_with_timeout", fake_run)
    result = run_tests(tmp_path, JEST, tmp_path / "junit.xml", 60)
    assert not result.crashed and result.failed


def test_compile_crash_right_reason_on_ansi_coloured_output():
    # jest prints colour codes when it thinks it has a terminal; they sit between the words
    coloured = (
        "\x1b[0m\x1b[7m\x1b[1m\x1b[31m FAIL \x1b[39m\x1b[22m\x1b[27m\x1b[0m \x1b[2mtests/\x1b[22m"
        "\x1b[1mfactory_shipping.test.ts\x1b[22m\n"
        "  \x1b[1m\x1b[31m\u25cf Test suite failed to run\x1b[39m\x1b[22m\n\n"
        "    \x1b[96mtests/factory_shipping.test.ts\x1b[0m:\x1b[93m1\x1b[0m - \x1b[91merror\x1b[0m"
        "\x1b[90m TS2305: \x1b[0mModule has no exported member 'calculateShipping'.\n"
    )
    assert compile_crash_right_reason(coloured, ["tests/factory_shipping.test.ts"], JEST)
    assert not compile_crash_right_reason(coloured, ["tests/other.test.ts"], JEST)


# ---- run_build (the end-of-run build check) ----

def _fake_run(monkeypatch, outcome=None, error=None):
    seen = {}

    def fake(cmd, env, timeout, cwd=None):
        seen.update(cmd=cmd, env=env, timeout=timeout, cwd=cwd)
        if error:
            raise error
        return outcome

    monkeypatch.setattr(verifier, "run_with_timeout", fake)
    return seen


def test_run_build_passed_uses_the_scrubbed_env_the_timeout_and_the_repo(tmp_path, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "secret-value")
    monkeypatch.setenv("GH_TOKEN", "tok")
    seen = _fake_run(monkeypatch, ProcessOutcome(0, "compiled ok\n", False))
    result = verifier.run_build(tmp_path, BUILTIN["python-pytest"], 77)
    assert result.status == "passed" and result.tail == "compiled ok"
    assert result.cmd[1:4] == ["-m", "compileall", "-q"]
    assert seen["cwd"] == tmp_path and seen["timeout"] == 77
    assert "GROQ_API_KEY" not in seen["env"] and "GH_TOKEN" not in seen["env"]  # repo code never sees secrets


def test_run_build_failed_keeps_only_the_cleaned_tail(tmp_path, monkeypatch):
    noise = "x" * 4000 + "\x1b[31merror TS2304: Cannot find name 'foo'\x1b[0m\n"
    _fake_run(monkeypatch, ProcessOutcome(2, noise, False))
    result = verifier.run_build(tmp_path, BUILTIN["python-pytest"], 5)
    assert result.status == "failed" and len(result.tail) <= 1500
    assert result.tail.endswith("error TS2304: Cannot find name 'foo'") and "\x1b" not in result.tail


def test_run_build_timeout_is_a_failed_build(tmp_path, monkeypatch):
    _fake_run(monkeypatch, ProcessOutcome(None, "still compiling", True))
    result = verifier.run_build(tmp_path, BUILTIN["python-pytest"], 9)
    assert result.status == "failed" and "still compiling" in result.tail and "timed out after 9s" in result.tail


def test_run_build_command_that_cannot_start_is_a_failed_build(tmp_path, monkeypatch):
    (tmp_path / "package.json").write_text('{"scripts": {"build": "x"}}', encoding="utf-8")
    _fake_run(monkeypatch, error=FileNotFoundError("npm"))
    result = verifier.run_build(tmp_path, BUILTIN["node-jest"], 5)
    assert result.status == "failed" and result.cmd == ["npm", "run", "build"] and "cannot run" in result.tail


def test_run_build_without_a_build_command_is_not_checked(tmp_path, monkeypatch):
    seen = _fake_run(monkeypatch, ProcessOutcome(0, "", False))
    result = verifier.run_build(tmp_path, BUILTIN["go"], 5)
    assert result == verifier.BuildResult("not_checked", [], "no build command found in the repository")
    assert seen == {}


def test_run_build_redacts_credentials_in_the_output(tmp_path, monkeypatch):
    _fake_run(monkeypatch, ProcessOutcome(1, "fatal: https://bob:s3cret@github.com/a/b.git denied", False))
    assert "s3cret" not in verifier.run_build(tmp_path, BUILTIN["python-pytest"], 5).tail


def test_run_build_really_compiles_a_python_repo(mini_repo):
    result = verifier.run_build(mini_repo, BUILTIN["python-pytest"], 120)
    assert result.status == "passed"
    (mini_repo / "broken.py").write_text("def oops(:\n", encoding="utf-8")
    broken = verifier.run_build(mini_repo, BUILTIN["python-pytest"], 120)
    assert broken.status == "failed" and "broken.py" in broken.tail


def test_destructive_test_build_and_lint_commands_never_start(mini_repo, tmp_path):
    marker = tmp_path / "ran.txt"
    cmd = [sys.executable, "-c", f"open({str(marker)!r}, 'w')", "prisma", "migrate", "reset"]
    result = run_tests(mini_repo, with_test_cmd(PYTEST, cmd), tmp_path / "junit.xml")
    assert result.crashed and "destructive-operation guard refused" in result.output
    ok, out = run_lint(mini_repo, cmd)
    assert not ok and "destructive-operation guard refused" in out
    assert not marker.exists()


# ---- check_builds (the build check at the start, on the original code) ----


def _with_builds(*cmds: list[str]):
    return BUILTIN["python-pytest"].model_copy(update={"build_cmds": list(cmds)})


def _py(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def test_check_builds_keeps_the_commands_that_build(mini_repo):
    ok, bad = _py("pass"), _py("raise SystemExit(3)")
    assert verifier.check_builds(mini_repo, _with_builds(ok, bad), 30) == ([ok], "")


def test_check_builds_says_why_when_every_build_fails(mini_repo):
    bad = _py("raise SystemExit(1)")
    cmds, note = verifier.check_builds(mini_repo, _with_builds(bad), 30)
    assert cmds == [] and note.startswith("the build already fails on the original code: ")


def test_check_builds_without_a_build_command(tmp_path):
    assert verifier.check_builds(tmp_path, BUILTIN["go"], 30) == ([], "no build command found in the repository")


def test_check_builds_leaves_the_working_tree_as_it_was(mini_repo):
    (mini_repo / ".gitignore").write_text("dist/\n", encoding="utf-8")
    subprocess.run(["git", "add", ".gitignore"], cwd=mini_repo, check=True)
    subprocess.run(["git", "commit", "-q", "--no-verify", "-m", "ignore"], cwd=mini_repo, check=True)
    (mini_repo / "notes.txt").write_text("mine\n", encoding="utf-8")  # untracked before the build: kept
    messy = _py(
        "import pathlib; p = pathlib.Path; p('out').mkdir(); p('out/bundle.js').write_text('x');"
        "p('dist').mkdir(); p('dist/app.js').write_text('x'); p('calc.py').write_text('changed');"
        "p('notes.txt').write_text('mine\\n')"
    )
    assert verifier.check_builds(mini_repo, _with_builds(messy), 30)[0] == [messy]
    status = subprocess.run(["git", "status", "--porcelain"], cwd=mini_repo, capture_output=True, text=True,
                            check=True).stdout
    assert status.split() == ["??", "notes.txt"]  # new output gone, calc.py restored, the operator's file kept
    assert (mini_repo / "dist" / "app.js").exists()  # ignored output stays: nothing commits it


NODE_ASSERT_FAILURE = """<testsuites><testcase name="AC1: npmrc" classname="test" file="/r/client/test/a.test.js">
<failure type="testCodeFailure" message="npmrc must contain the registry line">
[Error [ERR_TEST_FAILURE]: npmrc must contain the registry line] {
  code: 'ERR_TEST_FAILURE',
  failureType: 'testCodeFailure',
  cause: AssertionError [ERR_ASSERTION]: npmrc must contain the registry line
      at TestContext.&lt;anonymous&gt; (file:///r/client/test/a.test.js:19:127)
}
</failure></testcase>
<testcase name="AC2: broken" classname="test" file="/r/client/test/a.test.js">
<failure type="testCodeFailure" message="require is not defined in ES module scope">
[Error [ERR_TEST_FAILURE]: require is not defined in ES module scope] {
  failureType: 'testCodeFailure',
  cause: ReferenceError: require is not defined in ES module scope
}
</failure></testcase></testsuites>"""


def test_node_test_failures_carry_the_thrown_errors_type(tmp_path):
    # run 20261211-222201: a custom assertion message names no type, so correct tests were rejected 6 times
    report = tmp_path / "r.xml"
    report.write_text(NODE_ASSERT_FAILURE, encoding="utf-8")
    _, _, failures = parse_junit_files([report])
    assert failures["test::AC1: npmrc"] == "AssertionError: npmrc must contain the registry line"
    assert failures["test::AC2: broken"] == "ReferenceError: require is not defined in ES module scope"
    node = BUILTIN["node-jest"]
    assert failed_for_right_reason(failures["test::AC1: npmrc"], node)


def _node_bin():
    import os
    import shutil
    found = shutil.which("node")
    if found:
        return found
    mise = Path(os.path.expanduser("~/.local/share/mise/installs/node"))
    return next((str(p) for p in sorted(mise.glob("*/bin/node"), reverse=True)), None) if mise.is_dir() else None


def test_a_node_test_file_that_fails_to_load_gets_its_error(tmp_path, monkeypatch):
    import os

    from factory.verifier import _explain_node_load_failures
    node = _node_bin()
    if node is None:
        pytest.skip("node is not installed")
    monkeypatch.setenv("PATH", f"{Path(node).parent}{os.pathsep}{os.environ.get('PATH', '')}")
    (tmp_path / "test").mkdir()
    (tmp_path / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (tmp_path / "test" / "a.test.js").write_text(
        'import { x } from "../src/missing.js";\nimport { test } from "node:test";\ntest("a", () => {});\n',
        encoding="utf-8")
    failures = {"test::test/a.test.js": "testCodeFailure: test failed", "test::other": "AssertionError: x"}
    _explain_node_load_failures(tmp_path, failures)
    assert failures["test::test/a.test.js"].startswith("testCodeFailure: test failed\nError [ERR_MODULE_NOT_FOUND]")
    assert "Cannot find module" in failures["test::test/a.test.js"]
    assert failures["test::other"] == "AssertionError: x"


def test_a_failed_build_keeps_its_error_line_before_a_long_stack_trace():
    # run 20261212-001927: the tail of a Vite failure was all stack frames, so the Coder never saw the error
    from factory.verifier import BUILD_TAIL_CHARS, _build_failure_text
    frames = "\n".join(f"    at async step{i} (file:///repo/client/node_modules/vite/dist/node/chunks/node.js:{i}:19)"
                       for i in range(80))
    output = ("vite v8.3.3 building client environment for production...\ntransforming...\n"
              + "\n".join(f"line {i} of progress output" for i in range(100))
              + '\nerror during build:\n[vite]: Rolldown failed to resolve import "recharts" from '
              '"src/components/Shared/TaskStatusPieChart.jsx".\n' + frames + "\n}\n" + "\n".join(
                  f"  more output {i}" for i in range(60)) + "\n  errors: [Getter/Setter]\n}")
    shown = _build_failure_text(output)
    assert 'failed to resolve import "recharts"' in shown and "errors: [Getter/Setter]" in shown
    assert "    at async" not in shown and len(shown) <= BUILD_TAIL_CHARS
    short = "src/App.jsx: Unexpected token (3:4)\nerror during build"
    assert _build_failure_text(short) == short


# ---- new_test_type_errors (type-check the new test files as soon as they are written) ----

def test_typecheck_commands_keeps_only_the_type_check_commands(tmp_path):
    profile = BUILTIN["pnpm-vitest"].model_copy(update={"build_cmds": [
        ["pnpm", "run", "typecheck"], ["pnpm", "run", "build"], ["node_modules/.bin/tsc", "--noEmit"]]})
    assert verifier.typecheck_commands(profile, tmp_path) == [["pnpm", "run", "typecheck"],
                                                             ["node_modules/.bin/tsc", "--noEmit"]]


def test_new_test_type_errors_reports_the_new_files_setup_errors(tmp_path, monkeypatch):
    _git_init(tmp_path)
    out = ("web:typecheck: src/factory_x_holdout.test.ts(1,4): error TS2591: Cannot find name 'node:fs'.\n"
           "web:typecheck: src/factory_x.test.ts(2,1): error TS2305: Module '\"./x\"' has no exported member 'y'.\n")
    seen = _fake_run(monkeypatch, ProcessOutcome(2, out, False))
    profile = BUILTIN["pnpm-vitest"].model_copy(update={"build_cmds": [["pnpm", "run", "typecheck"]]})
    found = verifier.new_test_type_errors(tmp_path, profile, ["web/src/factory_x_holdout.test.ts",
                                                           "web/src/factory_x.test.ts"], 42)
    assert found == ["src/factory_x_holdout.test.ts(1,4): error TS2591: Cannot find name 'node:fs'."]
    assert seen["timeout"] == 42 and seen["cwd"] == tmp_path


def test_new_test_type_errors_never_blocks(tmp_path, monkeypatch):
    profile = BUILTIN["pnpm-vitest"].model_copy(update={"build_cmds": [["pnpm", "run", "typecheck"]]})
    _fake_run(monkeypatch, ProcessOutcome(None, "x.test.ts(1,1): error TS2591: Cannot find name 'node:fs'.", True))
    assert verifier.new_test_type_errors(tmp_path, profile, ["x.test.ts"], 5) == []  # timed out
    _fake_run(monkeypatch, error=OSError("no pnpm"))
    assert verifier.new_test_type_errors(tmp_path, profile, ["x.test.ts"], 5) == []
    no_typecheck = profile.model_copy(update={"build_cmds": [["pnpm", "run", "build"]]})
    assert verifier.new_test_type_errors(tmp_path, no_typecheck, ["x.test.ts"], 5) == []


def _git_init(path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(path)], check=True)
