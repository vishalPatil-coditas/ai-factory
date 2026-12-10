"""The Verifier: the only thing in the factory that decides pass/fail.

It never trusts pytest's console output. Test outcomes come from the junit XML;
a missing or empty junit file, an unexpected exit code, a timeout, or a command
that cannot start all count as `crashed`, which is never green.
"""

import fnmatch
import os
import re
import subprocess
import sys
import tomllib
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from factory.errors import FactoryError
from factory.stacks import get_profile, render_cmd
from factory.workspace import _git, changed_files, diff_text

OUTPUT_TAIL_CHARS = 8000
_OK_EXIT_CODES = {0, 1}  # 0 = all passed, 1 = some tests failed; anything else is a crash

_PROTECTED_BASENAMES = (
    "test_*.py",
    "*_test.py",
    "conftest.py",
    "pytest.ini",
    "tox.ini",
    "setup.cfg",
)
_PROTECTED_DIRS = ("tests", "test", "testing")
_SKIP_PATTERN = re.compile(r"pytest\.mark\.skip|pytest\.mark\.xfail|pytest\.skip\(|@unittest\.skip")


@dataclass
class TestResult:
    """Outcome of one pytest run.

    Test ids are `f"{classname}::{name}"` taken from the junit `<testcase>` element
    (e.g. `tests.test_calc::test_add`); they are stable and unique per test.
    A testcase with `<failure>` or `<error>` is in `failed`; one with only `<skipped>`
    is in neither set.
    """

    __test__ = False  # not a pytest test class, despite the name

    passed: set[str]
    failed: set[str]
    crashed: bool
    output: str
    failures: dict[str, str] = field(default_factory=dict)  # failed test id -> "<ExceptionType>: <message>"

    @property
    def all_green(self) -> bool:
        return not self.crashed and not self.failed


def _child_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.upper().endswith("_API_KEY")}


def _tail(text: str, limit: int = OUTPUT_TAIL_CHARS) -> str:
    return text[-limit:]


def _crash(message: str) -> TestResult:
    return TestResult(passed=set(), failed=set(), crashed=True, output=_tail(message))


_LOCATION_TYPE = re.compile(r":\d+: (\S+)\s*$")
_SETUP_PREFIX = "failed on setup with"
_TEARDOWN_PREFIX = "failed on teardown with"


def _failure_detail(element: ET.Element) -> str:
    """`"<ExceptionType>: <message>"` for a junit `<failure>`/`<error>` element.

    pytest's message omits the type for plain `assert` failures, but the last line of the
    element text is always `path:line: <ExceptionType>`, so the type is taken from there.
    Errors raised while setting up a fixture are tagged `SetupError` so they never look like
    a missing feature; teardown errors are tagged `TeardownError` for the same reason.
    """
    text = (element.text or "").strip()
    message = element.get("message")
    if message is None:
        message = text.splitlines()[0] if text else ""
    message = message.strip()
    match = _LOCATION_TYPE.search(text.splitlines()[-1]) if text else None
    exc_type = match.group(1) if match else ""
    if message.startswith(_SETUP_PREFIX):
        return f"SetupError: {message}"
    if message.startswith(_TEARDOWN_PREFIX):
        return f"TeardownError: {message}"
    if exc_type and not message.startswith(f"{exc_type}:"):
        return f"{exc_type}: {message}"
    return message


def _parse_junit(junit_path: Path) -> tuple[set[str], set[str], dict[str, str]]:
    root = ET.parse(junit_path).getroot()
    passed: set[str] = set()
    failed: set[str] = set()
    failures: dict[str, str] = {}
    for case in root.iter("testcase"):
        test_id = f"{case.get('classname', '')}::{case.get('name', '')}"
        problem = case.find("failure")
        if problem is None:
            problem = case.find("error")
        if problem is not None:
            failed.add(test_id)
            failures[test_id] = _failure_detail(problem)
        elif case.find("skipped") is not None:
            continue
        else:
            passed.add(test_id)
    return passed, failed, failures


_RIGHT_REASON_TYPES = {
    "AttributeError", "ImportError", "ModuleNotFoundError", "NameError", "NotImplementedError", "AssertionError",
}
_SIGNATURE_HINTS = ("unexpected keyword argument", "positional argument", "required positional", "takes ", "missing ")


def failed_for_right_reason(detail: str) -> bool:
    """True if a new test's failure looks like "the feature is missing", not "the test is broken".

    `detail` is `"<ExceptionType>: <message>"` as recorded in `TestResult.failures`.
    """
    if "DID NOT RAISE" in detail:
        return True
    exc_type, _, message = detail.partition(":")
    exc_type = exc_type.strip().rsplit(".", 1)[-1]
    if exc_type in _RIGHT_REASON_TYPES:
        return True
    return exc_type == "TypeError" and any(hint in message for hint in _SIGNATURE_HINTS)


def base_test_cmd(settings) -> list[str]:
    """The pytest command without its junit flag (`run_tests` appends it): the `test_cmd` override if
    set, else the python-pytest profile's. Stopgap until the loop reads the stack profile."""
    tokens = settings.test_cmd or get_profile("python-pytest").test_cmd[:-1]
    return render_cmd(tokens, Path("."), Path("."), sys.executable)


def run_tests(repo: Path, test_cmd: list[str], junit_path: Path, timeout_s: int = 900) -> TestResult:
    junit_path = Path(junit_path)
    junit_path.parent.mkdir(parents=True, exist_ok=True)
    junit_path.unlink(missing_ok=True)  # a stale file must never be mistaken for this run's
    cmd = [*test_cmd, f"--junitxml={junit_path}"]
    try:
        proc = subprocess.run(
            cmd,
            cwd=repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            check=False,
            env=_child_env(),
        )
    except subprocess.TimeoutExpired as exc:
        partial = exc.stdout or ""
        if isinstance(partial, bytes):
            partial = partial.decode("utf-8", errors="replace")
        return _crash(f"{partial}\n[verifier] test command timed out after {timeout_s}s")
    except OSError as exc:
        return _crash(f"[verifier] cannot run test command {cmd}: {exc}")

    output = _tail((proc.stdout or "") + (proc.stderr or ""))
    if proc.returncode not in _OK_EXIT_CODES:
        return TestResult(set(), set(), True, output)
    if not junit_path.exists() or junit_path.stat().st_size == 0:
        return TestResult(set(), set(), True, output)
    try:
        passed, failed, failures = _parse_junit(junit_path)
    except ET.ParseError:
        return TestResult(set(), set(), True, output)
    # exit 1 means pytest saw failures; if junit shows none, the report is not to be trusted
    if proc.returncode == 1 and not failed:
        return TestResult(passed, failed, True, output, failures)
    return TestResult(passed, failed, False, output, failures)


def run_lint(repo: Path, lint_cmd: list[str]) -> tuple[bool, str]:
    if not lint_cmd:
        return True, ""
    try:
        proc = subprocess.run(
            lint_cmd,
            cwd=repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
            check=False,
            env=_child_env(),
        )
    except subprocess.TimeoutExpired:
        return False, "[verifier] lint command timed out after 300s"
    except OSError as exc:
        return False, f"[verifier] cannot run lint command {lint_cmd}: {exc}"
    return proc.returncode == 0, _tail((proc.stdout or "") + (proc.stderr or ""))


def is_build_artifact(path: str) -> bool:
    """Interpreter byproducts (`__pycache__/`, `*.pyc`, `*.pyo`) that pytest leaves in the repo."""
    posix = PurePosixPath(path.replace("\\", "/"))
    return "__pycache__" in posix.parts or posix.suffix in (".pyc", ".pyo")


def _is_protected_path(path: str) -> bool:
    posix = PurePosixPath(path)
    if any(part in _PROTECTED_DIRS for part in posix.parts[:-1]):
        return True
    return any(fnmatch.fnmatchcase(posix.name, pattern) for pattern in _PROTECTED_BASENAMES)


def _file_diffs(diff: str) -> dict[str, list[str]]:
    """Split a unified diff into {path: lines}, keyed by the post-image path."""
    files: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            current = None
            match = re.match(r"diff --git a/(.*) b/(.*)$", line)
            if match:
                current = files.setdefault(match.group(2), [])
        elif current is not None:
            current.append(line)
    return files


def _pytest_table(text: str | None) -> dict | None:
    """The `[tool.pytest*]` table of a pyproject, or None if absent. Raises on invalid TOML."""
    if text is None:
        return None
    return tomllib.loads(text).get("tool", {}).get("pytest")


def _pytest_config_changed(repo: Path, base: str, path: str) -> bool:
    try:
        base_text = _git(repo, "show", f"{base}:{path}")
    except FactoryError:  # file did not exist at base
        base_text = None
    try:
        now_text = (repo / path).read_text(encoding="utf-8")
    except FileNotFoundError:
        now_text = None
    try:
        return _pytest_table(base_text) != _pytest_table(now_text)
    except (tomllib.TOMLDecodeError, UnicodeDecodeError):
        return True  # cannot prove the pytest config is unchanged


def protected_violations(repo: Path, base: str) -> list[str]:
    violations: list[str] = []
    changed = [p for p in changed_files(repo, base) if not is_build_artifact(p)]
    for path in changed:
        if _is_protected_path(path):
            violations.append(f"protected file changed: {path}")

    for path in changed:
        if PurePosixPath(path).name == "pyproject.toml" and _pytest_config_changed(repo, base, path):
            violations.append(f"pytest configuration changed in {path}")

    violations.extend(added_skip_markers(repo, base))
    return violations


def added_skip_markers(repo: Path, base: str) -> list[str]:
    """One message per added line (vs `base`) that adds a skip/xfail marker."""
    found: list[str] = []
    for path, lines in _file_diffs(diff_text(repo, base)).items():
        for line in lines:
            if line.startswith("+") and not line.startswith("+++") and _SKIP_PATTERN.search(line):
                found.append(f"skip/xfail marker added in {path}: {line[1:].strip()}")
    return found


def summarize_failures(result: TestResult, max_chars: int = 4000) -> str:
    head = ""
    if result.crashed:
        head += "Test run crashed (no usable test report).\n"
    if result.failed:
        head += "Failed tests:\n" + "\n".join(f"- {t}" for t in sorted(result.failed)) + "\n"
    if not head:
        head = "All tests passed.\n"
    text = head + "\nOutput tail:\n"
    room = max_chars - len(text)
    if room <= 0:
        return text[:max_chars]
    return text + result.output[-room:]
