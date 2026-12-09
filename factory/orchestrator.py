"""The orchestrator: runs the whole pipeline and owns checkpoint / revert-to-green.

Trust model (spec, "What green means"): only the Verifier decides pass/fail. The
working tree is only ever left at a checkpoint that was verified green for the old
tests and at least as good as the previous checkpoint for the new tests; every
other state is reverted with `reset_hard`.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from factory.agents.analyst import build_context
from factory.agents.planner import make_plan
from factory.agents.reviewer import review
from factory.agents.test_writer import remove_tests, write_tests
from factory.coders import get_coder
from factory.coders.base import CoderAdapter
from factory.config import Settings
from factory.events import RunLog
from factory.llm import LLMClient, ProxyLLM, preflight
from factory.verifier import (
    TestResult,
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


def run_pipeline(
    request_path: Path,
    settings: Settings,
    llm: LLMClient | None = None,
    coder: CoderAdapter | None = None,
    run_id: str | None = None,
) -> RunOutcome:
    if llm is None or coder is None:
        preflight(settings)  # fail fast, before any run directory exists
    run_id = run_id or new_run_id(request_path)
    pristine_before = snapshot(settings.target_repo)
    paths = create_run(settings.target_repo, settings.runs_root, run_id)
    log = RunLog(paths.events)
    llm = llm or ProxyLLM(settings, log)
    coder = coder or get_coder(settings, log)

    try:
        outcome = _execute(request_path, settings, llm, coder, run_id, paths, log, pristine_before)
    except Exception as exc:
        log.log(AGENT, "run_end", run_id=run_id, verdict="error", error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        pristine_changed = snapshot(settings.target_repo) != pristine_before
        if pristine_changed:
            log.log(AGENT, "pristine_changed", target_repo=str(settings.target_repo))
    if pristine_changed:
        outcome.verdict = "error"
    log.log(AGENT, "run_end", **_end_fields(outcome))
    return outcome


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
    log.log(AGENT, "run_start", run_id=run_id, request=str(request_path), target_repo=str(settings.target_repo),
            pristine_sha=pristine_before[0])
    request = Path(request_path).read_text(encoding="utf-8")

    def outcome(verdict: Verdict, loops: int, new_passed: int, new_total: int,
                approved: bool | None) -> RunOutcome:
        return RunOutcome(run_id, verdict, head(repo), loops, new_passed, new_total, approved, paths)

    context = build_context(repo, llm, settings.runs_root / ".context-cache")
    paths.context.write_text(context, encoding="utf-8", newline="\n")
    log.log(AGENT, "context", chars=len(context))

    baseline = run_tests(repo, settings.test_cmd, paths.run_dir / "junit-baseline.xml", settings.coder_timeout_s)
    log.log(AGENT, "baseline", passed=len(baseline.passed), failed=len(baseline.failed),
            crashed=baseline.crashed, all_green=baseline.all_green)
    if not baseline.all_green:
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
        files = write_tests(plan, context, repo, llm, feedback, settings.json_retries)
        r = run_tests(repo, settings.test_cmd, paths.run_dir / f"junit-tests-{attempt}.xml",
                      settings.coder_timeout_s)
        modules = _modules(repo, files)
        new_ids = _new_ids(r.passed | r.failed, modules)
        collected = bool(new_ids) and not r.crashed
        log.log(AGENT, "tests_written", attempt=attempt, files=[p.relative_to(repo).as_posix() for p in files],
                collected=collected, crashed=r.crashed, new_tests=len(new_ids))
        if collected:
            break
        remove_tests(files)
        feedback = summarize_failures(r)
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
    for loop in range(1, settings.fix_loop_cap + 1):
        loops = loop
        for task in plan.tasks:
            res = coder.run(task, plan, repo, feedback)
            log.log(AGENT, "coder", loop=loop, task=task.id, ok=res.ok, timed_out=res.timed_out,
                    log_tail=res.log_tail[-500:])

        violations = protected_violations(repo, tests_sha)
        if violations:
            reset_hard(repo, checkpoint_sha)
            feedback = "Protected files changed: " + "; ".join(violations)
            log.log(AGENT, "revert", loop=loop, reason="protected_violation", violations=violations,
                    to_sha=checkpoint_sha)
            continue

        r = run_tests(repo, settings.test_cmd, paths.run_dir / f"junit-loop-{loop}.xml", settings.coder_timeout_s)
        lint_ok, lint_out = run_lint(repo, settings.lint_cmd)
        now_new = new_passed(r)
        log.log(AGENT, "verify", loop=loop, passed=len(r.passed), failed=len(r.failed), crashed=r.crashed,
                lint_ok=lint_ok, new_passed=now_new, new_total=new_total)

        old_ok = not r.crashed and baseline.passed <= r.passed
        if old_ok and lint_ok and now_new >= checkpoint_new:
            if _changed_since(repo, checkpoint_sha):
                checkpoint_sha = commit_all(repo, f"factory: green after loop {loop}")
            checkpoint_new = now_new
            log.log(AGENT, "checkpoint", loop=loop, sha=checkpoint_sha, new_passed=now_new)
            if r.all_green:
                result = review(diff_text(repo, base_sha), checklist, plan, llm, settings.json_retries)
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

    reset_hard(repo, checkpoint_sha)
    if verdict is None:
        verdict = "partial" if checkpoint_sha != tests_sha else "no_progress"
    return outcome(verdict, loops, checkpoint_new, new_total, approved)
