import subprocess
import sys
from pathlib import Path

from factory import workspace
import pytest

from factory.verifier import (
    TestResult,
    failed_for_right_reason,
    is_build_artifact,
    protected_violations,
    run_lint,
    run_tests,
    summarize_failures,
)

PYTEST = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]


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


def test_run_tests_no_tests_collected_is_crashed(mini_repo, tmp_path):
    (mini_repo / "tests" / "test_calc.py").unlink()
    result = _run(mini_repo, tmp_path)
    assert result.crashed
    assert not result.all_green


def test_run_tests_missing_command_is_crashed(mini_repo, tmp_path):
    result = run_tests(mini_repo, ["definitely-not-a-real-command-xyz"], tmp_path / "junit.xml")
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
    result = run_tests(mini_repo, [*PYTEST, "-s"], tmp_path / "junit.xml")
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
    violations = protected_violations(mini_repo, base)
    assert any("tests/test_calc.py" in v for v in violations)


def test_protected_new_test_file_anywhere(mini_repo):
    base = workspace.head(mini_repo)
    (mini_repo / "pkg").mkdir()
    (mini_repo / "pkg" / "test_x.py").write_text("def test_x(): pass\n", encoding="utf-8")
    assert any("pkg/test_x.py" in v for v in protected_violations(mini_repo, base))


def test_protected_other_test_file_shapes(mini_repo):
    base = workspace.head(mini_repo)
    (mini_repo / "x_test.py").write_text("y = 1\n", encoding="utf-8")
    (mini_repo / "pkg").mkdir()
    (mini_repo / "pkg" / "conftest.py").write_text("y = 1\n", encoding="utf-8")
    (mini_repo / "tests" / "helper.py").write_text("y = 1\n", encoding="utf-8")
    (mini_repo / "tox.ini").write_text("[tox]\n", encoding="utf-8")
    (mini_repo / "setup.cfg").write_text("[metadata]\n", encoding="utf-8")
    joined = "\n".join(protected_violations(mini_repo, base))
    for name in ("x_test.py", "pkg/conftest.py", "tests/helper.py", "tox.ini", "setup.cfg"):
        assert name in joined


def test_protected_pytest_ini_change(mini_repo):
    base = workspace.head(mini_repo)
    (mini_repo / "pytest.ini").write_text(
        "[pytest]\npythonpath = .\naddopts = -k nothing\n", encoding="utf-8", newline="\n"
    )
    assert any("pytest.ini" in v for v in protected_violations(mini_repo, base))


def test_protected_rename_of_test_file(mini_repo):
    base = workspace.head(mini_repo)
    (mini_repo / "tests" / "test_calc.py").rename(mini_repo / "calc_extra.py")
    subprocess.run(["git", "add", "-A"], cwd=mini_repo, check=True)
    violations = protected_violations(mini_repo, base)
    assert any("tests/test_calc.py" in v for v in violations)


def test_protected_pyproject_pytest_section(mini_repo):
    pyproject = mini_repo / "pyproject.toml"
    pyproject.write_text("[project]\nname = 'x'\n\n[tool.pytest.ini_options]\nx = 1\n", encoding="utf-8")
    workspace.commit_all(mini_repo, "add pyproject")
    base = workspace.head(mini_repo)
    pyproject.write_text(
        "[project]\nname = 'y'\n\n[tool.pytest.ini_options]\nx = 1\n", encoding="utf-8"
    )
    assert protected_violations(mini_repo, base) == []  # unrelated change is fine
    pyproject.write_text(
        "[project]\nname = 'y'\n\n[tool.pytest.ini_options]\nx = 2\n", encoding="utf-8"
    )
    assert any("pyproject.toml" in v for v in protected_violations(mini_repo, base))


def test_protected_pyproject_new_pytest_section(mini_repo):
    base = workspace.head(mini_repo)
    (mini_repo / "pyproject.toml").write_text(
        "[tool.pytest.ini_options]\naddopts = '-k nothing'\n", encoding="utf-8"
    )
    assert any("pyproject.toml" in v for v in protected_violations(mini_repo, base))


def test_protected_skip_marker(mini_repo):
    base = workspace.head(mini_repo)
    (mini_repo / "calc.py").write_text(
        "import pytest\n\n\n@pytest.mark.skip\ndef add(a, b): return a + b\n", encoding="utf-8"
    )
    assert protected_violations(mini_repo, base)


def test_protected_other_skip_forms(mini_repo):
    base = workspace.head(mini_repo)
    for i, line in enumerate(
        ["@pytest.mark.xfail", "pytest.skip('x')", "@unittest.skip('x')"]
    ):
        (mini_repo / f"m{i}.py").write_text(f"{line}\n", encoding="utf-8")
    assert len(protected_violations(mini_repo, base)) >= 3


def test_protected_removed_skip_marker_is_not_a_violation(mini_repo):
    (mini_repo / "calc.py").write_text(
        "def add(a, b): return a + b  # pytest.mark.skip\n", encoding="utf-8"
    )
    workspace.commit_all(mini_repo, "has marker")
    base = workspace.head(mini_repo)
    (mini_repo / "calc.py").write_text("def add(a, b): return a + b\n", encoding="utf-8")
    assert protected_violations(mini_repo, base) == []


def test_protected_clean_change(mini_repo):
    base = workspace.head(mini_repo)
    (mini_repo / "calc.py").write_text("def add(a, b):\n    return b + a\n", encoding="utf-8")
    assert protected_violations(mini_repo, base) == []


def test_protected_ignores_pycache_and_pyc(mini_repo, tmp_path):
    base = workspace.head(mini_repo)
    result = _run(mini_repo, tmp_path)  # pytest leaves __pycache__ behind (mini_repo has no .gitignore)
    assert result.all_green
    assert any("__pycache__" in p for p in workspace.changed_files(mini_repo, base))
    (mini_repo / "stray.pyc").write_bytes(b"\x00")
    assert protected_violations(mini_repo, base) == []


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
    assert not failed_for_right_reason(detail)


def test_run_tests_marks_teardown_errors(mini_repo, tmp_path):
    (mini_repo / "tests" / "test_td.py").write_text(
        "import pytest\n\n\n@pytest.fixture\ndef fx():\n    yield\n    raise AttributeError('x')\n\n\n"
        "def test_uses(fx):\n    pass\n",
        encoding="utf-8",
    )
    result = _run(mini_repo, tmp_path)
    (detail,) = result.failures.values()
    assert detail.startswith("TeardownError")
    assert not failed_for_right_reason(detail)


def test_protected_test_and_testing_directories(mini_repo):
    base = workspace.head(mini_repo)
    for d in ("test", "testing", "pkg/test"):
        (mini_repo / d).mkdir(parents=True)
        (mini_repo / d / "helper.py").write_text("y = 1\n", encoding="utf-8")
    (mini_repo / "contest").mkdir()
    (mini_repo / "contest" / "helper.py").write_text("y = 1\n", encoding="utf-8")
    joined = "\n".join(protected_violations(mini_repo, base))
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
    assert failed_for_right_reason(detail) is expected
