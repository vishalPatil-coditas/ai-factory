"""Stack resolution at the start of a run: how to install and test the target repo.

Order (spec 5.2.1): explicit override, then the setup that last worked for this repository (remembered while its
manifest and CI files stay the same), then a detected built-in profile, then a profile proposed by the planner model,
then a question to the operator. A profile is accepted only if its install commands succeed and the baseline test run
does not crash; a run with zero tests is accepted only for a repository without test files.
"""

import fnmatch
import hashlib
import json
import os
import re
import shlex
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Literal

from pydantic import ValidationError

from factory import prompts
from factory.config import Settings
from factory.errors import FactoryError
from factory.events import RunLog
from factory.guards import refusal
from factory.llm import LLMClient
from factory.proc import run_with_timeout
from factory.schemas import Question
from factory.stacks import (
    StackProfile,
    count_test_decls,
    detect_profiles,
    get_profile,
    install_commands,
    is_dependency_file,
    is_test_path,
    nested_node_profile,
    with_test_cmd,
)
from factory.verifier import TestResult, _resolve_argv0, _tail, run_tests
from factory.workspace import _git

MANIFEST_MAX_CHARS = 4000
MAX_LISTED_FILES = 200
_MANIFEST_GLOBS = [
    "package.json", "pom.xml", "build.gradle*", "go.mod", "Cargo.toml", "*.csproj", "Gemfile",
    "pyproject.toml", "requirements*.txt", "Makefile",
]
# What the model is shown besides the file list (run 20261212-000305: it saw only the root package.json, whose test
# script chains `npm test --prefix ...`, and invented a `node -e` program that ran no test): manifest files in
# sub-folders too, the CI files that show how the tests are really run, and the start of a few test files, whose
# imports name the test runner.
MAX_EVIDENCE_CHARS = 24000
MAX_CI_CHARS = 3000
MAX_TEST_SAMPLES = 2
MAX_TEST_SAMPLE_LINES = 25
MAX_MANIFEST_DEPTH = 2  # folders below the root
_CI_GLOBS = [
    ".github/workflows/*.yml", ".github/workflows/*.yaml", ".gitlab-ci.yml", ".circleci/config.yml",
    "azure-pipelines.yml", "bitbucket-pipelines.yml", "Jenkinsfile",
]
_VENDOR_DIRS = {"node_modules", "vendor", "dist", "build", "target", ".venv", "venv", "__pycache__"}
_TEST_WORKFLOW = re.compile(r"(?i)\bci\b|test|check|build|pr\b")
MEMORY_DIR = ".stack-memory"  # next to the run folders: one file per repository
_IMPORT_FAILURE = re.compile(r"ModuleNotFoundError|ImportError")
_STACK_QUESTION = "What command runs the tests and writes a JUnit XML report? Use {junit} for the report path."
Source = Literal["override", "remembered", "detected", "llm", "answer"]

# Failures that mean the new test file itself cannot load, whatever the code under test does. The generic
# right_reason accepts any "error", so without these a test that crashes on load counts as red for the right
# reason and the Coder can never make it pass. "Cannot find module" is not here: a test of a new file fails
# with it until the Coder creates the file. A SyntaxError about a missing export is the same case.
_BROKEN_TEST_FILE = [
    r"require is not defined",
    r"Cannot use import statement outside a module",
    r"is not defined in ES module scope",
    r"SyntaxError(?!.*does not provide an export named)",
]

# A failed assertion in a new test means "the code does not do this yet": the right reason, in any language. A
# guessed setup's own right_reason often lists only "missing name" errors, which rejects every correct test of a
# change to existing behaviour (run 20261211-214126: a reorder can only fail on an assertion). Guessed setups get
# these added; _BROKEN_TEST_FILE is added to their wrong_reason, which is checked first.
_ASSERTION_FAILURE = [
    r"AssertionError",
    r"AssertionFailedError",
    r"ERR_ASSERTION",
    r"(?i)\bassert(?:ion)?\b",
    r"(?i)\bexpected\b",
    # the code under test does not exist yet: a test of a new module fails to import it
    r"Cannot find module",
    r"ERR_MODULE_NOT_FOUND",
    r"ModuleNotFoundError",
    r"does not provide an export named",
]


# Plain assertion failures, as each common runner reports them. A guessed wrong_reason pattern that matches one of
# these would reject every correct new test, since wrong_reason is checked first (run 20261211-231516: the model
# listed "AssertionError", "ERR_ASSERTION" and "actual.*expected" as wrong reasons, and f2 and f3 got no tests).
_ASSERTION_SAMPLES = [
    "AssertionError: Dashboard should render exactly one TaskStatusPieChart\n\n0 !== 1",
    "AssertionError [ERR_ASSERTION]: Expected values to be strictly equal:\n+ actual - expected\n\n- 1\n+ 2",
    "testCodeFailure: Expected values to be strictly deep-equal:\n+ actual - expected",
    "Error: expect(received).toBe(expected)\n\nExpected: 2\nReceived: 1",
    "AssertionError: expected 1 to equal 2",
    "org.opentest4j.AssertionFailedError: expected: <3> but was: <2>",
    "assert 2 == 3",
]


def _rejects_assertions(pattern: str) -> bool:
    return any(re.search(pattern, sample) for sample in _ASSERTION_SAMPLES)


def _with_standard_reasons(profile: StackProfile) -> StackProfile:
    """A guessed profile that accepts assertion failures (dropping any guessed wrong_reason that would reject one),
    rejects test files that cannot load, and lets the Coder
    edit dependency files: a guessed setup often protects package.json or a lockfile, and then the factory can never
    add a library (run 20261211-222201). The built-in setups protect only test-runner config."""
    right = list(dict.fromkeys([*profile.right_reason, *_ASSERTION_FAILURE]))
    guessed_wrong = [p for p in profile.wrong_reason if not _rejects_assertions(p)]
    wrong = list(dict.fromkeys([*guessed_wrong, *_BROKEN_TEST_FILE]))
    protected = [p for p in profile.protected_files if not is_dependency_file(PurePosixPath(p).name)]
    return profile.model_copy(update={"right_reason": right, "wrong_reason": wrong, "protected_files": protected})


_GENERIC = StackProfile(
    name="custom",
    detect=[],
    test_cmd=[],
    test_globs=["*test*", "*Test*", "*spec*"],
    test_dirs=["test", "tests", "spec", "__tests__"],
    skip_pattern=r"\.skip\(|@skip|@Ignore|@Disabled|xfail|t\.Skip\(|#\[ignore\]|\bxit\(|\bxdescribe\(",
    right_reason=[r"(?i)error|not defined|not found|undefined|no such|cannot find|unresolved|assert"],
    wrong_reason=_BROKEN_TEST_FILE,
    test_decl=r"\b(?:def test_|test\(|it\(|@Test|func Test|#\[test\]|\[Fact\]|\[Test\])",
    source_exts=[".py", ".js", ".ts", ".java", ".kt", ".go", ".rs", ".cs", ".rb"],
)


class StackUnknown(FactoryError):
    """No stack could be resolved: nothing detected, the planner failed, and nobody answered."""


@dataclass
class StackResolution:
    profile: StackProfile
    baseline: TestResult
    source: Source
    install_output: str


def exclude_artifacts(repo: Path, profile: StackProfile) -> None:
    """Append the profile's build-artefact patterns to .git/info/exclude (idempotent)."""
    path = Path(_git(repo, "rev-parse", "--git-path", "info/exclude").strip())
    if not path.is_absolute():
        path = Path(repo) / path
    existing = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    missing = [p for p in profile.excludes if p not in existing]
    if not missing:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    prefix = "" if not existing or path.read_text(encoding="utf-8").endswith("\n") else "\n"
    with path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(prefix + "\n".join(missing) + "\n")


def _install_env() -> dict[str, str]:
    """Install commands keep registry tokens and passwords (NPM_TOKEN, NODE_AUTH_TOKEN, ...) that private
    dependencies need; only the LLM API keys are dropped."""
    return {k: v for k, v in os.environ.items() if not k.upper().endswith("_API_KEY")}


def _run_command(cmd: list[str], repo: Path, timeout_s: int) -> tuple[bool, str]:
    """Run one command in `repo` through the tree-killing runner. Returns (ok, output)."""
    if refused := refusal(cmd):
        return False, f"[stack] {refused}"
    cmd = [*cmd]
    cmd[0] = _resolve_argv0(cmd[0], repo)
    try:
        outcome = run_with_timeout(cmd, env=_install_env(), timeout=timeout_s, cwd=repo)
    except OSError as exc:
        return False, f"[stack] cannot run {cmd}: {exc}"
    if outcome.timed_out:
        return False, f"{outcome.output}\n[stack] {' '.join(cmd)} timed out after {timeout_s}s"
    return outcome.returncode == 0, outcome.output


def install(repo: Path, profile: StackProfile, timeout_s: int) -> tuple[bool, str]:
    """Run the profile's install commands in order; stops at the first failure. Returns (ok, output tail)."""
    chunks: list[str] = []
    for cmd in install_commands(profile, Path(repo)):
        if not cmd:
            continue
        ok, output = _run_command(cmd, Path(repo), timeout_s)
        chunks.append(f"$ {' '.join(cmd)}\n{output}")
        if not ok:
            chunks.append(f"[stack] install command failed: {' '.join(cmd)}")
            return False, _tail("\n".join(chunks))
    return True, _tail("\n".join(chunks))


def _venv_python(venv_dir: Path) -> Path:
    return venv_dir / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


def _create_venv(repo: Path, venv_dir: Path, timeout_s: int) -> tuple[str | None, str]:
    """A per-run venv for a Python repo whose imports the factory interpreter cannot satisfy.

    Returns (python path, output); the path is None if any step failed.
    """
    python = _venv_python(venv_dir)
    steps = [["uv", "venv", "--python", "3.12", str(venv_dir)]]
    buildable = (Path(repo) / "pyproject.toml").exists() or (Path(repo) / "setup.py").exists()
    pip = ["uv", "pip", "install", "--python", str(python), *(["-e", "."] if buildable else []), "pytest"]
    for requirements in sorted(Path(repo).glob("requirements*.txt")):
        pip += ["-r", requirements.name]
    steps.append(pip)
    output = ""
    for step in steps:
        ok, out = _run_command(step, Path(repo), timeout_s)
        output += f"$ {' '.join(step)}\n{out}\n"
        if not ok:
            return None, _tail(output)
    return str(python), _tail(output)


def _pin_python(profile: StackProfile, python: str) -> StackProfile:
    return profile.model_copy(update={
        "test_cmd": [t.replace("{python}", python) for t in profile.test_cmd],
        "test_env": {k: v.replace("{python}", python) for k, v in profile.test_env.items()},
    })


def _describe(result: TestResult) -> dict:
    return {"passed": len(result.passed), "failed": len(result.failed), "empty": result.empty,
            "crashed": result.crashed}


@dataclass
class _Attempt:
    result: TestResult | None  # None = rejected
    reason: str
    profile: StackProfile  # with {python} rendered if a venv was used
    install_output: str


def _attempt(repo: Path, profile: StackProfile, run_dir: Path, settings: Settings) -> _Attempt:
    ok, install_output = install(repo, profile, settings.install_timeout_s)
    if not ok:
        return _Attempt(None, f"install failed: {install_output[-500:]}", profile, install_output)
    junit = Path(run_dir) / "baseline-junit" / "junit.xml"
    result = run_tests(repo, profile, junit, settings.test_timeout_s)
    pinned = profile
    wants_venv = profile.name == "python-pytest" and any("{python}" in t for t in profile.test_cmd)
    if result.crashed and wants_venv and _IMPORT_FAILURE.search(result.output):
        python, venv_output = _create_venv(repo, Path(run_dir) / ".venv", settings.install_timeout_s)
        install_output += "\n" + venv_output
        if python is None:
            return _Attempt(None, f"venv setup failed: {venv_output[-500:]}", profile, install_output)
        pinned = _pin_python(profile, python)
        result = run_tests(repo, profile, junit, settings.test_timeout_s, python=python)
    if result.crashed:
        return _Attempt(None, f"baseline test run crashed: {result.output[-500:]}", pinned, install_output)
    return _Attempt(result, "", pinned, install_output)


def try_profile(
    repo: Path, profile: StackProfile, run_dir: Path, settings: Settings
) -> tuple[TestResult | None, str]:
    """Install and run the baseline. (None, why) when rejected; (result, "") when accepted."""
    attempt = _attempt(Path(repo), profile, Path(run_dir), settings)
    return attempt.result, attempt.reason


def _tracked(repo: Path) -> list[str]:
    try:
        return [p for p in _git(repo, "ls-files", "-z").split("\0") if p]
    except FactoryError:
        return []


def _evidence_files(repo: Path) -> tuple[list[str], list[str]]:
    """Repo-relative manifest files (root first, then up to MAX_MANIFEST_DEPTH folders down) and CI files."""
    root = [p.name for pattern in _MANIFEST_GLOBS for p in sorted(Path(repo).glob(pattern)) if p.is_file()]
    manifests, ci = [], []
    for rel in dict.fromkeys([*root, *_tracked(repo)]):  # the root as it is on disk, then every tracked file
        path = PurePosixPath(rel)
        if any(fnmatch.fnmatchcase(rel, g) for g in _CI_GLOBS):
            ci.append(rel)
        elif (len(path.parts) - 1 <= MAX_MANIFEST_DEPTH and not _VENDOR_DIRS & set(path.parts[:-1])
              and any(fnmatch.fnmatchcase(path.name, g) for g in _MANIFEST_GLOBS)):
            manifests.append(rel)
    manifests.sort(key=lambda r: (len(PurePosixPath(r).parts), r))
    # the workflows that run the tests first, so a size cut drops release and housekeeping workflows instead
    return manifests, sorted(ci, key=lambda r: (not _TEST_WORKFLOW.search(PurePosixPath(r).name), r))


def _read(repo: Path, rel: str) -> str | None:
    try:
        return (Path(repo) / rel).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _test_samples(repo: Path) -> list[str]:
    """Up to MAX_TEST_SAMPLES test files, from different folders where the repository has several."""
    picked: list[str] = []
    folders: set[str] = set()
    for rel in _repo_test_files(repo, _GENERIC):
        folder = PurePosixPath(rel).parts[0]
        if folder not in folders:
            folders.add(folder)
            picked.append(rel)
        if len(picked) == MAX_TEST_SAMPLES:
            break
    return picked


def _manifests(repo: Path) -> str:
    """The evidence the model works from: manifests, CI files and the start of a few test files, labelled by path."""
    manifests, ci = _evidence_files(repo)
    chunks: list[str] = []
    for rels, limit, label in ((manifests, MANIFEST_MAX_CHARS, ""), (ci, MAX_CI_CHARS, "CI file ")):
        for rel in rels:
            text = _read(repo, rel)
            if text is not None:
                chunks.append(f"--- {label}{rel} ---\n{text[:limit]}")
    for rel in _test_samples(repo):
        text = _read(repo, rel)
        if text is not None:
            head = "\n".join(text.splitlines()[:MAX_TEST_SAMPLE_LINES])
            chunks.append(f"--- start of test file {rel} ---\n{head}")
    out = "\n\n".join(chunks) or "(none)"
    return out if len(out) <= MAX_EVIDENCE_CHARS else out[:MAX_EVIDENCE_CHARS] + "\n... (cut)"


def _fingerprint(repo: Path) -> str:
    """A hash of the manifest and CI files: when it changes, a remembered setup may no longer fit."""
    manifests, ci = _evidence_files(repo)
    digest = hashlib.sha256()
    for rel in sorted([*manifests, *ci]):
        digest.update(rel.encode() + b"\0" + (_read(repo, rel) or "").encode() + b"\0")
    return digest.hexdigest()


def _memory_file(repo: Path, run_dir: Path) -> Path | None:
    """Where this repository's last working setup is kept: keyed by its first commit, so every clone of it (with or
    without a .git suffix on the URL) finds the same file. None for a repository without history."""
    try:
        roots = sorted(_git(repo, "rev-list", "--max-parents=0", "HEAD").split())
    except FactoryError:
        return None
    if not roots:
        return None
    return Path(run_dir).parent / MEMORY_DIR / f"{hashlib.sha256(' '.join(roots).encode()).hexdigest()[:16]}.json"


def _recall(memory: Path | None, fingerprint: str) -> StackProfile | None:
    if memory is None or not memory.is_file():
        return None
    try:
        saved = json.loads(memory.read_text(encoding="utf-8"))
        if saved.get("fingerprint") != fingerprint:
            return None
        profile = StackProfile.model_validate(saved["profile"])
    except (OSError, ValueError, KeyError, ValidationError):
        return None
    # a guessed setup gets today's standard reasons, which may have changed since it was saved
    return _with_standard_reasons(profile) if saved.get("source") == "llm" else profile


def _remember(memory: Path | None, fingerprint: str, profile: StackProfile, source: str) -> None:
    if memory is None:
        return
    try:
        memory.parent.mkdir(parents=True, exist_ok=True)
        memory.write_text(json.dumps({"fingerprint": fingerprint, "source": source,
                                      "profile": profile.model_dump(mode="json")}, indent=2), encoding="utf-8")
    except OSError:
        pass  # memory is a shortcut: without it the next run guesses again


def _file_list(repo: Path) -> str:
    try:
        names = [n for n in _git(repo, "ls-files").splitlines() if n]
    except FactoryError:
        names = sorted(p.name for p in Path(repo).iterdir())
    extra = f"\n... and {len(names) - MAX_LISTED_FILES} more" if len(names) > MAX_LISTED_FILES else ""
    return "\n".join(names[:MAX_LISTED_FILES]) + extra


def _check_regexes(profile: StackProfile) -> str:
    for pattern in [profile.skip_pattern, profile.test_decl, *profile.right_reason, *profile.wrong_reason,
                    *profile.compile_error, *profile.symbol_patterns]:
        try:
            re.compile(pattern)
        except re.error as exc:
            return f"invalid regex {pattern!r}: {exc}"
    if not profile.test_cmd:
        return "test_cmd is empty"
    return ""


def _llm_profile(repo: Path, llm: LLMClient, settings: Settings, feedback: str) -> StackProfile:
    prompt = prompts.load(
        "stack_profile",
        files=_file_list(repo),
        manifests=_manifests(repo),
        feedback=f"Your previous profile was rejected: {feedback}\nFix that problem.\n\n" if feedback else "",
        schema=json.dumps(StackProfile.model_json_schema()),
    )
    return llm.complete_json(
        "planner", [{"role": "user", "content": prompt}], StackProfile, agent="stack",
        retries=settings.json_retries,
    )


_GUESSED: tuple[Source, ...] = ("remembered", "detected", "llm")  # the factory's own guesses; the operator's are not second-guessed


MAX_TEST_FILES_SHOWN = 3


def _repo_test_files(repo: Path, profile: StackProfile) -> list[str]:
    """Tracked files that look like tests (by this profile's or the generic globs and folders) and declare one."""
    try:
        tracked = [p for p in _git(repo, "ls-files", "-z").split("\0") if p]
    except (FactoryError, OSError):  # not a git repository: no tracked test files to go by
        return []
    found = []
    for rel in tracked:
        if not (is_test_path(profile, rel) or is_test_path(_GENERIC, rel)):
            continue
        if PurePosixPath(rel).suffix not in {*profile.source_exts, *_GENERIC.source_exts, ".jsx", ".tsx", ".mjs"}:
            continue
        try:
            text = (repo / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if count_test_decls(profile, text) or count_test_decls(_GENERIC, text):
            found.append(rel)
    return found


def _nothing_passes(repo: Path, profile: StackProfile, baseline: TestResult) -> str:
    """Why a guessed profile is rejected although its baseline ran: it failed every test, or it ran none in a
    repository that has tests (run 20261212-000305: a guessed `node -e` script ran 0 of TaskFlow's 110 tests). An
    empty baseline is fine only for a repository without tests."""
    if baseline.failed and not baseline.passed:
        return (f"no test passes in the baseline ({len(baseline.failed)} failed): the test command does not run "
                "this repository's tests")
    if baseline.empty and not baseline.passed and not baseline.failed:
        files = _repo_test_files(repo, profile)
        if files:
            shown = ", ".join(files[:MAX_TEST_FILES_SHOWN])
            return (f"the test command ran no tests, but the repository has {len(files)} test file(s) ({shown}): "
                    "the test command does not run this repository's tests")
    return ""


def _for_test_cmd(repo: Path, detected: list[StackProfile]) -> StackProfile:
    """The profile an operator's test command runs under: the detected one, else the Node one for Node projects
    in first-level folders, else the generic one."""
    return detected[0] if detected else (nested_node_profile(repo) or _GENERIC)


def resolve_stack(
    repo: Path, settings: Settings, llm: LLMClient, log: RunLog, run_dir: Path,
    ask: Callable[[Question], str | None],
) -> StackResolution:
    repo, run_dir = Path(repo), Path(run_dir)
    fingerprint = _fingerprint(repo)  # before any install, which may rewrite a lockfile
    memory = _memory_file(repo, run_dir)

    def attempt(profile: StackProfile, source: Source) -> StackResolution | str:
        outcome = _attempt(repo, profile, run_dir, settings)
        if outcome.result is not None and source in _GUESSED:
            outcome.reason = _nothing_passes(repo, outcome.profile, outcome.result)
            if outcome.reason:
                outcome.result = None
        log.log("stack", "stack_try", name=profile.name, source=source, ok=outcome.result is not None,
                reason=outcome.reason)
        if outcome.result is None:
            return outcome.reason
        if source in ("llm", "answer"):
            _remember(memory, fingerprint, profile, source)
        exclude_artifacts(repo, outcome.profile)
        log.log("stack", "stack", name=outcome.profile.name, source=source, test_cmd=outcome.profile.test_cmd,
                baseline=_describe(outcome.result))
        return StackResolution(outcome.profile, outcome.result, source, outcome.install_output)

    detected = detect_profiles(repo)

    if settings.stack != "auto" or settings.test_cmd:  # an explicit override is never second-guessed
        if settings.stack != "auto":
            profile = get_profile(settings.stack)
        else:
            profile = _for_test_cmd(repo, detected)
        if settings.test_cmd:
            profile = with_test_cmd(profile, settings.test_cmd)
        resolved = attempt(profile, "override")
        if isinstance(resolved, str):
            raise StackUnknown(f"the configured stack {profile.name!r} was rejected: {resolved}")
        return resolved

    remembered = _recall(memory, fingerprint)
    if remembered is not None:
        resolved = attempt(remembered, "remembered")
        if not isinstance(resolved, str):
            return resolved

    for profile in detected:
        resolved = attempt(profile, "detected")
        if not isinstance(resolved, str):
            return resolved

    feedback = ""
    for _ in range(2):
        try:
            profile = _llm_profile(repo, llm, settings, feedback)
        except (FactoryError, ValidationError) as exc:
            feedback = f"the reply was not a valid profile: {exc}"
            log.log("stack", "stack_try", name="llm", source="llm", ok=False, reason=feedback)
            continue
        feedback = _check_regexes(profile)
        if feedback:
            log.log("stack", "stack_try", name=profile.name, source="llm", ok=False, reason=feedback)
            continue
        resolved = attempt(_with_standard_reasons(profile), "llm")
        if not isinstance(resolved, str):
            return resolved
        feedback = resolved

    answer = ask(Question(id="stack", question=_STACK_QUESTION, default_assumption="", blocking=True))
    if answer and answer.strip():
        try:
            tokens = shlex.split(answer.strip())
        except ValueError as exc:
            raise StackUnknown(f"cannot parse the test command {answer!r}: {exc}") from exc
        if tokens:
            resolved = attempt(with_test_cmd(_for_test_cmd(repo, detected), tokens), "answer")
            if isinstance(resolved, str):
                raise StackUnknown(f"the test command {answer!r} was rejected: {resolved}")
            return resolved
    raise StackUnknown(
        "could not work out how to install and test this repository; set `stack` or `test_cmd` in factory.toml"
    )
