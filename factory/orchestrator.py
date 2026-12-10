"""The orchestrator: runs the whole pipeline and owns checkpoint / revert-to-green.

Trust model (spec, "What green means"): only the Verifier decides pass/fail. The
working tree is only ever left at a checkpoint that was verified green for the old
tests and at least as good as the previous checkpoint for the new tests; every
other state is reverted with `reset_hard`.
"""

import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from factory.agents.analyst import build_context, example_test
from factory.agents.planner import make_plan
from factory.agents.reviewer import review
from factory.agents.test_writer import remove_tests, revise_tests, write_tests
from factory.coders import get_coder
from factory.coders.base import CoderAdapter, _kill_tree, child_env
from factory.config import Settings
from factory.errors import FactoryError
from factory.events import RunLog
from factory.llm import LLMClient, ProxyLLM, preflight
from factory.reporter import write_report, write_status
from factory.stacks import BUILTIN, StackProfile, with_test_cmd
from factory.verifier import (
    TestResult,
    added_skip_markers,
    failed_for_right_reason,
    is_build_artifact,
    protected_violations,
    run_lint,
    run_tests,
    summarize_failures,
)
from factory.workspace import (
    RunPaths,
    changed_files,
    commit_all,
    create_run,
    diff_text,
    head,
    new_run_id,
    reset_hard,
    snapshot,
)

AGENT = "orchestrator"
_now = time.monotonic  # patched in tests
PROJECT_ROOT = Path(__file__).resolve().parent.parent

Verdict = Literal["full_green", "partial", "baseline_red", "no_progress", "error"]


@dataclass
class RunOutcome:
    run_id: str
    verdict: Verdict
    final_sha: str
    loops: int
    new_tests_passed: int
    new_tests_total: int
    reviewer_approved: bool | None
    paths: RunPaths


def _modules(repo: Path, files: list[Path]) -> set[str]:
    """Dotted module names as they appear in junit classnames (`tests.test_factory_x`)."""
    return {Path(f).relative_to(repo).with_suffix("").as_posix().replace("/", ".") for f in files}


def _new_ids(ids: set[str], modules: set[str]) -> set[str]:
    def belongs(test_id: str) -> bool:
        classname = test_id.split("::", 1)[0]
        return any(classname == m or classname.startswith(m + ".") for m in modules)

    return {i for i in ids if belongs(i)}


def _wrong_reason_feedback(wrong: dict[str, str]) -> str:
    lines = "\n".join(f"- {test_id}: {detail}" for test_id, detail in wrong.items())
    return (
        "These new tests failed for the WRONG reason: the test code itself is broken (bad setup, wrong "
        "argument types, or a mistake unrelated to the missing feature). Fix the test code, not the feature. "
        "Before the feature exists every test must fail only with AttributeError, ImportError, a "
        "wrong-signature TypeError or a failed assert.\n" + lines
    )


def _stopgap_profile(settings: Settings) -> StackProfile:
    """The python-pytest profile, or with `settings.test_cmd` as its command (a `--junitxml={junit}` flag is
    appended when the override names no `{junit}`). Replaced by the stack resolver in a later task."""
    profile = BUILTIN["python-pytest"]
    if not settings.test_cmd:
        return profile
    cmd = list(settings.test_cmd)
    if not any("{junit}" in token for token in cmd):
        cmd.append("--junitxml={junit}")
    return with_test_cmd(profile, cmd)


def _changed_since(repo: Path, sha: str) -> list[str]:
    return [p for p in changed_files(repo, sha) if not is_build_artifact(p)]


def _end_fields(outcome: RunOutcome) -> dict:
    return {
        "run_id": outcome.run_id,
        "verdict": outcome.verdict,
        "final_sha": outcome.final_sha,
        "loops": outcome.loops,
        "new_tests_passed": outcome.new_tests_passed,
        "new_tests_total": outcome.new_tests_total,
        "reviewer_approved": outcome.reviewer_approved,
    }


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

    Nothing is lost: `run_pipeline` writes the final status snapshot itself before stopping it.
    """
    if proc.poll() is None:
        _kill_tree(proc)
    proc.wait(timeout=10)


def _error_outcome(run_id: str, paths: RunPaths, events: list[dict]) -> RunOutcome:
    loops = max((e["loop"] for e in events if isinstance(e.get("loop"), int)), default=0)
    total = next((e["new_tests_total"] for e in events if e.get("kind") == "loop_start"), 0)
    try:
        sha = head(paths.repo)
    except Exception:
        sha = ""
    return RunOutcome(run_id, "error", sha, loops, 0, total, None, paths)


def run_pipeline(
    request_path: Path,
    settings: Settings,
    llm: LLMClient | None = None,
    coder: CoderAdapter | None = None,
    run_id: str | None = None,
    start_reporter: bool = True,
) -> RunOutcome:
    if llm is None or coder is None:
        preflight(settings)  # fail fast, before any run directory exists
    run_id = run_id or new_run_id(request_path)
    pristine_before = snapshot(settings.target_repo)
    paths = create_run(settings.target_repo, settings.runs_root, run_id)
    log = RunLog(paths.events)
    llm = llm or ProxyLLM(settings, log)
    coder = coder or get_coder(settings, log)
    reporter = _best_effort(log, "start", _start_reporter, settings, paths.run_dir) if start_reporter else None

    try:
        try:
            outcome = _execute(request_path, settings, llm, coder, run_id, paths, log, pristine_before)
        except Exception as exc:
            log.log(AGENT, "run_end", run_id=run_id, verdict="error", error=f"{type(exc).__name__}: {exc}")
            _best_effort(log, "report", lambda: write_report(paths, _error_outcome(run_id, paths, log.read()),
                                                              log.read()))
            raise
        finally:
            pristine_changed = snapshot(settings.target_repo) != pristine_before
            if pristine_changed:
                log.log(AGENT, "pristine_changed", target_repo=str(settings.target_repo))
        if pristine_changed:
            outcome.verdict = "error"
        log.log(AGENT, "run_end", **_end_fields(outcome))
        _best_effort(log, "report", lambda: write_report(paths, outcome, log.read()))
        return outcome
    finally:
        # final snapshot, includes run_end
        _best_effort(log, "status", write_status, paths.run_dir, settings.runs_root)
        if reporter is not None:
            _best_effort(log, "stop", _stop_reporter, reporter)


def _execute(
    request_path: Path,
    settings: Settings,
    llm: LLMClient,
    coder: CoderAdapter,
    run_id: str,
    paths: RunPaths,
    log: RunLog,
    pristine_before: tuple[str, str],
) -> RunOutcome:
    repo = paths.repo
    profile = _stopgap_profile(settings)
    started = _now()
    log.log(AGENT, "run_start", run_id=run_id, request=str(request_path), target_repo=str(settings.target_repo),
            pristine_sha=pristine_before[0])
    request = Path(request_path).read_text(encoding="utf-8")

    def outcome(verdict: Verdict, loops: int, new_passed: int, new_total: int,
                approved: bool | None) -> RunOutcome:
        return RunOutcome(run_id, verdict, head(repo), loops, new_passed, new_total, approved, paths)

    context = build_context(repo, llm, settings.runs_root / ".context-cache", profile)
    paths.context.write_text(context, encoding="utf-8", newline="\n")
    log.log(AGENT, "context", chars=len(context))

    baseline = run_tests(repo, profile, paths.run_dir / "junit-baseline.xml", settings.test_timeout_s)
    log.log(AGENT, "baseline", passed=len(baseline.passed), failed=len(baseline.failed),
            crashed=baseline.crashed, all_green=baseline.all_green)
    if not baseline.all_green or baseline.empty:  # a zero-test baseline proceeds only from the v2 resolver on
        return outcome("baseline_red", 0, 0, 0, None)

    base_sha = head(repo)
    plan = make_plan(request, context, llm, settings.json_retries)
    paths.plan.write_text(plan.model_dump_json(indent=2), encoding="utf-8", newline="\n")
    log.log(AGENT, "plan", summary=plan.summary, tasks=[t.id for t in plan.tasks])

    # Test Writer: new tests must be collected (not crashed) before the loop starts.
    feedback: str | None = None
    files: list[Path] = []
    new_ids: set[str] = set()
    r: TestResult | None = None
    for attempt in range(1, 2 + settings.test_writer_repairs):
        written = write_tests(plan, context, repo, llm, feedback, settings.json_retries, profile,
                              example_test(repo, profile))
        remove_tests(written.holdout)  # hold-out handling arrives with the v2 feature loop
        files = written.visible
        r = run_tests(repo, profile, paths.run_dir / f"junit-tests-{attempt}.xml",
                      settings.test_timeout_s)
        modules = _modules(repo, files)
        new_ids = _new_ids(r.passed | r.failed, modules)
        collected = bool(new_ids) and not r.crashed
        log.log(AGENT, "tests_written", attempt=attempt, files=[p.relative_to(repo).as_posix() for p in files],
                collected=collected, crashed=r.crashed, new_tests=len(new_ids))
        wrong = {
            test_id: r.failures.get(test_id, "")
            for test_id in sorted(new_ids & r.failed)
            if not failed_for_right_reason(r.failures.get(test_id, ""), profile)
        } if collected else {}
        if wrong:
            log.log(AGENT, "tests_wrong_reason", attempt=attempt, tests=wrong)
        if collected and not wrong:
            break
        remove_tests(files)
        feedback = _wrong_reason_feedback(wrong) if wrong else summarize_failures(r)
    else:
        log.log(AGENT, "no_valid_tests", attempts=1 + settings.test_writer_repairs)
        files, new_ids = [], set()
    new_total = len(new_ids)
    if new_ids and r is not None and new_ids <= r.passed:
        log.log(AGENT, "new_tests_already_pass", warning=True, count=new_total)

    def new_passed(result: TestResult) -> int:
        return len(new_ids & result.passed)

    tests_sha = commit_all(repo, "factory: tests")
    checkpoint_sha, checkpoint_new = tests_sha, (new_passed(r) if r is not None and new_ids else 0)
    checklist = settings.checklist.read_text(encoding="utf-8")
    log.log(AGENT, "loop_start", cap=settings.fix_loop_cap, tests_sha=tests_sha, new_tests_total=new_total)

    feedback = None
    verdict: Verdict | None = None
    approved: bool | None = None
    loops = 0
    checkpoint_moved = False  # a loop produced a green checkpoint commit
    revision_done = False  # the single mid-run test revision has been used (accepted or rejected)

    def revise(loop: int, r: TestResult) -> TestResult | None:
        """One mid-run test revision. Returns the new verify result if accepted, else None (tree reset)."""
        nonlocal tests_sha, checkpoint_sha, checkpoint_new, new_ids, new_total
        details = "\n".join(f"- {i}: {r.failures.get(i, '')}" for i in sorted(new_ids & r.failed))
        failures = summarize_failures(r) + "\n\nFailure details of your new tests:\n" + details
        reset_hard(repo, checkpoint_sha)
        try:
            revise_tests(plan, context, repo, llm, files, failures, diff_text(repo, tests_sha), settings.json_retries,
                         profile)
        except Exception as exc:  # FactoryError or a transient LLM/provider error: the revision is optional
            reset_hard(repo, checkpoint_sha)
            log.log(AGENT, "tests_revision_rejected", loop=loop, reason=f"{type(exc).__name__}: {exc}"[:500])
            return None
        rr = run_tests(repo, profile, paths.run_dir / f"junit-revision-{loop}.xml", settings.test_timeout_s)
        revised_ids = _new_ids(rr.passed | rr.failed, modules)
        if rr.crashed or not revised_ids:
            reason = "revised tests do not collect"
        elif not baseline.passed <= rr.passed:
            reason = "pre-existing tests no longer pass"
        elif len(revised_ids) < new_total:
            reason = f"revision has fewer new tests ({len(revised_ids)}) than the original ({new_total})"
        elif skips := added_skip_markers(repo, checkpoint_sha, profile):
            reason = "revision adds skip/xfail markers: " + "; ".join(skips)[:300]
        else:
            new_ids, new_total = revised_ids, len(revised_ids)
            tests_sha = checkpoint_sha = commit_all(repo, "factory: tests revised")
            checkpoint_new = new_passed(rr)
            log.log(AGENT, "tests_revised", loop=loop, tests=sorted(new_ids), new_passed=checkpoint_new,
                    sha=tests_sha)
            return rr
        reset_hard(repo, checkpoint_sha)
        log.log(AGENT, "tests_revision_rejected", loop=loop, reason=reason)
        return None

    def over_budget(loop: int, where: str) -> bool:
        elapsed = _now() - started
        if elapsed <= settings.feature_budget_s:
            return False
        log.log(AGENT, "budget_exceeded", loop=loop, where=where, elapsed_s=round(elapsed),
                budget_s=settings.feature_budget_s)
        return True

    try:
        for loop in range(1, settings.fix_loop_cap + 1):
            if over_budget(loop, "before_loop"):
                break
            loops = loop
            budget_hit = False
            for index, task in enumerate(plan.tasks):
                if index and over_budget(loop, "between_tasks"):
                    budget_hit = True
                    break
                res = coder.run(task, plan, repo, feedback)
                log.log(AGENT, "coder", loop=loop, task=task.id, ok=res.ok, timed_out=res.timed_out,
                        log_tail=res.log_tail[-500:])
            if budget_hit:  # half-applied work is discarded by the reset to the last checkpoint below
                break

            violations = protected_violations(repo, tests_sha, profile)
            if violations:
                reset_hard(repo, checkpoint_sha)
                feedback = "Protected files changed: " + "; ".join(violations)
                log.log(AGENT, "revert", loop=loop, reason="protected_violation", violations=violations,
                        to_sha=checkpoint_sha)
                continue

            r = run_tests(repo, profile, paths.run_dir / f"junit-loop-{loop}.xml", settings.test_timeout_s)
            lint_ok, lint_out = run_lint(repo, settings.lint_cmd)
            now_new = new_passed(r)
            log.log(AGENT, "verify", loop=loop, passed=len(r.passed), failed=len(r.failed), crashed=r.crashed,
                    lint_ok=lint_ok, new_passed=now_new, new_total=new_total, failed_ids=sorted(r.failed)[:30])

            old_ok = not r.crashed and baseline.passed <= r.passed
            if old_ok and lint_ok and now_new >= checkpoint_new:
                if _changed_since(repo, checkpoint_sha):
                    checkpoint_sha = commit_all(repo, f"factory: green after loop {loop}")
                    checkpoint_moved = True
                checkpoint_new = now_new
                log.log(AGENT, "checkpoint", loop=loop, sha=checkpoint_sha, new_passed=now_new)
                if (not r.all_green and not revision_done and loop >= settings.test_revision_after_loops
                        and now_new == 0 and new_total > 0 and _changed_since(repo, tests_sha)):
                    revision_done = True
                    r = revise(loop, r) or r
                if r.all_green:
                    try:
                        result = review(diff_text(repo, base_sha), checklist, plan, llm, settings.json_retries)
                    except Exception as exc:  # a provider outage must not void a verified-green run
                        log.log(AGENT, "review_unavailable", loop=loop, error=f"{type(exc).__name__}: {exc}"[:500])
                        approved = None
                        verdict = "full_green"
                        break
                    approved = result.approved
                    log.log(AGENT, "review", loop=loop, approved=result.approved,
                            required_changes=result.required_changes)
                    if result.approved:
                        verdict = "full_green"
                        break
                    feedback = "Reviewer requires: " + "; ".join(result.required_changes)
                    continue
                feedback = summarize_failures(r)
            else:
                feedback = summarize_failures(r)
                if not lint_ok:
                    feedback += f"\nLint failed:\n{lint_out}"
                reset_hard(repo, checkpoint_sha)
                log.log(AGENT, "revert", loop=loop, reason="regression", old_ok=old_ok, lint_ok=lint_ok,
                        new_passed=now_new, checkpoint_new=checkpoint_new, to_sha=checkpoint_sha)

    except BaseException:
        # never leave a half-applied tree behind: restore the last verified checkpoint, then propagate
        # the ORIGINAL error (a failing reset must not mask it)
        try:
            reset_hard(repo, checkpoint_sha)
        except Exception as reset_exc:
            log.log(AGENT, "reset_failed", to_sha=checkpoint_sha, error=f"{type(reset_exc).__name__}: {reset_exc}")
        raise
    reset_hard(repo, checkpoint_sha)
    if verdict is None:
        verdict = "partial" if checkpoint_moved else "no_progress"
    return outcome(verdict, loops, checkpoint_new, new_total, approved)
