"""The Verifier: the only thing in the factory that decides pass/fail.

It never trusts a runner's console output. Test outcomes come from JUnit XML; a missing or
empty report, an unexpected exit code, a timeout, or a command that cannot start all count as
`crashed`, which is never green. What to run, where the report lands, which files are protected
and which failures mean "feature missing" all come from a StackProfile (factory/stacks.py).
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Literal

from factory.errors import FactoryError
from factory.feedback import error_excerpt
from factory.guards import refusal
from factory.intake import redact_url
from factory.proc import is_secret_env_name, run_with_timeout
from factory.stacks import (
    BUILTIN,
    TYPECHECK_SCRIPTS,
    StackProfile,
    build_commands,
    is_artifact,
    is_protected_path,
    render_cmd,
    render_env,
)
from factory.typecheck import setup_errors
from factory.workspace import _git, changed_files, diff_text, ignored_files

OUTPUT_TAIL_CHARS = 8000
SUITE_FAILED_PREFIX = "Test suite failed to run::"  # jest-junit's id for a suite that could not load
DETAIL_MAX_CHARS = 600


@dataclass
class TestResult:
    """Outcome of one test run.

    Test ids are `f"{classname}::{name}"` taken from the junit `<testcase>` element
    (e.g. `tests.test_calc::test_add`); they are stable and unique per test. A testcase without
    `classname` uses its `file` attribute, else its testsuite's name.
    A testcase with `<failure>` or `<error>` is in `failed`; one with only `<skipped>`
    is in neither set. `empty` means the runner reported "no tests" (not a crash, no ids).
    """

    __test__ = False  # not a pytest test class, despite the name

    passed: set[str]
    failed: set[str]
    crashed: bool
    output: str
    failures: dict[str, str] = field(default_factory=dict)  # failed test id -> "<ExceptionType>: <message>"
    empty: bool = False

    @property
    def all_green(self) -> bool:
        return not self.crashed and not self.failed

    @property
    def ids(self) -> set[str]:
        return self.passed | self.failed

    def green_except(self, known_failing: set[str]) -> bool:
        """Green once failures that already failed at baseline are ignored."""
        return not self.crashed and self.failed <= known_failing


def _child_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not is_secret_env_name(k)}


def _tail(text: str, limit: int = OUTPUT_TAIL_CHARS) -> str:
    return text[-limit:]


def _crash(message: str) -> TestResult:
    return TestResult(passed=set(), failed=set(), crashed=True, output=_tail(message))


_LOCATION_TYPE = re.compile(r":\d+: (\S+)\s*$")
# node:test wraps every thrown error in "testCodeFailure"; the thrown error's type is on the `cause:` line of the
# element text ("cause: AssertionError [ERR_ASSERTION]: ..."). A custom assertion message names no type at all.
_WRAPPER_TYPES = {"testCodeFailure"}
_CAUSE_TYPE = re.compile(r"^\s*cause:\s*([A-Za-z_$][\w$.]*(?:Error|Exception|Failure))\b", re.MULTILINE)
# node:test's report of a test file that failed to load: the file's own error is not in the report at all
_NODE_FILE_FAILED = "testCodeFailure: test failed"
_NODE_LOAD_ERROR = re.compile(
    r"^\s*(?:\w*Error\b.*|Error \[\w+\]:.*|\w+Error \[\w+\]:.*)$", re.MULTILINE)
NODE_LOAD_TIMEOUT_S = 30
MIN_DEDUP_CHARS = 12  # shorter lines (brackets, "PASSED") repeat for a reason and are kept
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_ANSI_LITERAL = re.compile(r"\\u001b\[[0-9;]*[A-Za-z]")  # escaped colour codes left in text


def _clean_text(text: str) -> str:
    """Undo jest-junit's JSON quoting of suite errors and drop terminal colour codes."""
    text = text.strip()
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        try:
            decoded = json.loads(text)
        except ValueError:
            decoded = None
        if isinstance(decoded, str):
            text = decoded
    return _ANSI_LITERAL.sub("", _ANSI.sub("", text))
_SETUP_PREFIX = "failed on setup with"
_TEARDOWN_PREFIX = "failed on teardown with"


def _failure_detail(element: ET.Element) -> str:
    """`"<ExceptionType>: <message>"` for a junit `<failure>`/`<error>` element.

    pytest's message omits the type for plain `assert` failures, but the last line of the
    element text is always `path:line: <ExceptionType>`, so the type is taken from there.
    Errors raised while setting up a fixture are tagged `SetupError` so they never look like
    a missing feature; teardown errors are tagged `TeardownError` for the same reason.
    Other runners put the type in a `type` attribute and the message in `message` or in the text
    (jest has only text); a runner that gives a bare message (gotestsum: "Failed") has its first
    text lines appended so the classifier sees the assertion text.
    """
    text = _clean_text(element.text or "")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    message = element.get("message")
    if message is None:
        message = lines[0] if lines else ""
    message = _clean_text(message)
    if message.startswith(_SETUP_PREFIX):
        return f"SetupError: {message}"
    if message.startswith(_TEARDOWN_PREFIX):
        return f"TeardownError: {message}"
    declared_type = (element.get("type") or "").strip()
    if declared_type in _WRAPPER_TYPES and (cause := _CAUSE_TYPE.search(text)):
        declared_type = cause.group(1)
    match = _LOCATION_TYPE.search(text.splitlines()[-1]) if text and not declared_type else None
    if match:  # pytest
        exc_type = match.group(1)
        return message if message.startswith(f"{exc_type}:") else f"{exc_type}: {message}"
    detail = message
    if declared_type and not message.startswith(declared_type):
        detail = f"{declared_type}: {message}" if message else declared_type
    if not declared_type and lines and message not in text:
        detail = "\n".join([detail, *lines[:3]])
    return detail[:DETAIL_MAX_CHARS]


def _walk_cases(element: ET.Element, suite_name: str, out: list[tuple[ET.Element, str]]) -> None:
    for child in element:
        if child.tag == "testsuite":
            _walk_cases(child, child.get("name", ""), out)
        elif child.tag == "testcase":
            out.append((child, suite_name))
        else:
            _walk_cases(child, suite_name, out)


def parse_junit_files(paths: list[Path]) -> tuple[set[str], set[str], dict[str, str]]:
    """Merge the testcases of every report into (passed, failed, failure details).

    Raises ET.ParseError on a malformed file. A test that failed anywhere is failed.
    """
    passed: set[str] = set()
    failed: set[str] = set()
    failures: dict[str, str] = {}
    for path in paths:
        root = ET.parse(path).getroot()
        cases: list[tuple[ET.Element, str]] = []
        _walk_cases(root, root.get("name", "") if root.tag == "testsuite" else "", cases)
        for case, suite_name in cases:
            owner = case.get("classname") or case.get("file") or suite_name
            test_id = f"{owner}::{case.get('name', '')}"
            problem = case.find("failure")
            if problem is None:
                problem = case.find("error")
            if problem is not None:
                failed.add(test_id)
                detail = _failure_detail(problem)
                earlier = failures.get(test_id)
                if earlier and detail not in earlier:  # jest-junit repeats a suite error under one id
                    detail = f"{earlier}\n{detail}"[:DETAIL_MAX_CHARS]
                failures[test_id] = earlier if earlier and detail in earlier else detail
            elif case.find("skipped") is not None:
                continue
            else:
                passed.add(test_id)
    passed -= failed
    return passed, failed, failures


def wrong_reason_rule(detail: str, profile: StackProfile) -> str:
    """Why `failed_for_right_reason` said no, for the Test Writer's feedback: the factory's rule, not a guess."""
    hit = next((p for p in profile.wrong_reason if re.search(p, detail)), None)
    if hit:
        return f"it matches the broken-test pattern {hit!r}"
    return "it matches none of the expected failures (a missing module or name, or a failed assertion)"


def failed_for_right_reason(detail: str, profile: StackProfile) -> bool:
    """True if a new test's failure looks like "the feature is missing", not "the test is broken".

    `detail` is `"<ExceptionType>: <message>"` as recorded in `TestResult.failures`; the profile's
    `right_reason` regexes decide, unless one of its `wrong_reason` regexes matches first.
    """
    if any(re.search(pattern, detail) for pattern in profile.wrong_reason):
        return False
    return any(re.search(pattern, detail) for pattern in profile.right_reason)


def _basenames(files: list[str]) -> list[str]:
    return [PurePosixPath(f.replace("\\", "/")).name for f in files]


def _names_file(text: str, basenames: list[str]) -> bool:
    return any(re.search(rf"(?<![\w.-]){re.escape(name)}(?![\w])", text) for name in basenames)


def compile_crash_right_reason(output: str, new_files: list[str], profile: StackProfile) -> bool:
    """True if a crashed run is "red for the right reason": the build broke on the new test files.

    Needs at least one output line matching `profile.compile_error`, and every such line (or one of
    the 2 lines before it) must name a basename from `new_files`. Anything else is a broken build
    in code that is not the Test Writer's, or a runtime suite failure (jest's "Test suite failed to
    run" also appears for those).
    """
    if not profile.compile_error:
        return False
    names = _basenames(new_files)
    lines = _clean_text(output).splitlines()
    hits = [i for i, line in enumerate(lines) if any(re.search(p, line) for p in profile.compile_error)]
    if not hits:
        return False
    return all(_names_file("\n".join(lines[max(0, i - 2): i + 1]), names) for i in hits)


_SYMBOL_PATTERNS = [
    r"symbol:\s+(?:method|class|variable|constructor|interface|enum)\s+(\w+)",  # javac
    r"package ([\w.]+) does not exist",  # javac
    r"Property '(\w+)' does not exist",  # tsc
    r"Cannot find name '(\w+)'",  # tsc
    r"has no exported member '(\w+)'",  # tsc
    r"Cannot find module '([^']+)'",  # tsc, jest
    r"undefined: ([\w.]+)",  # go
    r"has no field or method (\w+)",  # go
    r"The name '(\w+)' does not exist",  # C#
    r"does not contain a definition for '(\w+)'",  # C#
    r"The type or namespace name '(\w+)' could not be found",  # C#
    r"cannot find (?:function|value|type|macro|struct|trait) `(\w+)`",  # rust
    r"no (?:method|function or associated item) named `(\w+)`",  # rust
    r"use of undeclared (?:type|crate or module) `(\w+)`",  # rust
]


def missing_symbols(output: str, profile: StackProfile) -> list[str]:
    """Names the compiler says do not exist, in first-seen order (feedback for a hold-out that does not build)."""
    if not profile.compile_error:
        return []
    found: list[tuple[int, str]] = []
    for pattern in _SYMBOL_PATTERNS:
        found.extend((m.start(), m.group(1)) for m in re.finditer(pattern, output))
    names: list[str] = []
    for _, name in sorted(found):
        if name not in names:
            names.append(name)
    return names


def _resolve_argv0(argv0: str, repo: Path) -> str:
    """Resolve the executable like a shell would, but against the repo: subprocess resolves relative
    executables against the parent's cwd on Windows, and `npx`/`npm` are `.cmd` shims there."""
    if os.sep in argv0 or "/" in argv0 or argv0.startswith("."):
        path = Path(argv0)
        return shutil.which(str(path if path.is_absolute() else repo / path)) or argv0
    if sys.platform == "win32":  # wrappers such as gradlew.bat sit in the repo, not on PATH
        in_repo = shutil.which(argv0, path=str(repo))
        if in_repo:
            return in_repo
    return shutil.which(argv0) or argv0


def run_tests(
    repo: Path, profile: StackProfile, junit_path: Path, timeout_s: int = 900, python: str = sys.executable
) -> TestResult:
    repo, junit_path = Path(repo), Path(junit_path)
    junit_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        junit_path.unlink(missing_ok=True)  # a stale file must never be mistaken for this run's
        if profile.junit_glob:
            for stale in repo.glob(profile.junit_glob):
                stale.unlink()
    except OSError as exc:
        return _crash(f"[verifier] cannot delete a stale test report: {exc}")
    cmd = render_cmd(profile.test_cmd, junit_path, junit_path.parent, python)
    if not cmd:
        return _crash("[verifier] the profile has an empty test command")
    if refused := refusal(cmd):
        return _crash(f"[verifier] {refused}")
    cmd[0] = _resolve_argv0(cmd[0], repo)
    env = _child_env()
    env.update(render_env(profile.test_env, junit_path, junit_path.parent, python))
    try:
        outcome = run_with_timeout(cmd, env=env, timeout=timeout_s, cwd=repo)
    except OSError as exc:
        return _crash(f"[verifier] cannot run test command {cmd}: {exc}")
    if outcome.timed_out:
        return _crash(f"{outcome.output}\n[verifier] test command timed out after {timeout_s}s")

    output = _tail(outcome.output)
    returncode = outcome.returncode
    if returncode in profile.empty_exit_codes:
        return TestResult(set(), set(), False, output, empty=True)
    if returncode not in profile.ok_exit_codes:
        return TestResult(set(), set(), True, output)
    reports = sorted(repo.glob(profile.junit_glob)) if profile.junit_glob else [junit_path]
    reports = [r for r in reports if r.is_file() and r.stat().st_size > 0]
    if not reports:
        return TestResult(set(), set(), True, output)
    try:
        passed, failed, failures = parse_junit_files(reports)
    except (ET.ParseError, OSError):
        return TestResult(set(), set(), True, output)
    if any(test_id.startswith(SUITE_FAILED_PREFIX) for test_id in failed):
        # jest-junit reports a suite that does not compile as a fake failed test; that is a build crash
        return TestResult(passed, failed, True, output, failures)
    # a non-zero exit means the runner saw failures; if junit shows none, the report is not to be trusted
    if returncode != 0 and not failed:
        return TestResult(passed, failed, True, output, failures)
    _explain_node_load_failures(repo, failures)
    return TestResult(passed, failed, False, output, failures, empty=not passed and not failed)


def _explain_node_load_failures(repo: Path, failures: dict[str, str]) -> None:
    """node:test reports a test file that throws while loading (a missing module, a syntax error) as one failed
    "test" named after the file, with only "test failed" and none of the error. Run that file alone with node to
    get its error, so the factory can tell "the code is missing" from "the test is broken". Best effort."""
    node = shutil.which("node")
    for test_id, detail in failures.items():
        if detail != _NODE_FILE_FAILED or node is None:
            continue
        rel = test_id.split("::", 1)[-1]
        path = repo / rel
        if not rel or not path.is_file():
            continue
        try:
            outcome = run_with_timeout([node, rel], env=_child_env(), timeout=NODE_LOAD_TIMEOUT_S, cwd=repo)
        except OSError:
            continue
        found = _NODE_LOAD_ERROR.search(_clean_text(outcome.output))
        if found:
            failures[test_id] = f"{detail}\n{found.group(0).strip()}"[:DETAIL_MAX_CHARS]


BUILD_TAIL_CHARS = 1500


@dataclass
class BuildResult:
    """The end-of-run build check: `not_checked` means the stack has no build command (or it was switched off)."""

    status: Literal["passed", "failed", "not_checked"]
    cmd: list[str]
    tail: str  # the last ~1500 characters of the cleaned output


def _build_once(repo: Path, cmd: list[str], timeout_s: int) -> BuildResult:
    """Run one build command from the repo root. A timeout or a command that cannot start is a failed build."""
    shown = list(cmd)
    if refused := refusal(cmd):
        return BuildResult("failed", shown, refused)
    cmd = [_resolve_argv0(cmd[0], repo), *cmd[1:]]
    try:
        outcome = run_with_timeout(cmd, env=_child_env(), timeout=timeout_s, cwd=repo)
    except OSError as exc:
        return BuildResult("failed", shown, f"cannot run {shown}: {exc}"[-BUILD_TAIL_CHARS:])
    text = _clean_text(outcome.output)
    if outcome.timed_out:
        text = f"{text}\n[build] timed out after {timeout_s}s".strip()
    passed = outcome.returncode == 0 and not outcome.timed_out
    text = redact_url(text)
    return BuildResult("passed" if passed else "failed", shown,
                       text[-BUILD_TAIL_CHARS:] if passed else _build_failure_text(text))


def _build_failure_text(text: str) -> str:
    """What a failed build said, in BUILD_TAIL_CHARS, error first: the plain tail of a Vite failure is all stack
    frames, and the error itself ("failed to resolve import ...") comes before them (run 20261212-001927: the Coder
    was told the build failed but not why, three loops in a row)."""
    return error_excerpt(text, BUILD_TAIL_CHARS)


def _joined(cmds: list[list[str]]) -> list[str]:
    """Several commands as one token list for the report: `a b && c d`."""
    out: list[str] = []
    for cmd in cmds:
        out += (["&&"] if out else []) + cmd
    return out


def run_build(repo: Path, profile: StackProfile, timeout_s: int, python: str | None = None) -> BuildResult:
    """Build the finished code in `repo` with the same scrubbed environment the test runs use (repo code must not
    see our API keys). Every build command runs (see stacks.build_commands); the first failure is the result.
    Nothing here raises."""
    repo = Path(repo)
    cmds = build_commands(profile, repo, python)
    if not cmds:
        return BuildResult("not_checked", [], "no build command found in the repository")
    for cmd in cmds:
        result = _build_once(repo, cmd, timeout_s)
        if result.status != "passed":
            return result
    return BuildResult("passed", _joined(cmds), result.tail)


def typecheck_commands(profile: StackProfile, repo: Path) -> list[list[str]]:
    """The build commands that only type-check (a `typecheck`-like script, or tsc itself): fast, and their output
    names the file of every error."""
    return [cmd for cmd in build_commands(profile, repo)
            if any(t in TYPECHECK_SCRIPTS or Path(t).name in ("tsc", "vue-tsc") for t in cmd)]


def new_test_type_errors(repo: Path, profile: StackProfile, files: list[str], timeout_s: int) -> list[str]:
    """Type-check `repo` with the repo's own type-check commands and return the errors in `files` that the
    feature's code can never fix (typecheck.setup_errors). New tests fail the type check anyway while the
    feature is missing; only these errors matter here. No command, a crash or a timeout: no errors (never
    blocks). The working tree is left as it was."""
    found: list[str] = []
    for cmd in typecheck_commands(profile, Path(repo)):
        if refusal(cmd):
            continue
        try:
            before = _dirty(repo)
            try:
                outcome = run_with_timeout([_resolve_argv0(cmd[0], repo), *cmd[1:]], env=_child_env(),
                                           timeout=timeout_s, cwd=repo)
            finally:
                _undo_build_output(repo, before)
        except (OSError, FactoryError):
            continue
        if not outcome.timed_out:
            found += setup_errors(_clean_text(outcome.output), files)
    return list(dict.fromkeys(found))


def _dirty(repo: Path) -> set[str]:
    """Paths `git status` reports: changed tracked files and untracked files that are not ignored."""
    out = _git(repo, "status", "--porcelain", "-z", "--untracked-files=all")
    return {entry[3:] for entry in out.split("\0") if len(entry) > 3}


def _undo_build_output(repo: Path, before: set[str]) -> None:
    """Remove what the build check left in the working tree that `git status` sees: new untracked files are
    deleted, tracked files it changed are restored. Ignored output (dist/, target/) stays: nothing commits it."""
    for rel in sorted(_dirty(repo) - before):
        path = repo / rel
        tracked = bool(_git(repo, "ls-files", "--", rel).strip())
        if tracked:
            _git(repo, "checkout", "--", rel)
        elif path.is_file() or path.is_symlink():
            path.unlink()


def check_builds(repo: Path, profile: StackProfile, timeout_s: int,
                 python: str | None = None) -> tuple[list[list[str]], str]:
    """At the start of a run, build the original code with every build command found; keep those that pass.

    Returns (kept commands, note). The note says why nothing is kept: no command found, or every one already
    fails on the original code, so a failure at the end could not be told apart from one the factory caused.
    The working tree is left as it was.
    """
    repo = Path(repo)
    cmds = build_commands(profile, repo, python)
    if not cmds:
        return [], "no build command found in the repository"
    before = _dirty(repo)
    kept: list[list[str]] = []
    failed: list[str] = []
    try:
        for cmd in cmds:
            if _build_once(repo, cmd, timeout_s).status == "passed":
                kept.append(cmd)
            else:
                failed.append(" ".join(cmd))
    finally:
        _undo_build_output(repo, before)
    if kept:
        return kept, ""
    return [], "the build already fails on the original code: " + "; ".join(failed)


def run_lint(repo: Path, lint_cmd: list[str]) -> tuple[bool, str]:
    if not lint_cmd:
        return True, ""
    if refused := refusal(lint_cmd):
        return False, f"[verifier] {refused}"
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
    """Interpreter byproducts (`__pycache__/`, `*.pyc`, `*.pyo`) that pytest leaves in the repo.
    For callers without a profile; with one, use `stacks.is_artifact`."""
    return is_artifact(BUILTIN["python-pytest"], path)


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


def new_ignored_sources(repo: Path, before: set[str], profile: StackProfile) -> list[str]:
    """Source files that git ignores and that were not in `before` (see `ignored_files`): the tests would pass with
    them, and the delivered branch would not have them."""
    return sorted(p for p in ignored_files(repo) - before
                  if Path(p).suffix in profile.source_exts and not is_artifact(profile, p))


def protected_violations(repo: Path, base: str, profile: StackProfile) -> list[str]:
    violations: list[str] = []
    changed = [p for p in changed_files(repo, base) if not is_artifact(profile, p)]
    for path in changed:
        if is_protected_path(profile, path):
            violations.append(f"protected file changed: {path}")

    if profile.name == "python-pytest":
        for path in changed:
            if PurePosixPath(path).name == "pyproject.toml" and _pytest_config_changed(repo, base, path):
                violations.append(f"pytest configuration changed in {path}")

    violations.extend(added_skip_markers(repo, base, profile))
    return violations


def added_skip_markers(repo: Path, base: str, profile: StackProfile) -> list[str]:
    """One message per added line (vs `base`) that adds a skip/xfail marker."""
    skip = re.compile(profile.skip_pattern)
    found: list[str] = []
    for path, lines in _file_diffs(diff_text(repo, base)).items():
        for line in lines:
            if line.startswith("+") and not line.startswith("+++") and skip.search(line):
                found.append(f"skip/xfail marker added in {path}: {line[1:].strip()}")
    return found


FAILURE_DETAIL_CHARS = 300  # one failed test's own error, next to its name


def summarize_failures(result: TestResult, max_chars: int = 4000) -> str:
    head = ""
    if result.empty:
        head += "The runner found no tests.\n"
    if result.crashed:
        head += "Test run crashed (no usable test report).\n"
    if result.failed:
        head += "Failed tests:\n" + "\n".join(
            f"- {t}: {result.failures[t][:FAILURE_DETAIL_CHARS]}" if result.failures.get(t) else f"- {t}"
            for t in sorted(result.failed)) + "\n"
    if not head:
        head = "All tests passed.\n"
    text = head + "\nOutput tail:\n"
    room = max_chars - len(text)
    if room <= 0:
        return text[:max_chars]
    return text + compact_output(result.output)[-room:]


def compact_output(text: str) -> str:
    """Runner output made shorter for the Coder: no colour codes, and a line already shown is not shown again
    (the same compile error printed once per test file, the same stack frame under every failure)."""
    seen: set[str] = set()
    kept: list[str] = []
    for line in _ANSI_LITERAL.sub("", _ANSI.sub("", text)).splitlines():
        key = line.strip()
        if len(key) >= MIN_DEDUP_CHARS:
            if key in seen:
                continue
            seen.add(key)
        kept.append(line.rstrip())
    return "\n".join(kept)
