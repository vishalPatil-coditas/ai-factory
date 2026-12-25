"""The orchestrator: runs one feature (`run_feature`) and owns checkpoint / revert-to-green.

Trust model (spec, "What green means"): only the Verifier decides pass/fail. The working tree is
only ever left at a checkpoint that was verified green for the tests that passed at the feature's
baseline and at least as good as the previous checkpoint for the new tests; every other state is
reverted with `reset_hard`. Tests that already failed at the baseline are "known failing" and
ignored. Hold-out tests live outside the repo while the Coder runs and are copied in only to check
them; the Coder hears their names, never their code.
"""

import fnmatch
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Literal

from factory import guards
from factory.agents.analyst import example_test, related_tests
from factory.agents.manager import contract_of
from factory.agents.planner import make_plan, missing_criteria
from factory.agents.reviewer import cited_only, review, shown_diff, status_line
from factory.agents.test_writer import (
    HOLDOUT_MARKER,
    plan_sources,
    remove_tests,
    revise_tests,
    write_tests,
)
from factory.coders.base import CoderAdapter, _kill_tree, child_env
from factory.config import Settings
from factory.events import RunLog
from factory.feedback import (
    Finding,
    RepeatCounter,
    error_excerpt,
    render,
    findings_of_tests,
)
from factory.llm import LLMClient
from factory.schemas import Plan
from factory.secrets import format_hits, scan
from factory.security import SecurityGate
from factory.stack_setup import install
from factory.stacks import (
    StackProfile,
    count_test_decls,
    is_artifact,
    is_protected_path,
)
from factory.standards import find_sunset_package
from factory.standards import format_hits as format_standards
from factory.standards import scan as scan_standards
from factory.supersede import reassess_regressions
from factory.verifier import (
    TestResult,
    _clean_text,
    _dirty,
    _undo_build_output,
    added_skip_markers,
    compact_output,
    compile_crash_right_reason,
    failed_for_right_reason,
    missing_symbols,
    new_ignored_sources,
    protected_violations,
    run_build,
    run_lint,
    run_tests,
    summarize_failures,
    new_test_type_errors,
    wrong_reason_rule,
)
from factory.workspace import (
    RunPaths,
    _git,
    _untracked,
    changed_files,
    commit_all,
    diff_text,
    head,
    ignored_files,
    reset_hard,
)

AGENT = "orchestrator"
_now = time.monotonic  # patched in tests
_sleep = time.sleep  # patched in tests
PROJECT_ROOT = Path(__file__).resolve().parent.parent

Verdict = Literal["full_green", "partial", "baseline_red", "no_progress", "error"]
FeatureStatus = Literal["done", "partial", "failed", "satisfied"]
UNTESTED = "untested:"  # summary prefix of a feature delivered with no valid new test (run 20261211-231516)
SUMMARY_MAX_CHARS = 300
FEEDBACK_INSTALL_CHARS = 3000
LOG_TAIL_LOGGED = 2000  # of the Coder's output, in the loop's `coder` event
# reverts of the Coder's own change: its next call hears what was undone
_CODER_REVERTS = {"destructive", "protected_violation", "install_failed", "regression", "secrets", "standards",
                  "security", "provider_error", "build", "ignored_files"}
FEEDBACK_BUILD_CHARS = 2000
FEEDBACK_LINT_CHARS = 2000
FEEDBACK_LOGGED = 6000  # of the feedback text, in its `feedback` event


def _revert_note(gone: list[str]) -> str:
    note = ("Your previous change was undone: every file is back as it was at the last green checkpoint, so read "
            "the files again before editing.")
    if gone:
        note += " These files you created no longer exist: " + ", ".join(sorted(gone)[:20]) + "."
    return note


@dataclass
class RunOutcome:
    """A whole run's outcome (read by the reporter and the evals)."""

    run_id: str
    verdict: Verdict
    final_sha: str
    loops: int
    new_tests_passed: int
    new_tests_total: int
    reviewer_approved: bool | None
    paths: RunPaths


@dataclass
class FeatureContext:
    settings: Settings
    llm: LLMClient
    coder: CoderAdapter
    repo: Path
    run_dir: Path
    log: RunLog
    profile: StackProfile
    context: str
    rules: str
    checklist: str  # checklists/standards.md text
    # change impact found the code already does what the problem asks: tests that pass before any change and a green
    # hold-out end the feature without the Coder (runs 20261212-021214 and -095008)
    satisfied_claim: str = ""


@dataclass
class FeatureOutcome:
    feature_id: str
    status: FeatureStatus
    start_sha: str
    end_sha: str
    loops: int
    new_passed: int
    new_total: int
    holdout_passed: int
    holdout_total: int
    reviewer_approved: bool | None
    summary: str  # one line, e.g. the last failure summary's head; used as retry feedback
    dropped_tests: list[str] = field(default_factory=list)  # partial: factory test files removed (unfinished)
    dropped_test_names: list[str] = field(default_factory=list)  # partial: names of the failing tests in them


def _wrong_reason_feedback(wrong: dict[str, str], profile: StackProfile) -> str:
    """Each wrong-reason test with its error and the rule that judged it, so a misjudged test can be seen as one
    (runs 20261211-231516: good tests were rejected as broken by a wrong rule, and rewritten three times)."""
    return render([Finding(
        "wrong_reason", f"{len(wrong)} new test(s) failed for a reason other than the missing feature",
        where=[f"{test_id}: {detail} (judged broken because {wrong_reason_rule(detail, profile)})"
               for test_id, detail in wrong.items()],
        rule="before the feature exists, every new test must fail only because the feature is missing (a missing "
             "module or name, a wrong signature, or a failed assertion); fix the test code, not the feature")])


def _type_error_feedback(errors: list[str]) -> str:
    """New test files the repo's type check rejects for a reason the feature can never fix."""
    return render([Finding(
        "test_types", f"the repository's type check rejects your test files ({len(errors)} error(s))",
        where=errors[:20],
        rule="the build type-checks test files too, with the package's own tsconfig: use only what that package "
             "already has types for. No Node built-ins (node:fs, node:path, process, __dirname) in a browser "
             "package, and no reading the repository's files from a test; test the code's behaviour instead")])


def _not_collected_feedback(r: TestResult, files: list[str], profile: StackProfile) -> str:
    """The new test files did not run (run 20261212-001927: the Test Writer was told only "All tests passed")."""
    places = ", ".join(dict.fromkeys([*profile.test_dirs, *profile.test_globs])) or "(none given)"
    return render([Finding(
        "collect", "the test command ran none of your new tests", where=files,
        rule=f"the test command is `{' '.join(profile.test_cmd)}`; the repository's tests live in: {places}. Put "
             "the new tests where that command runs them, named like the existing tests it runs",
        evidence=error_excerpt(compact_output(r.output or ""), 1200))])


def _best_effort(log: RunLog, what: str, fn, *args):
    """Reporting must never change a run's outcome or mask its real error: log and carry on."""
    try:
        return fn(*args)
    except Exception as exc:
        try:
            log.log(AGENT, "reporter_error", what=what, error=f"{type(exc).__name__}: {exc}")
        except Exception:
            pass
    return None


def _start_reporter(settings: Settings, run_dir: Path) -> subprocess.Popen:
    cmd = [sys.executable, "-m", "factory.reporter", str(run_dir),
           "--interval", str(settings.status_interval_s), "--runs-root", str(settings.runs_root),
           "--team", settings.team_name]
    if settings.status_export_path:
        cmd += ["--export", str(settings.status_export_path)]
    return subprocess.Popen(
        cmd, cwd=PROJECT_ROOT, env=child_env(settings, {}),
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def _stop_reporter(proc: subprocess.Popen) -> None:
    """Kill the reporter's whole process tree (on Windows the venv launcher spawns a child python).

    Nothing is lost: the run writes the final status snapshot itself before stopping it.
    """
    if proc.poll() is None:
        _kill_tree(proc)
    proc.wait(timeout=10)


# --- run_feature helpers -------------------------------------------------------------------


def _feature_title(request: str, feature_id: str) -> str:
    """The first line of the request after `# Feature <id>: `, else the first line without leading #."""
    lines = [line.strip() for line in request.strip().splitlines()]
    first = lines[0] if lines else ""
    prefix = f"# Feature {feature_id}: "
    first = first.removeprefix(prefix)
    return first.lstrip("#").strip() or feature_id


def _one_line(text: str, limit: int = SUMMARY_MAX_CHARS) -> str:
    return " ".join(text.split())[:limit]


def _conflict_note(conflicting: list[str], conflicts: dict[str, tuple[int, list[str]]]) -> str:
    """Tell the Test Writer which of its tests pass only when tests that passed before break."""
    if not conflicting:
        return ""
    lines = [("These new tests contradict tests that already pass. They passed only in a change that broke the "
              "tests listed with them, and fail when those tests pass. The tests that passed before describe "
              "behaviour the task does not ask to change: rewrite these new tests so they agree with them.")]
    for nid in conflicting:
        lines.append(f"- {nid}: passed only when these broke: " + "; ".join(conflicts[nid][1]))
    return "\n".join(lines)


def _conflict_finding(conflicting: list[str], conflicts: dict[str, tuple[int, list[str]]]) -> Finding:
    """Tell the Coder that these target tests contradict tests that passed before, so it stops going back and forth
    between them (run 20261212-005002: five loops between the old order and the new one)."""
    loops = sorted({conflicts[nid][0] for nid in conflicting})
    return Finding("conflict", "these target tests passed only when tests that passed before broke",
                   where=[f"{nid} (passed in loop {conflicts[nid][0]}, which broke: "
                          f"{'; '.join(_test_name(t) for t in conflicts[nid][1][:3])})" for nid in conflicting],
                   rule="the tests that passed before win: keep their behaviour, even if these target tests then "
                        f"fail; do not repeat the change of loop {', '.join(map(str, loops))}")


def _test_name(test_id: str) -> str:
    """`classname::name` -> `name`: all the Coder may hear about a hidden check."""
    return test_id.split("::", 1)[-1]


def _owning_files(test_id: str, files: list[str]) -> set[str]:
    """The repo-relative `files` a test id (`<owner>::<name>`) can belong to; empty when none is recognisable.

    The owner is a file path (jest), a dotted module path, optionally with a class (pytest
    `tests.test_x.TestC`) or a package-qualified class (java `com.acme.FooTest$Inner`). Ambiguity
    (two files of the same basename) returns both: dropping a file too many is the safe side.
    """
    owner = test_id.split("::", 1)[0].replace("\\", "/").split("$", 1)[0]
    parts = owner.split(".")
    found: set[str] = set()
    for rel in files:
        dotted = ".".join(PurePosixPath(rel).with_suffix("").parts)
        if (owner == rel or owner.endswith("/" + rel) or rel.endswith("/" + owner)
                or owner.startswith(rel + " ") or f"/{rel} " in owner):  # jest: "<file> <suite>"
            found.add(rel)
            continue
        for k in range(len(parts), 0, -1):
            prefix = ".".join(parts[:k])
            if dotted == prefix or dotted.endswith("." + prefix):
                found.add(rel)
                break
    return found


def _changed(repo: Path, sha: str, profile: StackProfile) -> list[str]:
    return [p for p in changed_files(repo, sha) if not is_artifact(profile, p)]


def _manifests(paths: list[str], profile: StackProfile) -> list[str]:
    """Changed files whose basename matches a marker in `profile.detect` (package.json, pom.xml, ...)."""
    patterns = [PurePosixPath(p).name for p in profile.detect]
    return [p for p in paths if any(fnmatch.fnmatchcase(PurePosixPath(p).name, pat) for pat in patterns)]


def _rel(repo: Path, files: list[Path]) -> list[str]:
    return [Path(f).relative_to(repo).as_posix() for f in files]


def _copy_tree_files(src_root: Path, dst_root: Path, rels: list[str]) -> None:
    for rel in rels:
        target = dst_root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src_root / rel, target)


def _remove(repo: Path, rels: list[str]) -> None:
    remove_tests([repo / rel for rel in rels])


_PRUNE_DIRS = {".git", "node_modules", ".venv", "venv"}


def _holdout_stem(name: str) -> str | None:
    """The part of a hold-out file name up to and including the hold-out marker, lower-cased, or None without one.

    `date.factory.holdout.test.js` -> `date.factory.holdout`; `test_calc_factory_holdout.py` -> `test_calc_factory_holdout`;
    `CalcFactoryHoldoutTest.java` -> `calcfactoryholdout`. Cutting at the first dot instead would give `date`, which
    names the source file under test.
    """
    lowered = name.lower()
    at = lowered.find(HOLDOUT_MARKER)
    return lowered[:at + len(HOLDOUT_MARKER)] if at >= 0 else None


def _remove_holdout_byproducts(repo: Path, holdout: list[str]) -> None:
    """Delete files named after a hold-out file (`__pycache__/*.pyc`, compiled test classes, ...).

    A by-product's name starts with its hold-out file's name up to and including "holdout". By-products are
    never committed, but they would still let the Coder read the hidden checks. A file git tracks is never a
    by-product and is never deleted here, whatever its name.
    """
    stems = {stem for rel in holdout if (stem := _holdout_stem(PurePosixPath(rel).name))}
    if not stems:
        return
    tracked = {p for p in _git(repo, "ls-files", "-z").split("\0") if p}
    for root, dirs, files in os.walk(repo):
        dirs[:] = [d for d in dirs if d not in _PRUNE_DIRS]
        for name in files:
            if not any(name.lower().startswith(stem) for stem in stems):
                continue
            path = Path(root, name)
            if path.relative_to(repo).as_posix() not in tracked:
                path.unlink(missing_ok=True)


def _static_count(root: Path, rels: list[str], profile: StackProfile) -> int:
    return sum(count_test_decls(profile, (root / rel).read_text(encoding="utf-8")) for rel in rels)


@dataclass
class _Check:
    """The right-reason verdict on one run of freshly written tests."""

    ok: bool
    new_ids: set[str]  # empty when a compile crash was accepted
    wrong: dict[str, str]
    feedback: str


def _check_new_tests(r: TestResult, baseline: TestResult, files: list[str], profile: StackProfile) -> _Check:
    """New tests (set difference against the baseline) must exist and fail only because the feature is
    missing; a build broken only by the new files counts too (spec 5.2.2, 5.2.5)."""
    if r.crashed:
        if compile_crash_right_reason(r.output, files, profile):
            return _Check(True, set(), {}, "")
        crash = findings_of_tests(r, set(), set())
        crash[0].where = files
        return _Check(False, set(), {}, render(crash))
    new_ids = r.ids - baseline.ids
    if not new_ids:
        return _Check(False, set(), {}, _not_collected_feedback(r, files, profile))
    wrong = {
        test_id: r.failures.get(test_id, "")
        for test_id in sorted(new_ids & r.failed)
        if not failed_for_right_reason(r.failures.get(test_id, ""), profile)
    }
    return _Check(not wrong, new_ids, wrong, _wrong_reason_feedback(wrong, profile) if wrong else "")


SUNSET_DOCS_MAX = 5


def sunset_docs_dir(name: str) -> Path:
    """Where the Sunset UI package `name` ships its component docs: node_modules/<name>/agents/components."""
    return Path("node_modules", *name.split("/"), "agents", "components")


def _without_sunset_docs(read_files: list[Path]) -> list[Path]:
    """The Coder's read-only files minus component docs a previous feature added."""
    return [p for p in read_files if "/sunset-ui/agents/components" not in Path(p).as_posix()]


def _coder_tests(repo: Path, visible: list[Path], holdout: list[str]) -> list[Path]:
    """The visible test files the Coder reads (read-only). Never a hold-out file: those were moved to the
    run's stash before this point, and anything named like one is left out as well."""
    hidden = set(holdout)
    return [p for p in visible if p.is_file() and Path(p).relative_to(repo).as_posix() not in hidden
            and HOLDOUT_MARKER not in Path(p).name.lower()]


def drop_test_files(plan: Plan, profile: StackProfile) -> list[str]:
    """Take test files and runner config out of the plan's tasks; return the paths taken out.

    The Test Writer writes the tests, and the Coder may not touch them: a task that names a test file
    makes the Coder write it, and the protected-file check then reverts the whole loop, good changes
    included, in every loop. A task left with no file is dropped, unless no task would remain: then
    the tasks stay, without their test files.
    """
    removed: list[str] = []
    kept = []
    for task in plan.tasks:
        files = [f for f in task.files if not is_protected_path(profile, f)]
        if len(files) < len(task.files):
            removed += [f for f in task.files if is_protected_path(profile, f)]
            task.files = files
            if not files:
                continue  # the task was only about tests
        kept.append(task)
    if kept:
        plan.tasks = kept
    return removed


def sunset_docs(repo: Path, plan: Plan) -> list[Path]:
    """Sunset component docs (installed with the package) whose component the plan mentions, at most 5."""
    name = find_sunset_package(repo)
    if name is None or not (repo / sunset_docs_dir(name)).is_dir():
        return []
    folder = repo / sunset_docs_dir(name)
    text = "\n".join([plan.summary, *plan.acceptance_criteria, *plan.test_plan,
                      *(f"{t.description} {' '.join(t.files)}" for t in plan.tasks)])
    found: list[tuple[int, int, Path]] = []
    for doc in sorted(folder.glob("*.md")):
        parts = [w for w in re.split(r"[-_\s]+", doc.stem) if w]
        if not parts:
            continue
        # an exact component name (DataTable, <Page, date-picker) ranks before a plain word ("the page")
        exact = re.search(r"\b(?:" + re.escape("".join(w.capitalize() for w in parts)) + "|"
                          + re.escape(doc.stem) + r")s?\b", text)
        if exact and not (exact.group(0)[0].isupper() or "-" in exact.group(0)):
            exact = None  # a lowercase one-word hit ("the page") is only a loose match
        loose = re.search(r"\b" + "[\\s_-]?".join(re.escape(w) for w in parts) + r"s?\b", text, re.IGNORECASE)
        match = exact or loose
        if match:
            found.append((0 if exact else 1, match.start(), doc))
    return [doc for _, _, doc in sorted(found, key=lambda f: (f[0], f[1], f[2].name))[:SUNSET_DOCS_MAX]]


def run_feature(fc: FeatureContext, request: str, feature_id: str, index: int, total: int,
                deadline: float, retry_feedback: str | None = None) -> FeatureOutcome:
    """Run one feature on top of the repo's HEAD: baseline, plan, tests (visible + hold-out), fix loop.

    Ends `done` (visible and hold-out green; reviewed, review capped or reviewer unavailable; committed),
    `partial` (a green checkpoint moved; the tree stays there) or `failed` (reset to the start).
    `deadline` is a `_now()` value; the feature stops at it or at `feature_budget_s`, whichever is first.
    An unexpected error resets the tree to the last checkpoint and propagates.
    """
    settings, profile, repo, llm = fc.settings, fc.profile, fc.repo, fc.llm
    started = _now()
    stop_at = min(started + settings.feature_budget_s, deadline)
    tag = f"f{index}/{total}"
    title = _feature_title(request, feature_id)
    junit_dir = fc.run_dir / "junit" / feature_id
    # a retry or resume of the feature keeps the earlier pass's reports: pass2-loop-1.xml next to loop-1.xml
    passes = len(list(junit_dir.glob("*baseline.xml"))) if junit_dir.is_dir() else 0
    junit_prefix = f"pass{passes + 1}-" if passes else ""
    stash = fc.run_dir / "holdout" / feature_id

    def log(kind: str, **fields) -> None:
        fc.log.log(AGENT, kind, feature=feature_id, **fields)

    def tests(name: str) -> TestResult:
        return run_tests(repo, profile, junit_dir / f"{junit_prefix}{name}.xml", settings.test_timeout_s)

    def destructive(base: str | None, stage: str, files: list[str] | None = None, **fields) -> list[guards.GuardHit]:
        """Destructive operations the agents added since `base` (or in new `files`), found before anything runs
        them; logged."""
        if not settings.destructive_guard:
            return []
        hits = guards.scan_files(repo, files) if files is not None else guards.scan_diff(diff_text(repo, base))
        if hits:
            log("destructive_blocked", stage=stage, hits=[h.short() for h in hits], **fields)
        return hits

    start_sha = head(repo)
    checkpoint_sha = start_sha
    loops = 0
    new_ids: set[str] = set()
    new_total = checkpoint_new = 0
    holdout: list[str] = []  # repo-relative paths of the stashed hold-out files
    holdout_passed = holdout_total = 0
    approved: bool | None = None
    checkpoint_result: TestResult | None = None  # the verify result of the tree the checkpoint commit holds
    dropped: list[str] = []  # partial: factory test files removed before the final commit
    dropped_names: list[str] = []
    retired_ids: set[str] = set()  # old tests the fix loop retired: the change replaces what they check

    def outcome(status: FeatureStatus, summary: str) -> FeatureOutcome:
        return FeatureOutcome(feature_id, status, start_sha, head(repo), loops, checkpoint_new, new_total,
                              holdout_passed, holdout_total, approved, _one_line(summary),
                              list(dropped), list(dropped_names))

    env_dirty = False  # an install ran for a working tree that is not committed
    env_sha: str | None = None  # the commit whose manifests the last install matched
    revert_note = ""  # told to the Coder on its next call: what the last revert undid

    def restore(sha: str, why: str) -> None:
        """reset_hard to `sha`; if dependencies were installed for other manifests, install again
        (best-effort, logged) so a reverted dependency can never make a later loop falsely green."""
        nonlocal env_dirty, env_sha, revert_note
        touched: list[str] = []
        if why in _CODER_REVERTS:
            try:  # only for the note: never in the way of the reset
                touched = changed_files(repo, sha)
            except Exception:
                pass
        reset_hard(repo, sha)
        if why in _CODER_REVERTS:
            revert_note = _revert_note([p for p in touched if not (repo / p).exists()])
        stale = env_dirty or (env_sha is not None and env_sha != sha
                              and bool(_manifests(_changed(repo, env_sha, profile), profile)))
        if not stale:
            return
        try:
            ok, _ = install(repo, profile, settings.install_timeout_s)
            error = None
        except Exception as exc:
            ok, error = False, f"{type(exc).__name__}: {exc}"[:500]
        log("reinstall_after_revert", to_sha=sha, reason=why, ok=ok, error=error)
        env_dirty, env_sha = False, sha

    if started > stop_at:  # no time left: do not spend model calls on a feature that cannot run
        log("budget_exceeded", loop=0, where="before_feature", reason="deadline", elapsed_s=0,
            budget_s=settings.feature_budget_s)
        return outcome("failed", "no time left before the run deadline")

    try:
        baseline = tests("baseline")
        known_failing = baseline.failed
        log("baseline", passed=len(baseline.passed), failed=len(baseline.failed), crashed=baseline.crashed,
            empty=baseline.empty, known_failing=sorted(known_failing)[:50])
        if baseline.crashed:
            reset_hard(repo, start_sha)
            return outcome("failed", "baseline crashed")

        plan = make_plan(request, fc.context, llm, settings.json_retries, rules=fc.rules)
        plan.contract = contract_of(request)  # the feature's own contract, never the model's copy of it
        dropped = drop_test_files(plan, profile)
        if dropped:
            log("plan_test_files_dropped", files=dropped, tasks=[t.id for t in plan.tasks])
        plans_dir = fc.run_dir / "plans"
        plans_dir.mkdir(parents=True, exist_ok=True)
        (plans_dir / f"{feature_id}.json").write_text(plan.model_dump_json(indent=2), encoding="utf-8",
                                                      newline="\n")
        log("plan", summary=plan.summary, tasks=[t.id for t in plan.tasks],
            missing_criteria=missing_criteria(request, plan))
        docs = sunset_docs(repo, plan)
        fc.coder.read_files = [*_without_sunset_docs(fc.coder.read_files), *docs]
        fc.coder.test_files = []  # this feature's visible tests are added once they are committed
        if docs:
            log("sunset_docs", files=[p.name for p in docs])

        # --- Test Writer: visible + hold-out files, right-reason checked together in the repo ---
        shutil.rmtree(stash, ignore_errors=True)
        visible: list[Path] = []
        static = False  # new_total is a test_decl count until a verify compiles
        r_vis: TestResult | None = None
        tw_feedback: str | None = None
        example = example_test(repo, profile, near=[f for t in plan.tasks for f in t.files])
        sources = plan_sources(repo, plan, profile)
        related = related_tests(repo, profile, [f for t in plan.tasks for f in t.files], plan.contract,
                                skip=example.split("\n", 1)[0])
        for attempt in range(1, 2 + settings.test_writer_repairs):
            if tw_feedback:
                log("feedback", to="test_writer", attempt=attempt, text=tw_feedback[:FEEDBACK_LOGGED])
            written = write_tests(plan, fc.context, repo, llm, tw_feedback, settings.json_retries, profile, example,
                                  sources, related)
            visible, holdout = written.visible, _rel(repo, written.holdout)
            visible_rel = _rel(repo, visible)
            blocked = destructive(None, "tests", files=visible_rel + holdout, attempt=attempt)
            if blocked:  # the tests never run: removed, and the Test Writer hears why
                remove_tests(visible)
                _remove(repo, holdout)
                holdout = []
                tw_feedback = guards.FEEDBACK_HEAD + guards.format_hits(blocked)
                continue
            # the hold-out is stashed out of the repo for every loop, so its type errors would surface only in the
            # build check at the end (run 20261212-134502): check every new file now, while all are in the repo
            typed = new_test_type_errors(repo, profile, visible_rel + holdout, settings.build_timeout_s) \
                if settings.test_typecheck and settings.build_check else []
            if typed:
                log("tests_type_errors", attempt=attempt, errors=typed[:20])
                remove_tests(visible)
                _remove(repo, holdout)
                holdout = []
                tw_feedback = _type_error_feedback(typed)
                continue
            r = tests(f"tests-{attempt}")
            check = _check_new_tests(r, baseline, visible_rel + holdout, profile)
            r_vis = r
            if check.ok and holdout:
                # Hold-out out of the repo before anything else; the visible tests alone must still be
                # red for the right reason (and give the visible ids).
                _copy_tree_files(repo, stash, holdout)
                _remove(repo, holdout)
                log("holdout_stashed", attempt=attempt, files=holdout)
                _remove_holdout_byproducts(repo, holdout)
                r_vis = tests(f"tests-{attempt}-visible")
                # by-products of the runs (files the hidden checks wrote) must not reach the tests commit
                keep = set(visible_rel)
                _remove(repo, [p for p in _untracked(repo) if p not in keep and not is_artifact(profile, p)])
                _remove_holdout_byproducts(repo, holdout)
                if r.crashed or r_vis.crashed:
                    holdout_total = _static_count(stash, holdout, profile)
                else:
                    holdout_total = len(r.ids - r_vis.ids)
                check = _check_new_tests(r_vis, baseline, visible_rel, profile)
                if check.ok and not r.crashed and not r_vis.crashed and holdout_total == 0:
                    # e.g. a runner whose ids are not file-qualified: the hold-out could never be told apart
                    log("holdout_dropped", attempt=attempt, files=holdout,
                        reason="the hold-out tests have no test ids of their own")
                    shutil.rmtree(stash, ignore_errors=True)
                    holdout = []
            if check.new_ids:
                count = len(check.new_ids)
            else:
                count = _static_count(repo, visible_rel, profile) if check.ok else 0
            log("tests_written", attempt=attempt, files=visible_rel, holdout=holdout, collected=check.ok,
                crashed=r.crashed, new_tests=count)
            if check.wrong:
                log("tests_wrong_reason", attempt=attempt, tests=check.wrong)
            if check.ok:
                new_ids, new_total, static = check.new_ids, count, not check.new_ids
                break
            remove_tests(visible)
            _remove(repo, holdout)
            shutil.rmtree(stash, ignore_errors=True)
            holdout, holdout_total = [], 0
            tw_feedback = check.feedback
        else:
            log("no_valid_tests", attempts=1 + settings.test_writer_repairs)
            visible, holdout, new_ids, new_total, r_vis = [], [], set(), 0, None
        no_valid_tests = not visible
        if visible and not holdout:
            log("no_holdout")
        if new_ids and r_vis is not None and new_ids <= r_vis.passed:
            log("new_tests_already_pass", warning=True, count=new_total)
            if fc.satisfied_claim:
                _copy_tree_files(stash, repo, holdout)
                hr = tests("satisfied")
                h_ids = hr.ids - r_vis.ids
                green = (not hr.crashed and new_ids <= hr.passed and h_ids <= hr.passed
                         and (bool(h_ids) or not holdout) and hr.green_except(known_failing))
                log("satisfied_check", green=green, holdout_passed=len(h_ids & hr.passed), holdout_total=len(h_ids),
                    failed=sorted(hr.failed - known_failing)[:20])
                if green:
                    reset_hard(repo, start_sha)  # the tests prove nothing new: the branch stays as it was
                    shutil.rmtree(stash, ignore_errors=True)
                    new_total, checkpoint_new = len(new_ids), len(new_ids)
                    holdout_total = holdout_passed = len(h_ids)
                    log("already_satisfied", claim=fc.satisfied_claim[:500], new_tests=new_total)
                    return outcome("satisfied", "already satisfied: the code does this before any change; "
                                                + fc.satisfied_claim)
                _remove(repo, holdout)
                _remove_holdout_byproducts(repo, holdout)

        def new_passed(result: TestResult) -> int:
            return len(new_ids & result.passed)

        tests_sha = checkpoint_sha = commit_all(repo, f"factory: {tag} tests: {title}")
        fc.coder.test_files = _coder_tests(repo, visible, holdout)
        checkpoint_new = new_passed(r_vis) if r_vis is not None and new_ids else 0
        checkpoint_result = r_vis
        checklist = fc.checklist
        if fc.rules.strip():
            checklist += "\n\n## Repository and organiser rules\n" + fc.rules.strip()
        log("loop_start", cap=settings.fix_loop_cap, tests_sha=tests_sha, new_tests_total=new_total,
            holdout_total=holdout_total)

        # this loop's findings, rendered for the Coder at the start of the next loop (factory/feedback.py)
        findings: list[Finding] = [Finding("earlier_attempt", f"it failed: {retry_feedback}")] if retry_feedback else []
        findings_fresh = bool(findings)  # new findings since the last render (a provider error keeps the old ones)
        repeats = RepeatCounter()
        repeat = 1
        status: FeatureStatus | None = None
        end_reason = "cap"
        unresolved: list[str] = []
        checkpoint_moved = False  # a loop produced a green checkpoint commit
        checkpoint_loop = 0  # the loop whose result is the current checkpoint
        standards_reverted: set[tuple[str, str]] = set()  # (rule, path) pairs that already cost a revert
        standards_waived: set[str] = set()
        waiver_note = ""
        revision_done = False  # the single mid-run test revision has been used (accepted or rejected)
        reassessed = False  # the single in-loop check of old tests that only the change breaks has been used
        # new test id -> old tests that broke in a reverted loop where that new test passed: a sign that the
        # new test contradicts tests that already pass (run 20261212-005002)
        conflicts: dict[str, tuple[int, list[str]]] = {}
        rejections = 0
        provider_errors = 0  # Coder calls in a row stopped by a model-provider error
        security = SecurityGate(settings, log) if settings.security_check else None

        def revise(loop: int, r: TestResult, note: str = "") -> TestResult | None:
            """One mid-run test revision. Returns the new verify result if accepted, else None (tree reset)."""
            nonlocal tests_sha, checkpoint_sha, checkpoint_new, checkpoint_result, new_ids, new_total
            details = "\n".join(f"- {i}: {r.failures.get(i, '')}" for i in sorted(new_ids & r.failed))
            failures = summarize_failures(r) + "\n\nFailure details of your new tests:\n" + details
            if note:
                failures += "\n\n" + note
            reset_hard(repo, checkpoint_sha)
            try:
                revise_tests(plan, fc.context, repo, llm, visible, failures, diff_text(repo, tests_sha),
                             settings.json_retries, profile)
            except Exception as exc:  # FactoryError or a transient LLM/provider error: the revision is optional
                reset_hard(repo, checkpoint_sha)
                log("tests_revision_rejected", loop=loop, reason=f"{type(exc).__name__}: {exc}"[:500])
                return None
            if destructive(checkpoint_sha, "test_revision", loop=loop):
                reset_hard(repo, checkpoint_sha)
                log("tests_revision_rejected", loop=loop, reason="the destructive-operation guard blocked it")
                return None
            rr = tests(f"revision-{loop}")
            revised_ids = rr.ids - baseline.ids
            if rr.crashed or not revised_ids:
                reason = "revised tests do not collect"
            elif not baseline.passed - retired_ids <= rr.passed:
                reason = "pre-existing tests no longer pass"
            elif len(revised_ids) < new_total:
                reason = f"revision has fewer new tests ({len(revised_ids)}) than the original ({new_total})"
            elif skips := added_skip_markers(repo, checkpoint_sha, profile):
                reason = "revision adds skip/xfail markers: " + "; ".join(skips)[:300]
            else:
                new_ids, new_total = revised_ids, len(revised_ids)
                tests_sha = checkpoint_sha = commit_all(repo, f"factory: {tag} tests revised")
                checkpoint_new, checkpoint_result = new_passed(rr), rr
                log("tests_revised", loop=loop, tests=sorted(new_ids), new_passed=checkpoint_new, sha=tests_sha)
                return rr
            reset_hard(repo, checkpoint_sha)
            log("tests_revision_rejected", loop=loop, reason=reason)
            return None

        def over_budget(loop: int, where: str) -> bool:
            nonlocal end_reason
            now = _now()
            if now <= stop_at:
                return False
            end_reason = "budget"
            reason = "deadline" if deadline < started + settings.feature_budget_s else "feature_budget"
            log("budget_exceeded", loop=loop, where=where, reason=reason, elapsed_s=round(now - started),
                budget_s=settings.feature_budget_s)
            return True

        def visible_green(result: TestResult) -> bool:
            # An empty or crashed run is never green; the new tests must exist and pass, unless the
            # Test Writer explicitly produced no valid tests (then the existing, non-empty suite decides).
            return (not static and not result.empty and result.green_except(known_failing)
                    and new_ids <= result.passed and (bool(new_ids) or no_valid_tests))

        def holdout_check(loop: int, r: TestResult) -> str | None:
            """Copy the hold-out in, run the suite, remove it again. Coder feedback, or None when green."""
            nonlocal holdout_passed, holdout_total
            try:
                _copy_tree_files(stash, repo, holdout)
                hr = tests(f"holdout-{loop}")
            finally:
                # back to exactly the checkpoint: no hold-out file or by-product stays for the Coder or a commit
                _remove(repo, holdout)
                reset_hard(repo, checkpoint_sha)
                _remove_holdout_byproducts(repo, holdout)
            h_ids = hr.ids - r.ids
            failing = sorted(hr.failed - known_failing)
            names = [_test_name(i) for i in failing]
            if hr.crashed:
                holdout_passed = 0
            else:
                holdout_total, holdout_passed = len(h_ids), len(h_ids & hr.passed)
            log("holdout_check", loop=loop, passed=len(hr.passed), failed=len(hr.failed), crashed=hr.crashed,
                failed_names=names, holdout_passed=holdout_passed, holdout_total=holdout_total)
            if hr.crashed:
                if compile_crash_right_reason(hr.output, holdout, profile):
                    symbols = missing_symbols(_clean_text(hr.output), profile)
                    if symbols:
                        return "hidden checks do not compile: missing " + ", ".join(symbols)
                    return "hidden checks do not compile"
                return "hidden checks crash the test run (no usable test report)"
            if failing:
                return f"{len(failing)} hidden checks fail: " + ", ".join(names)
            if not h_ids:
                return "hidden checks did not run"
            return None

        def drop_unfinished_tests() -> bool:
            """A partial feature keeps its code and the factory test files that pass; a visible test file
            with any failing new test is removed and committed, so the delivered branch carries no red
            factory test (and a retry or resume starts from a clean baseline). False when the suite is
            not green afterwards (the caller resets the feature)."""
            nonlocal checkpoint_sha
            present = [p for p in _rel(repo, visible) if (repo / p).is_file()]
            failing = sorted(new_ids - checkpoint_result.passed) if checkpoint_result is not None else []
            if not failing or not present:
                return True
            owners = [_owning_files(i, present) for i in failing]
            # a failing id that no file claims: keep nothing the suite cannot vouch for
            drop = present if any(not o for o in owners) else sorted(set().union(*owners))
            _remove(repo, drop)
            checkpoint_sha = commit_all(repo, f"factory: {feature_id} partial \u2014 drop unfinished tests")
            after = tests("partial-drop")
            green = (not after.crashed and baseline.passed - retired_ids <= after.passed
                     and after.green_except(known_failing))
            reset_hard(repo, checkpoint_sha)  # run by-products out of the tree
            dropped.extend(drop)
            dropped_names.extend(_test_name(i) for i in failing)
            log("partial_drop", files=drop, names=dropped_names[:50], green=green, sha=checkpoint_sha,
                new_passed=checkpoint_new, new_total=new_total)
            return green

        for loop in range(1, settings.fix_loop_cap + 1):
            if over_budget(loop, "before_loop"):
                break
            loops = loop
            budget_hit = False
            provider_error = ""
            if findings_fresh:
                repeat, findings_fresh = repeats.note(findings, loop - 1), False
                seen = repeats.count + len(repeats.earlier)
                gates = {f.gate for f in findings}
                if (settings.stuck_after and seen >= settings.stuck_after
                        and not gates & {"review", "earlier_attempt"}):
                    # the same failure ended this many loops: another Coder call repeats it (run 20261212-005002)
                    end_reason, loops = "stuck", loop - 1  # this loop never called the Coder
                    log("stuck", loop=loop, gates=sorted(gates), times=seen, earlier=repeats.earlier)
                    break
            coder_feedback = "\n\n".join(part for part in (render(findings, repeat, repeats.earlier), revert_note)
                                         if part) or None
            if coder_feedback:
                log("feedback", loop=loop, to="coder", gates=[f.gate for f in findings], repeat=repeat,
                    earlier=repeats.earlier, text=coder_feedback[:FEEDBACK_LOGGED])
            revert_note = ""
            ignored_before = ignored_files(repo)
            for task_index, task in enumerate(plan.tasks):
                if task_index and over_budget(loop, "between_tasks"):
                    budget_hit = True
                    break
                res = fc.coder.run(task, plan, repo, coder_feedback)
                log("coder", loop=loop, task=task.id, ok=res.ok, timed_out=res.timed_out,
                    provider_error=res.provider_error or None, log_tail=res.log_tail[-LOG_TAIL_LOGGED:])
                if res.provider_error:  # the next task would hit the same wall
                    provider_error = res.provider_error
                    break
            # neither the reset to a checkpoint nor a commit touches these, so they go now, whatever happened above
            ignored = new_ignored_sources(repo, ignored_before, profile)
            _remove(repo, ignored)
            if budget_hit:  # half-applied work is discarded by the reset to the last checkpoint below
                break

            if provider_error:  # nothing to verify: the model never answered; the feedback stays as it was
                provider_errors += 1
                restore(checkpoint_sha, "provider_error")
                log("revert", loop=loop, reason="provider_error", error=provider_error, in_a_row=provider_errors,
                    to_sha=checkpoint_sha)
                if provider_errors >= settings.provider_error_cap:
                    end_reason = "provider"
                    break
                wait = max(0.0, min(settings.provider_wait_s, stop_at - _now()))
                log("provider_wait", loop=loop, seconds=round(wait))
                _sleep(wait)
                continue
            provider_errors = 0

            blocked = destructive(checkpoint_sha, "coder", loop=loop)
            if blocked:  # before install or tests run any of it: never run, never committed, never waived
                restore(checkpoint_sha, "destructive")
                findings, findings_fresh = [Finding("destructive", "your change was blocked before it ran",
                                                    evidence=guards.FEEDBACK_HEAD + guards.format_hits(blocked))], True
                log("revert", loop=loop, reason="destructive", to_sha=checkpoint_sha)
                continue

            violations = protected_violations(repo, tests_sha, profile)
            if violations:
                restore(checkpoint_sha, "protected_violation")
                findings, findings_fresh = [Finding("protected", "you changed files that must not change",
                                                    where=violations)], True
                log("revert", loop=loop, reason="protected_violation", violations=violations, to_sha=checkpoint_sha)
                continue

            if ignored:  # the tests would pass here and the delivered branch would miss these files
                restore(checkpoint_sha, "ignored_files")
                findings, findings_fresh = [Finding(
                    "ignored", "you created source files that git ignores", where=ignored,
                    rule="a file that .gitignore matches is never committed, so the delivered code would not have it: "
                         "create it at a path that git does not ignore")], True
                log("revert", loop=loop, reason="ignored_files", files=ignored, to_sha=checkpoint_sha)
                continue

            manifests = _manifests(_changed(repo, checkpoint_sha, profile), profile)
            if manifests:
                env_dirty = True
                ok, install_out = install(repo, profile, settings.install_timeout_s)
                log("reinstall", loop=loop, files=manifests, ok=ok)
                if not ok:
                    restore(checkpoint_sha, "install_failed")
                    findings, findings_fresh = [Finding(
                        "install", f"installing dependencies failed after your change to {', '.join(manifests)}",
                        evidence=error_excerpt(install_out, FEEDBACK_INSTALL_CHARS))], True
                    log("revert", loop=loop, reason="install_failed", files=manifests, to_sha=checkpoint_sha)
                    continue

            r = tests(f"loop-{loop}")
            lint_ok, lint_out = run_lint(repo, settings.lint_cmd or profile.lint_cmd)
            if static and not r.crashed:  # it compiles now: switch to the set-difference count
                new_ids = r.ids - baseline.ids
                new_total, static = len(new_ids), False
            now_new = new_passed(r)
            log("verify", loop=loop, passed=len(r.passed), failed=len(r.failed), crashed=r.crashed,
                lint_ok=lint_ok, new_passed=now_new, new_total=new_total, failed_ids=sorted(r.failed)[:30])

            old_ok = not r.crashed and baseline.passed - retired_ids <= r.passed
            broken = sorted(baseline.passed - retired_ids - r.passed)
            if broken and not r.crashed and lint_ok and now_new >= new_total > 0:
                # the change is complete but for tests that passed before: run once more before it is thrown away
                again = tests(f"loop-{loop}-again")
                if (not again.crashed and baseline.passed - retired_ids <= again.passed
                        and new_passed(again) >= now_new):
                    log("flaky_tests", loop=loop, tests=broken)
                    r, now_new, old_ok, broken = again, new_passed(again), True, []
                    log("verify", loop=loop, passed=len(r.passed), failed=len(r.failed), crashed=r.crashed,
                        lint_ok=lint_ok, new_passed=now_new, new_total=new_total, failed_ids=sorted(r.failed)[:30],
                        after="flaky_tests")
            if (not old_ok and not reassessed and settings.supersede_in_loop and not r.crashed and lint_ok
                    and new_total > 0 and now_new >= new_total and 0 < len(broken) <= settings.supersede_max_tests):
                # every new test passes and only old tests fail: does the change replace what they check?
                reassessed = True
                try:
                    found = reassess_regressions(repo, profile, fc.run_dir, feature_id, request,
                                                 {i: r.failures.get(i, "") for i in broken}, baseline.ids | r.ids,
                                                 llm, settings, fc.log)
                except Exception as exc:  # the check is optional: without it the loop reverts as before
                    log("tests_reassess_failed", loop=loop, error=f"{type(exc).__name__}: {exc}"[:500])
                    found = None
                if found is not None and found.sha:
                    retired_ids |= set(found.retirement.retired)
                    tests_sha = checkpoint_sha = found.sha  # the retirement only; the Coder's change is on top
                    r = tests(f"loop-{loop}-reassessed")
                    now_new = new_passed(r)
                    log("verify", loop=loop, passed=len(r.passed), failed=len(r.failed), crashed=r.crashed,
                        lint_ok=lint_ok, new_passed=now_new, new_total=new_total, failed_ids=sorted(r.failed)[:30],
                        after="tests_superseded")
                    old_ok = not r.crashed and baseline.passed - retired_ids <= r.passed
            if not (old_ok and lint_ok and now_new >= checkpoint_new):
                findings = findings_of_tests(r, new_ids, baseline.passed - retired_ids, known_failing)
                if not lint_ok:
                    findings.append(Finding("lint", "the lint check fails",
                                            evidence=error_excerpt(lint_out, FEEDBACK_LINT_CHARS)))
                if now_new < checkpoint_new:
                    findings.append(Finding("tests", f"only {now_new} target test(s) pass; {checkpoint_new} passed "
                                                     "before this change"))
                findings_fresh = True
                gained = new_ids & r.passed - (checkpoint_result.passed if checkpoint_result is not None else set())
                if broken and gained:  # target tests that pass only with old tests broken: they contradict them
                    for nid in gained:
                        conflicts.setdefault(nid, (loop, broken[:5]))
                    findings.append(_conflict_finding(sorted(gained), conflicts))
                restore(checkpoint_sha, "regression")
                log("revert", loop=loop, reason="regression", old_ok=old_ok, lint_ok=lint_ok,
                    new_passed=now_new, checkpoint_new=checkpoint_new, to_sha=checkpoint_sha)
                continue

            # a later check that rejects this loop also reports the tests of this loop that still fail
            still_failing = [] if visible_green(r) else findings_of_tests(r, new_ids, baseline.passed - retired_ids,
                                                                      known_failing)
            if _changed(repo, checkpoint_sha, profile) and settings.build_check and settings.build_in_loop \
                    and profile.build_cmds:
                # the tests may only read source files as text: an import of a package that is not installed passes
                # them and breaks only the build (run 20261211-222201), so a green loop must also build
                before_build = _dirty(repo)
                built = run_build(repo, profile, settings.build_timeout_s)
                _undo_build_output(repo, before_build)
                if built.status == "failed":
                    restore(checkpoint_sha, "build")
                    findings, findings_fresh = [Finding(
                        "build", "the build fails", where=[" ".join(built.cmd)],
                        rule="the code must build; if it imports a package, add that package to the dependency file",
                        evidence=error_excerpt(built.tail, FEEDBACK_BUILD_CHARS)), *still_failing], True
                    log("revert", loop=loop, reason="build", cmd=built.cmd, tail=built.tail[-500:],
                        excerpt=error_excerpt(built.tail, FEEDBACK_BUILD_CHARS), to_sha=checkpoint_sha)
                    continue
            if _changed(repo, checkpoint_sha, profile):
                hits = scan(repo, checkpoint_sha)
                if hits:  # a failed verify: back to the checkpoint, never committed
                    restore(checkpoint_sha, "secrets")
                    findings, findings_fresh = [Finding(
                        "secrets", "remove these secrets; read them from configuration or the environment instead",
                        evidence=format_hits(hits)), *still_failing], True
                    log("secrets_found", loop=loop, hits=[f"{h.path}:{h.line} ({h.kind})" for h in hits])
                    log("revert", loop=loop, reason="secrets", to_sha=checkpoint_sha)
                    continue
                standards = scan_standards(repo, checkpoint_sha) if settings.standards_check else []
                # advisory on repeat: a (rule, path) that already cost a revert is waived and goes to the Reviewer
                fresh = [h for h in standards if (h.rule, h.path) not in standards_reverted]
                waived = [h for h in standards if (h.rule, h.path) in standards_reverted]
                if fresh:  # same shape as the secrets scan: never committed, the Coder hears what to fix
                    standards_reverted.update((h.rule, h.path) for h in fresh)
                    restore(checkpoint_sha, "standards")
                    findings, findings_fresh = [Finding("standards", "fix these (see rules/)",
                                                        evidence=format_standards(fresh)), *still_failing], True
                    log("standards_found", loop=loop, hits=[f"{h.path}:{h.line} ({h.rule})" for h in fresh])
                    log("revert", loop=loop, reason="standards", to_sha=checkpoint_sha)
                    continue
                if waived:
                    log("standards_waived", loop=loop, hits=[f"{h.path}:{h.line} ({h.rule})" for h in waived])
                    standards_waived.update(f"{h.path} ({h.rule})" for h in waived)
                    waiver_note = ("\n\n## House standards hits waived by the factory\n"
                                   "The automatic standards check flagged these twice and the Coder kept them; judge "
                                   "whether they really break the Potato or Sunset UI rules in the rules folder "
                                   "(require a change only if they do): " + "; ".join(sorted(standards_waived)))
                security_feedback = security.check(repo, checkpoint_sha, loop) if security else None
                if security_feedback:  # same shape again: never committed, the Coder hears what to fix
                    restore(checkpoint_sha, "security")
                    findings, findings_fresh = [Finding("security", "fix these findings",
                                                        evidence=security_feedback), *still_failing], True
                    log("revert", loop=loop, reason="security", to_sha=checkpoint_sha)
                    continue
                checkpoint_sha = commit_all(repo, f"factory: {tag} green after loop {loop}")
                checkpoint_moved, checkpoint_loop = True, loop
                if env_dirty:  # the installed dependencies now match this checkpoint
                    env_dirty, env_sha = False, checkpoint_sha
            checkpoint_new, checkpoint_result = now_new, r
            log("checkpoint", loop=loop, sha=checkpoint_sha, new_passed=now_new)

            conflicting = sorted(i for i in new_ids & r.failed if i in conflicts)
            if (not visible_green(r) and not revision_done and new_total > 0 and _changed(repo, tests_sha, profile)
                    and ((loop >= settings.test_revision_after_loops and now_new == 0) or conflicting)):
                revision_done = True
                if conflicting:
                    log("tests_conflict", loop=loop, tests=conflicting)
                r = revise(loop, r, _conflict_note(conflicting, conflicts)) or r
            if not visible_green(r):
                findings, findings_fresh = findings_of_tests(r, new_ids, baseline.passed - retired_ids,
                                                         known_failing), True
                if still := sorted(i for i in new_ids & r.failed if i in conflicts):  # the revision did not fix them
                    findings.append(_conflict_finding(still, conflicts))
                continue

            if holdout:
                hidden = holdout_check(loop, r)
                if hidden is not None:  # the visible checkpoint stays; the loop goes on
                    findings, findings_fresh = [Finding("holdout", hidden,
                                                        rule="edge and error cases of the same acceptance criteria; "
                                                             "the tests themselves stay hidden")], True
                    continue

            whole_diff = diff_text(repo, start_sha)
            cut = shown_diff(whole_diff)[1]
            if cut:
                log("review_partial", loop=loop, files=cut[:50])
            try:
                result = review(whole_diff, checklist + waiver_note, plan, llm, settings.json_retries,
                                tests=status_line(new_total, holdout_total if holdout else 0, len(known_failing)))
            except Exception as exc:  # a provider outage must not void a verified-green feature
                log("review_unavailable", loop=loop, error=f"{type(exc).__name__}: {exc}"[:500])
                approved, status = None, "done"
                break
            if settings.reviewer_cited_only:  # the narrow reject rule is a gate, not only a prompt line
                result, dropped = cited_only(result)
                if dropped:
                    log("review_uncited_dropped", loop=loop, dropped=dropped, kept=result.required_changes)
            approved = result.approved
            log("review", loop=loop, approved=result.approved, required_changes=result.required_changes)
            if result.approved:
                status = "done"
                break
            rejections += 1
            if rejections >= settings.reviewer_max_rejections:
                unresolved = result.required_changes
                log("review_capped", loop=loop, rejections=rejections, required_changes=unresolved)
                status = "done"
                break
            findings, findings_fresh = [Finding("review", "make these changes",
                                                where=list(result.required_changes))], True

        restore(checkpoint_sha, "loop_end")  # discard anything after the last verified checkpoint
        if status == "done":
            if holdout:
                _copy_tree_files(stash, repo, holdout)
                checkpoint_sha = commit_all(repo, f"factory: {tag} hold-out tests")
                log("holdout_committed", files=holdout)
            checkpoint_sha = commit_all(repo, f"factory: {tag} done: {title}")
            note = f"; unresolved review points: {'; '.join(unresolved)}" if unresolved else ""
            if new_total == 0:  # nothing checks it: delivered, but never reported as done (run 20261211-231516)
                return outcome("partial", f"{UNTESTED} no valid new test checks it (every test set was rejected); "
                                          f"built in {loops} loop(s){note}")
            return outcome("done", f"done after {loops} loop(s){note}")
        if holdout:
            log("holdout_not_committed", reason=end_reason, files=holdout)
        if end_reason == "provider":
            summary = (f"the model provider failed {settings.provider_error_cap} times in a row "
                       "(rate limit or request too large)")
        else:
            last = "; ".join(f"{f.gate}: {f.summary}" + (f" ({f.where[0]})" if f.where else "") for f in findings)
            summary = last or ("feature budget or deadline reached" if end_reason == "budget" else "no progress")
            if end_reason == "stuck":
                summary = f"stuck: the same failure ended {repeats.count + len(repeats.earlier)} loops; {summary}"
        if checkpoint_moved:
            if not drop_unfinished_tests():
                restore(start_sha, "partial_drop_failed")
                checkpoint_sha = start_sha
                dropped.clear()
                dropped_names.clear()
                return outcome("failed", "dropping the unfinished tests left the suite red; the partial work was "
                                         "reset to the feature's start. " + summary)
            # what is delivered is the checkpoint, not the last loop (run 20261212-005002 reported a reverted
            # loop's regression as if it were the result)
            names = "; ".join(dropped_names[:3]) + (" ..." if len(dropped_names) > 3 else "")
            kept = (f"kept loop {checkpoint_loop}: {checkpoint_new} of {new_total} target test(s) pass, tests that "
                    "passed before still pass" + (f"; dropped the unfinished: {names}" if dropped_names else ""))
            return outcome("partial", f"{kept}. Last loop: {summary}")
        restore(start_sha, "feature_failed")
        checkpoint_sha = start_sha
        return outcome("failed", summary)
    except BaseException:
        # never leave a half-applied tree behind: restore the last verified checkpoint, then propagate
        # the ORIGINAL error (a failing reset must not mask it)
        try:
            restore(checkpoint_sha, "error")
        except Exception as reset_exc:
            try:
                log("reset_failed", to_sha=checkpoint_sha, error=f"{type(reset_exc).__name__}: {reset_exc}")
            except Exception:
                pass
        raise
