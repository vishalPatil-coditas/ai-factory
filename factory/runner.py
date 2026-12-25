"""The run-level loop: problem + repo -> features -> per-feature pipeline -> delivered branch.

Order (spec 5.1): intake, run copy, stack, context and rules, Manager, questions, then each feature in turn on top
of the last green commit, a retry pass, the verdict, the pristine check, `run_end`, the report and the final status.
State goes to `run_dir/state.json` after every step so `resume_run` can continue where a run stopped.

Everything that was built as a separate stage (stack resolution, Analyst, Manager, questions, `run_feature`) is reached
through `RunHooks`, so the loop is tested with fakes and the real stages are imported only by `_default_hooks`.
"""

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, get_args

from factory import approval, trail
from factory.agents.manager import feature_request, manager_rules
from factory.changes import change_problem, next_number, pending_changes, planned_changes, renumber, replan_problem
from factory.code_sources import source_excerpts
from factory.coders import get_coder
from factory.coders.base import CoderAdapter
from factory.config import Settings
from factory.errors import FactoryError
from factory.events import RunLog
from factory.floor import start_floor
from factory.guards import scrub_process_env
from factory.fsutil import write_atomic
from factory.intake import deliver_branch, delivery_branch, push_branch, push_target, redact_url, resolve_repo
from factory.ledger import event_warnings, ledger_sections, pr_body
from factory.llm import LLMClient, ProxyLLM, preflight
from factory.orchestrator import UNTESTED, FeatureOutcome, _best_effort, _start_reporter, _stop_reporter
from factory.reporter import (
    _duration, _test_quality_lines, build_status, delivery_info, delivery_lines, human_input_line, write_status,
)
from factory.questions import ANSWERS_FILE, QUESTIONS_FILE, read_answers
from factory.schemas import Feature, ManagerPlan, Question
from factory.ship import ShipInput, github_repo
from factory.sizes import apply_size, feature_limit, too_big
from factory.spec import (
    EARLIER_HEADING, NOT_APPROVED, approved_text, commit_spec, earlier_specs, render_spec, spec_file,
)
from factory.stacks import SPEC_SUFFIX
from factory.state import FeatureState, RunState, load_state, save_state
from factory.status_push import push_status
from factory.supersede import INITIAL, ImpactInput
from factory.browser import check_app
from factory.issues import poll as poll_issues
from factory.services import ensure as ensure_services
from factory.verifier import BuildResult, run_lint
from factory.workspace import RunPaths, create_run, head, new_run_id, reset_hard, run_paths, snapshot

AGENT = "orchestrator"
_now = time.monotonic  # patched in tests
_sleep = time.sleep  # patched in tests
ISSUE_POLL_S = 60  # while waiting for new GitHub issues after the last feature
PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"

Verdict = Literal["full_green", "partial", "no_progress", "stack_unknown", "error", "already_satisfied", "needs_input"]
VERDICTS = get_args(Verdict)
OVERRIDE_KEYS = ("coder", "stack", "test_cmd", "push", "merge", "deploy", "ask_questions", "approval", "team_name",
                 "push_target", "size")  # settable per run from the CLI
BASELINE_IDS_FILE = "baseline-ids.json"  # only with the approval step: a new plan is checked against these tests
ANSWERS_USED_FILE = "answers-used.json"  # what the feature requests were built with, and which were assumed


def apply_overrides(settings: Settings, overrides: dict[str, Any]) -> None:
    """Apply per-run settings overrides (this run only; factory.toml is untouched). Unknown keys are ignored.
    The size goes first: it beats factory.toml, and a flag given for one of its settings beats the size."""
    apply_size(settings, overrides.get("size", settings.size))
    for key in OVERRIDE_KEYS:
        if key in overrides:
            setattr(settings, key, overrides[key])


@dataclass
class RunOutcome:
    run_id: str
    verdict: Verdict
    final_sha: str
    features: list[FeatureState]
    paths: RunPaths
    delivery_branch: str
    note: str = ""  # why the run stopped, when a person has to start it differently


def _no_build_check(repo: Path, profile: Any, settings: Settings) -> BuildResult:
    return BuildResult("not_checked", [], "")


def _no_build_search(repo: Path, profile: Any, settings: Settings) -> None:
    return None  # fakes: leave the profile's build commands alone


def _no_ship(inp: ShipInput) -> None:
    return None


def _no_assess(inp: ImpactInput) -> None:
    return None


@dataclass
class RunHooks:
    """The stages of a run. Real ones come from `_default_hooks`; tests pass fakes."""

    resolve_stack: Callable[..., Any]  # (repo, settings, llm, log, run_dir, ask) -> StackResolution
    build_context: Callable[..., str]  # (repo, llm, cache_dir, profile) -> CONTEXT.md text
    collect_rules: Callable[..., str]  # (repo, rules_dir) -> RULES.md text
    example_test: Callable[..., str]  # (repo, profile, max_lines) -> one existing test file; embedded by build_context
    make_features: Callable[..., ManagerPlan]  # (problem, context, rules, llm, retries, max_features)
    run_feature: Callable[..., Any]  # (fc, request, feature_id, index, total, deadline, retry_feedback) -> outcome
    post_questions: Callable[..., None]  # (run_dir, questions, log)
    wait_for_answers: Callable[..., Any]  # (run_dir, questions, timeout_s, log) -> AnswerSet
    make_feature_context: Callable[..., Any]  # FeatureContext(**fields)
    stack_unknown_error: type[BaseException]  # raised by resolve_stack when no test command can be found
    # the delivery end; the defaults do nothing, so fakes need not know about them
    build_check: Callable[..., BuildResult] = _no_build_check  # (repo, profile, settings) -> BuildResult
    # (repo, profile, settings) -> (build commands that build the original code, why none) or None
    find_builds: Callable[..., Any] = _no_build_search
    ship: Callable[[ShipInput], Any] = _no_ship  # the GitHub steps (PR, review, checks, merge, deploy)
    assess_change: Callable[[ImpactInput], Any] = _no_assess  # additive or modifying; retires superseded tests
    # (run_dir, digest, timeout_s, log) -> Decision; the default is the real one, so no fake approves by accident
    wait_for_decision: Callable[..., approval.Decision] = approval.wait_for_decision


def _default_hooks() -> RunHooks:
    from factory import questions
    from factory.agents import analyst, manager
    from factory.orchestrator import FeatureContext, run_feature
    from factory.ship import deliver
    from factory.stack_setup import StackUnknown, resolve_stack
    from factory.supersede import assess
    from factory.verifier import check_builds, run_build

    return RunHooks(
        resolve_stack=resolve_stack,
        build_context=analyst.build_context,
        collect_rules=analyst.collect_rules,
        example_test=analyst.example_test,
        make_features=manager.make_features,
        run_feature=run_feature,
        post_questions=questions.post_questions,
        wait_for_answers=questions.wait_for_answers,
        make_feature_context=FeatureContext,
        stack_unknown_error=StackUnknown,
        build_check=lambda repo, profile, settings: run_build(repo, profile, settings.build_timeout_s),
        find_builds=lambda repo, profile, settings: check_builds(repo, profile, settings.build_timeout_s),
        ship=deliver,
        assess_change=assess,
    )


@dataclass
class _Session:
    settings: Settings
    llm: LLMClient
    coder: CoderAdapter
    hooks: RunHooks
    paths: RunPaths
    log: RunLog
    state: RunState
    pristine: Path
    pristine_before: tuple[str, str]
    deadline: float
    problem: str = ""
    plan: ManagerPlan | None = None
    answers: dict[str, str] = field(default_factory=dict)
    context: str = ""
    rules: str = ""
    delivered_sha: str = ""
    pushed_sha: str = ""
    resumed_with_feedback: set[str] = field(default_factory=set)
    stop_note: str = ""  # the outcome's note
    stop_verdict: str = ""  # set when setup ends the run on purpose (a problem that does not match the code)
    issues_since: float = 0.0  # GitHub issues opened from this time on are new (the run's first start)
    # feature id -> (feature, the plan it came from, the answers for that plan); change requests add to it
    feature_plans: dict[str, tuple[Feature, ManagerPlan, dict[str, str]]] = field(default_factory=dict)


# ---- run_problem / resume_run ----

def run_problem(
    problem_path: Path,
    repo_source: str,
    settings: Settings,
    ref: str | None = None,
    llm: LLMClient | None = None,
    coder: CoderAdapter | None = None,
    run_id: str | None = None,
    start_reporter: bool = True,
    hooks: RunHooks | None = None,
    overrides: dict[str, Any] | None = None,
) -> RunOutcome:
    """`overrides` are the CLI flags already applied to `settings`; they are saved so `resume_run` re-applies them."""
    problem_path = Path(problem_path)
    budget_s = _budget_s(settings)
    if llm is None or coder is None:
        preflight(settings)  # fail fast, before any run directory exists
    try:
        problem = problem_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise FactoryError(f"cannot read the problem file {problem_path}: {exc}") from exc
    hooks = hooks or _default_hooks()
    run_id = run_id or new_run_id(problem_path)

    pristine = resolve_repo(repo_source, settings.workspace_root, ref)
    pristine_before = snapshot(pristine.path)
    paths = create_run(pristine.path, settings.runs_root, run_id, settings.git_name, settings.git_email)
    write_atomic(paths.problem, problem)
    log = RunLog(paths.events)
    start_sha = head(paths.repo)
    state = RunState(
        run_id=run_id, problem_path=str(problem_path), repo_source=redact_url(repo_source), pristine=str(pristine.path),
        url=pristine.url, ref=ref, start_sha=start_sha, last_green_sha=start_sha, size=settings.size,
        overrides={k: v for k, v in (overrides or {}).items() if k in OVERRIDE_KEYS},
    )
    log.log(AGENT, "run_start", run_id=run_id, problem=str(problem_path), repo_source=redact_url(repo_source),
            pristine_sha=start_sha, team=settings.team_name)
    llm = llm or ProxyLLM(settings, log)
    coder = coder or get_coder(settings, log)
    s = _Session(settings, llm, coder, hooks, paths, log, state, pristine.path, pristine_before,
                 deadline=_now() + budget_s, problem=problem)
    _log_budget(log, settings, budget_s)
    return _drive(s, start_reporter, resumed=False)


def resume_run(
    run_id: str,
    settings: Settings,
    llm: LLMClient | None = None,
    coder: CoderAdapter | None = None,
    start_reporter: bool = True,
    hooks: RunHooks | None = None,
) -> RunOutcome:
    run_dir = settings.runs_root / run_id
    if not (run_dir / "state.json").exists():
        raise FactoryError(f"no run {run_id!r} to resume: {run_dir / 'state.json'} does not exist")
    paths = run_paths(run_dir)
    state = load_state(run_dir)
    if not state.features or not paths.features.exists():
        raise FactoryError(f"run {run_id} stopped before it had features to build; start a new run instead")
    # --push, --coder, ... given when the run started, and its size: factory.toml may name another one by now
    apply_overrides(settings, {"size": state.size, **state.overrides})
    budget_s = _budget_s(settings)
    if llm is None or coder is None:
        preflight(settings)
    hooks = hooks or _default_hooks()
    log = RunLog(paths.events)
    llm = llm or ProxyLLM(settings, log)
    coder = coder or get_coder(settings, log)

    sha = state.last_green_sha or state.start_sha
    reset_hard(paths.repo, sha)
    log.log(AGENT, "run_resume", run_id=run_id, sha=sha,
            features_done=sum(f.status == "done" for f in state.features), features_total=len(state.features))
    state.verdict = None
    s = _Session(settings, llm, coder, hooks, paths, log, state, Path(state.pristine), snapshot(Path(state.pristine)),
                 deadline=_now() + budget_s)
    _log_budget(log, settings, budget_s)
    try:
        s.problem = paths.problem.read_text(encoding="utf-8")
        s.plan = ManagerPlan.model_validate_json(paths.features.read_text(encoding="utf-8"))
        s.context = paths.context.read_text(encoding="utf-8") if paths.context.exists() else ""
        s.rules = paths.rules.read_text(encoding="utf-8") if paths.rules.exists() else ""
        answers, answered = _read_answers_used(paths)
        s.answers = {i: answers[i] for i in answered if i in answers}
    except (OSError, ValueError) as exc:
        raise FactoryError(f"cannot resume {run_id}: {exc}") from exc
    if state.profile is None:
        raise FactoryError(f"cannot resume {run_id}: its state has no stack profile")
    # a restart may have stopped the database container: bring the services back before any test runs
    if _best_effort(log, "services", ensure_services, paths.repo, settings, log, _make_ask(s)) is False:
        raise FactoryError(f"cannot resume {run_id}: the database or services the tests need did not start "
                           "(see the `services` event); fix them and resume again")
    return _drive(s, start_reporter, resumed=True)


def _budget_s(settings: Settings) -> float:
    """Seconds this run (or resume) may work: `run_budget_s`."""
    return settings.run_budget_s


def _log_budget(log: RunLog, settings: Settings, budget_s: float) -> None:
    log.log(AGENT, "budget", seconds=round(budget_s), run_budget_s=settings.run_budget_s,
            deadline_ts=time.time() + budget_s)


# ---- shared driver ----

def _drive(s: _Session, start_reporter: bool, resumed: bool) -> RunOutcome:
    settings, log, paths = s.settings, s.log, s.paths
    # the Factory Floor screen: reads its URL and token before the environment is scrubbed; None when not configured
    floor = _best_effort(log, "floor", start_floor, settings, log)
    floor_verdict: str | None = None
    floor_error: BaseException | None = None
    if settings.guard_env:  # before any child process starts: tests, installs, the Coder, the reporter
        log.log("orchestrator", "env_guard", removed=scrub_process_env(settings.guard_env_keep),
                kept=sorted(settings.guard_env_keep))
    reporter = _best_effort(log, "start", _start_reporter, settings, paths.run_dir) if start_reporter else None
    try:
        try:
            if (resumed or _prepare(s)) and _approval_gate(s):
                _save_spec(s)
                _run_features(s)
                verdict = _verdict(s.state.features)
            else:
                verdict = s.stop_verdict or "stack_unknown"
        except BaseException as exc:  # incl. KeyboardInterrupt: record it, then let it propagate unchanged
            floor_error = exc
            _fail(s, exc)
            raise
        outcome = _conclude(s, verdict)
        floor_verdict = outcome.verdict
        return outcome
    finally:
        # the final snapshot includes run_end; the reporter would have written it too, but not if it never started
        status = _best_effort(log, "status", write_status, paths.run_dir, settings.runs_root, settings.team_name,
                              settings.status_export_path, settings.prices_per_mtok, log)
        if status is not None:
            _best_effort(log, "status_push", push_status, status, paths.run_dir, settings, log)
        if reporter is not None:
            _best_effort(log, "stop", _stop_reporter, reporter)
        if floor is not None:  # `done` for a finished run; a last `blocked` heartbeat for one that stopped
            _best_effort(log, "floor_end", floor.finish, floor_verdict, floor_error)


def _prepare(s: _Session) -> bool:
    """Steps 8 to 13 (stack, context, rules, Manager, questions, initial state). False means `stack_unknown`."""
    settings, hooks, log, paths, state = s.settings, s.hooks, s.log, s.paths, s.state
    try:
        resolution = hooks.resolve_stack(paths.repo, settings, s.llm, log, paths.run_dir, _make_ask(s))
    except hooks.stack_unknown_error as exc:
        log.log(AGENT, "stack_unknown", error=str(exc)[:500])
        s.stop_verdict = getattr(exc, "verdict", "") if getattr(exc, "verdict", "") in VERDICTS else ""
        return False
    state.profile = resolution.profile
    baseline = resolution.baseline
    log.log(AGENT, "stack_baseline", profile=resolution.profile.name, source=resolution.source,
            passed=len(baseline.passed), failed=len(baseline.failed), empty=baseline.empty,
            known_failing=sorted(baseline.failed)[:50])
    if settings.build_check:
        _find_builds(s)
    _check_lint(s)

    cache_dir = settings.runs_root / ".context-cache"
    s.context = hooks.build_context(paths.repo, s.llm, cache_dir, resolution.profile)
    write_atomic(paths.context, s.context)
    log.log(AGENT, "context", chars=len(s.context))
    rules_dir = settings.rules_dir if settings.rules_dir.is_dir() else None
    s.rules = hooks.collect_rules(paths.repo, rules_dir)
    write_atomic(paths.rules, s.rules)

    test_ids = baseline.ids if baseline.passed else set()
    if settings.approval == "required":
        write_atomic(paths.run_dir / BASELINE_IDS_FILE, json.dumps(sorted(test_ids)))
    return _plan(s, s.problem, test_ids)


def _plan(s: _Session, problem: str, test_ids: set[str]) -> bool:
    """The Manager's plan, the impact check and the questions; False when the run has to stop for a person.
    `problem` is what the Manager reads: the problem statement, or that and the changes asked for in its last plan."""
    settings, hooks, log, paths, state = s.settings, s.hooks, s.log, s.paths, s.state
    plan = hooks.make_features(problem, *_manager_inputs(s, problem), s.llm, settings.json_retries,
                               feature_limit(settings))
    s.stop_note = too_big(settings, plan)
    if s.stop_note:  # before the impact check, which may already remove tests
        s.stop_verdict = "needs_input"
        log.log(AGENT, "size_stop", size=settings.size, features=len(plan.features), limit=settings.max_features,
                suggest="standard", reason=s.stop_note[:500])
        return False
    if settings.supersede_initial and test_ids:  # does the problem change what the repo's own tests check?
        plan = _assess_impact(s, INITIAL, s.problem, plan, paths.run_dir / "impact.json", test_ids=test_ids)
        correction = _premise_check(s)
        if correction is None:
            return False
        if correction:  # every feature request lists the plan's assumptions
            plan = plan.model_copy(update={"assumptions": [*plan.assumptions, correction]})
    s.plan = plan
    write_atomic(paths.features, plan.model_dump_json(indent=2))
    log.log(AGENT, "manager", questions=len(plan.questions),
            features=[{"id": f.id, "title": f.title, **({"needs": f.depends_on} if f.depends_on else {})}
                      for f in plan.features])

    s.answers = _ask_questions(s, plan)
    state.features = [FeatureState(id=f.id, title=f.title, depends_on=f.depends_on) for f in plan.features]
    state.replan_note = ""
    save_state(paths.run_dir, state)
    return True


# ---- the approval step (settings.approval = "required") ----

def _decisions(s: _Session, name: str, action: str) -> list[dict]:
    return [r for r in s.state.approvals if r.get("name") == name and r.get("action") == action]


def _approval_gate(s: _Session) -> bool:
    """True when the features may be built. A person approves the plan, or asks for changes and gets a new one; with
    neither in time the run stops as `needs_input`, with every feature pending, and a resume asks again."""
    if s.settings.approval != "required" or _decisions(s, INITIAL, "approve"):
        return True
    if any(f.attempts for f in s.state.features):  # built with the step off: a new plan would throw that work away
        s.log.log(AGENT, "approval_skipped", reason="this run started building before the approval step was turned on")
        return True
    s.stop_verdict = "needs_input"
    for _ in range(max(1, s.settings.approval_max_rounds)):
        if s.state.replan_note and not _replan(s):
            return False
        assert s.plan is not None
        answers, answered = _read_answers_used(s.paths)
        decision = _ask_approval(s, INITIAL, s.state.run_id, s.plan, {"answers": answers, "answered": answered},
                                 _read_record(s.paths.run_dir / "impact.json"))
        if decision.action == "approve":
            s.stop_verdict = ""
            return True
        if decision.action == "none":
            s.log.log(AGENT, "approval_stop", reason="nobody decided on the plan in time")
            return False
    s.log.log(AGENT, "approval_stop", reason=f"no plan was approved in {s.settings.approval_max_rounds} rounds")
    return False


def _ask_approval(s: _Session, name: str, title: str, plan: ManagerPlan, answers_used: dict,
                  impact: dict) -> approval.Decision:
    """Show one plan and wait. A decision is saved in the run state before the request is closed; the time a person
    takes does not count against the run's budget."""
    run_dir, round_no = s.paths.run_dir, len(_decisions(s, name, "change")) + 1

    def page(text: str) -> str:
        return render_spec(title, plan, answers_used, impact, text, size=s.settings.size)

    digest = approval.post_request(run_dir, page(f"Round {round_no}: waiting for a person to approve this plan or to "
                                                 "ask for changes. Nothing of it is built yet."), round_no, s.log)
    asked = _now()
    decision = s.hooks.wait_for_decision(run_dir, digest, s.settings.approval_timeout_s, s.log)
    waited = _now() - asked
    if waited >= 1:
        s.deadline += waited
        _log_budget(s.log, s.settings, s.deadline - _now())
    if decision.action == "none":
        return decision
    record = {"name": name, "action": decision.action, "digest": digest, "round": round_no, "by": decision.by,
              "note": decision.note, "ts": time.time()}
    s.state.approvals.append(record)
    if name == INITIAL and decision.action == "change":
        s.state.replan_note = decision.note
    save_state(run_dir, s.state)
    if decision.action == "approve":
        write_atomic(run_dir / approval.SPEC_FILE, page(f"{approved_text(record)}."))
    approval.close_request(run_dir, decision.action)
    return decision


def _replan(s: _Session) -> bool:
    """Back to the original code (the impact check may have removed tests for the old plan), then plan again with the
    requested changes. The note stays in the state until the new plan is saved, so a failure here is resumable."""
    paths, state = s.paths, s.state
    assert s.plan is not None
    problem = replan_problem(s.problem, s.plan, s.answers, [r["note"] for r in _decisions(s, INITIAL, "change")])
    reset_hard(paths.repo, state.start_sha)
    state.last_green_sha, state.superseded = state.start_sha, []
    save_state(paths.run_dir, state)
    (paths.run_dir / "impact.json").unlink(missing_ok=True)
    # the new plan numbers its questions q1, q2, ... again: old answers must not answer them
    kept = {k: v for k, v in read_answers(paths.run_dir).items() if k == "premise"}
    write_atomic(paths.run_dir / ANSWERS_FILE, json.dumps(kept))
    write_atomic(paths.run_dir / QUESTIONS_FILE, "[]")
    try:
        test_ids = set(json.loads((paths.run_dir / BASELINE_IDS_FILE).read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        test_ids = set()  # started with the step off: no impact check for the new plan
    return _plan(s, problem, test_ids)


def _save_spec(s: _Session) -> None:
    """Commit the plan into the repo before the first feature (settings.spec_dir). It becomes the last green commit, so
    a resume keeps it. The run goes on without it when the repo ignores the folder or its own lint rejects the file."""
    repo, state, plan = s.paths.repo, s.state, s.plan
    if not s.settings.spec_dir or plan is None:
        return
    name = f"{s.settings.spec_dir}/{state.run_id}{SPEC_SUFFIX}"
    before = head(repo)
    try:
        if spec_file(repo, s.settings.spec_dir, state.run_id).exists():  # a resumed run
            return
        answers, answered = _read_answers_used(s.paths)
        approved = _decisions(s, INITIAL, "approve")
        text = render_spec(state.run_id, plan, {"answers": answers, "answered": answered},
                           _read_record(s.paths.run_dir / "impact.json"),
                           f"{approved_text(approved[-1])}." if approved else NOT_APPROVED,
                           asked=s.problem, size=s.settings.size)
        sha = commit_spec(repo, s.settings.spec_dir, state.run_id, text)
        lint = s.settings.lint_cmd or (state.profile.lint_cmd if state.profile else [])
        if lint and not run_lint(repo, lint)[0]:  # it passed on the original code: every loop would fail it now
            raise FactoryError("the repo's lint rejects the file")
    except Exception as exc:
        s.log.log(AGENT, "spec_saved", ok=False, path=name, error=redact_url(f"{type(exc).__name__}: {exc}")[:500])
        _best_effort(s.log, "spec_reset", _drop_spec, repo, s.settings.spec_dir, state.run_id, before)
        return
    state.last_green_sha = sha
    save_state(s.paths.run_dir, state)
    s.log.log(AGENT, "spec_saved", ok=True, path=name, sha=sha)


def _drop_spec(repo: Path, spec_dir: str, run_id: str, sha: str) -> None:
    reset_hard(repo, sha)
    spec_file(repo, spec_dir, run_id).unlink(missing_ok=True)  # a reset leaves a file the repo ignores


def _read_record(path: Path) -> dict:
    """What the impact check saved ({"impact", "retired", ...}); {} when it did not run."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _read_impact(paths: RunPaths) -> dict:
    try:
        return dict(json.loads((paths.run_dir / "impact.json").read_text(encoding="utf-8"))["impact"])
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def _evidence_text(impact: dict) -> str:
    return "; ".join(f"{e.get('path')}: {' '.join(str(e.get('snippet', '')).split())[:200]}"
                     for e in (impact.get("repo_evidence") or [])[:3])


def _premise_check(s: _Session) -> str | None:
    """The problem says how the code works now and the code disagrees (runs 20261212-005002 and -021214 built from a
    stale description for 80 and 127 minutes): ask once, else stop the run as `needs_input` before anything is built.
    Returns "" when the problem matches the code, the correction to plan with when answered, None to stop."""
    impact = _read_impact(s.paths)
    if impact.get("kind") != "stale_premise":
        return ""
    quote, evidence = str(impact.get("problem_quote", "")), _evidence_text(impact)
    s.log.log(AGENT, "premise_mismatch", quote=quote[:300], evidence=evidence[:600],
              reason=str(impact.get("reason", ""))[:300])
    question = Question(
        id="premise", default_assumption="",
        question=(f"The problem says: \"{quote}\", but the code shows: {evidence}. "
                  "How should the run go on? (For example: build towards the end state the problem asks for, "
                  "starting from the code as it is.)"))
    answer = _make_ask(s)(question)
    if not answer:
        s.stop_verdict = "needs_input"
        s.log.log(AGENT, "premise_stop", reason="the problem does not match the code and no answer came")
        return None
    s.log.log(AGENT, "premise_answered", answer=answer[:300])
    return f"The problem's description of the current code is out of date ({quote}); the code shows: {evidence}. " \
           f"Answer: {answer}"


def _make_ask(s: _Session) -> Callable[[Question], str | None]:
    """The stack fallback's question goes through the same channel as the Manager's."""
    def ask(question: Question) -> str | None:
        if not s.settings.ask_questions:
            return None
        s.hooks.post_questions(s.paths.run_dir, [question], s.log)
        result = s.hooks.wait_for_answers(s.paths.run_dir, [question], s.settings.question_timeout_s, s.log)
        return result.answers.get(question.id, "").strip() or None
    return ask


def _feature_error_outcome(s: _Session, fs: FeatureState, exc: Exception) -> FeatureOutcome:
    """A failed outcome for a feature that raised; re-raises `exc` when the proxy is down or the tree cannot be reset
    (the run then aborts as before and stays resumable)."""
    sha = s.state.last_green_sha or s.state.start_sha
    s.log.log(AGENT, "feature_error", id=fs.id, error=redact_url(f"{type(exc).__name__}: {exc}")[:500])
    try:
        preflight(s.settings)
    except Exception:
        raise exc from None  # a dead proxy is not this feature's fault: keep the original error
    try:
        reset_hard(s.paths.repo, sha)
    except Exception as reset_exc:
        s.log.log(AGENT, "reset_failed", to_sha=sha, error=f"{type(reset_exc).__name__}: {reset_exc}"[:300])
        raise exc from None
    return FeatureOutcome(
        feature_id=fs.id, status="failed", start_sha=sha, end_sha=sha, loops=0, new_passed=0, new_total=0,
        holdout_passed=0, holdout_total=0, reviewer_approved=None,
        summary=redact_url(f"error: {type(exc).__name__}: {exc}")[:300],
    )


def _ask_questions(s: _Session, plan: ManagerPlan) -> dict[str, str]:
    defaults = {q.id: q.default_assumption for q in plan.questions}
    if plan.questions and s.settings.ask_questions:
        s.hooks.post_questions(s.paths.run_dir, plan.questions, s.log)
        result = s.hooks.wait_for_answers(s.paths.run_dir, plan.questions, s.settings.question_timeout_s, s.log)
        answers, answered = dict(result.answers), list(result.answered)
    else:
        answers, answered = defaults, []
        if plan.questions:
            s.log.log("manager", "questions_skipped", ids=list(defaults))
    used = {"answers": answers, "answered": answered, "defaulted": [i for i in answers if i not in answered]}
    write_atomic(s.paths.run_dir / ANSWERS_USED_FILE, json.dumps(used, indent=2))
    return {i: answers[i] for i in answered}  # only real answers: the request marks the rest "(assumed)"


def _read_answers_used(paths: RunPaths) -> tuple[dict[str, str], list[str]]:
    try:
        used = json.loads((paths.run_dir / ANSWERS_USED_FILE).read_text(encoding="utf-8"))
        return dict(used["answers"]), list(used["answered"])
    except (OSError, ValueError, KeyError, TypeError):
        return {}, []


def blocked_by(feature: Feature, states: list[FeatureState]) -> list[str]:
    """The ids of the features `feature` needs that failed or were skipped. A `partial` one does not block: its working
    part is in the tree."""
    stopped = {f.id for f in states if f.status in ("failed", "skipped")}
    return [i for i in feature.depends_on if i in stopped]


def _skip_reason(needs: list[str], states: list[FeatureState]) -> str:
    status = {f.id: f.status for f in states}
    return "needs " + ", and ".join(f"{i}, which {'failed' if status[i] == 'failed' else 'was skipped'}" for i in needs)


def _run_features(s: _Session) -> None:
    settings, log, state, plan = s.settings, s.log, s.state, s.plan
    assert plan is not None and state.profile is not None
    impact = _read_impact(s.paths)  # read from the file so a resumed run keeps it
    claim = (f"{impact.get('reason', '')} Evidence: {_evidence_text(impact)}".strip()
             if impact.get("kind") == "already_satisfied" else "")
    fc = s.hooks.make_feature_context(
        settings=settings, llm=s.llm, coder=s.coder, repo=s.paths.repo, run_dir=s.paths.run_dir, log=log,
        profile=state.profile, context=s.context, rules=s.rules, checklist=settings.checklist.read_text(encoding="utf-8"),
        satisfied_claim=claim,
    )
    if s.rules.strip():
        s.coder.read_files = [s.paths.rules]  # Aider passes these as --read
    s.feature_plans = {f.id: (f, plan, s.answers) for f in plan.features}
    for _name, change_plan in planned_changes(s.paths.run_dir):  # a resumed run keeps its earlier change requests
        s.feature_plans.update({f.id: (f, change_plan, {}) for f in change_plan.features})

    def attempt(index: int, fs: FeatureState, retry_feedback: str | None) -> None:
        feature, from_plan, answers = s.feature_plans[fs.id]
        request = feature_request(feature, from_plan, answers)
        _best_effort(log, "request", _save_request, s.paths.run_dir, fs.id, request)
        half = [f.id for f in state.features if f.id in feature.depends_on and f.status == "partial"]
        if half:
            log.log(AGENT, "dependency_partial", id=fs.id, needs=half)
        total = len(state.features)
        log.log(AGENT, "feature_start", index=index, total=total, id=fs.id, title=fs.title)
        before = fs.status
        fs.status, fs.attempts = "running", fs.attempts + 1
        save_state(s.paths.run_dir, state)
        # An exception leaves the feature `running` and last_green_sha at the feature's start: run_feature has
        # already put the tree back on a checkpoint, and resume resets to the sha recorded here.
        log.feature = fs.id  # every llm / coder event of this feature carries it
        try:
            try:
                out = s.hooks.run_feature(fc, request, fs.id, index, total, s.deadline, retry_feedback)
            except Exception as exc:
                # one feature's provider / JSON failure (after the retries) fails that feature, not the run
                out = _feature_error_outcome(s, fs, exc)
        finally:
            log.feature = None
        if before == "partial" and out.status == "failed":
            # the retry added nothing, but the earlier partial work is still in the tree: it stays `partial`
            fs.status, fs.summary = "partial", out.summary
            fs.end_sha = out.end_sha = head(s.paths.repo)
        else:
            if out.status == "partial":  # earlier drops stay listed: those files are gone from the branch
                out.dropped_tests = [*fs.dropped_tests, *(t for t in out.dropped_tests if t not in fs.dropped_tests)]
                out.dropped_test_names = [*fs.dropped_test_names, *out.dropped_test_names]
            fs.dropped_tests, fs.dropped_test_names = out.dropped_tests, out.dropped_test_names
            fs.status = out.status
            fs.start_sha, fs.end_sha = out.start_sha, out.end_sha
            fs.new_passed, fs.new_total = out.new_passed, out.new_total
            fs.holdout_passed, fs.holdout_total = out.holdout_passed, out.holdout_total
            fs.reviewer_approved, fs.summary = out.reviewer_approved, out.summary
        if fs.status in ("done", "partial"):
            state.last_green_sha = out.end_sha or head(s.paths.repo)
        log.log(AGENT, "feature_end", id=fs.id, status=fs.status, new_passed=fs.new_passed, new_total=fs.new_total,
                holdout_passed=fs.holdout_passed, holdout_total=fs.holdout_total, summary=fs.summary[:300],
                dropped_tests=fs.dropped_tests, dropped_test_names=fs.dropped_test_names[:50])
        save_state(s.paths.run_dir, state)
        if fs.status in ("done", "partial"):
            _deliver(s)

    def blocked(fs: FeatureState) -> bool:
        """Checked before every attempt: True when a feature this one needs was not built, so it costs no attempt and
        no model call. A skipped feature whose way is free again goes back to `pending`."""
        needs = blocked_by(s.feature_plans[fs.id][0], state.features)
        if not needs:
            if fs.status == "skipped":
                fs.status, fs.summary = "pending", ""
                log.log(AGENT, "feature_unblocked", id=fs.id)
                save_state(s.paths.run_dir, state)
            return False
        reason = _skip_reason(needs, state.features)
        if fs.status in ("failed", "partial"):  # an earlier attempt's own result (and its work in the tree) stays
            log.log(AGENT, "retry_blocked", id=fs.id, needs=needs, reason=reason)
        elif (fs.status, fs.summary) != ("skipped", reason):
            fs.status, fs.summary = "skipped", reason
            log.log(AGENT, "feature_skipped", id=fs.id, title=fs.title, needs=needs, summary=reason)
            save_state(s.paths.run_dir, state)
        return True

    def out_of_budget(where: str) -> bool:
        if _now() < s.deadline:
            return False
        log.log(AGENT, "budget_exceeded", where=where, run_budget_s=settings.run_budget_s)
        return True

    # one pass over the features; change requests are taken before each feature and once more at the end, and the
    # features they add join this same pass
    tried: set[str] = set()
    while True:
        _take_changes(s)
        todo = [(i, f) for i, f in enumerate(state.features, 1)
                if f.status not in ("done", "satisfied") and f.id not in tried]
        if not todo:
            if _wait_for_issues(s):
                continue
            break
        index, fs = todo[0]
        tried.add(fs.id)
        if blocked(fs):
            continue
        if out_of_budget(f"before {fs.id}"):
            break
        feedback = fs.summary or None  # only set when a resumed run meets a feature that already had an attempt
        if feedback:
            s.resumed_with_feedback.add(fs.id)
        attempt(index, fs, feedback)

    if settings.retry_failed_features:
        for index, fs in enumerate(state.features, 1):
            if fs.status not in ("failed", "partial", "skipped") or fs.id in s.resumed_with_feedback:
                continue
            if fs.summary.startswith(UNTESTED):  # the Test Writer already failed on it: a retry repeats that
                continue
            if blocked(fs):  # a skipped feature runs here, for the first time, when a retry built what it needs
                continue
            if out_of_budget(f"retry of {fs.id}"):
                break
            attempt(index, fs, fs.summary or None)
    for fs in state.features:  # the budget may have ended before a skipped feature was looked at again
        if fs.status == "skipped":
            blocked(fs)

    # a resumed run may have crashed between a feature's state save and its delivery
    _deliver(s)
    _retry_push(s)


def _issues_since(s: _Session) -> float:
    """New issues are those opened at or after the run's first start (a resume keeps that time)."""
    if not s.issues_since:
        start = next((e for e in s.log.read() if e.get("kind") == "run_start"), None)
        s.issues_since = float(start["ts"]) if start else time.time()
    return s.issues_since


def _wait_for_issues(s: _Session) -> bool:
    """After the last feature, with `issues_watch_s`: deliver what is built (push to main), then look for new GitHub
    issues every minute until one arrives (True: plan it) or the wait or the run's budget ends (False)."""
    settings = s.settings
    if not (settings.issues and settings.issues_watch_s > 0 and s.state.url):
        return False
    if settings.push and settings.push_target == "main":  # the freeze may come while waiting: main has the work
        _best_effort(s.log, "delivery_end", _delivery_end, s, _verdict(s.state.features))
    until = min(_now() + settings.issues_watch_s, s.deadline)
    s.log.log(AGENT, "issues_wait", seconds=round(until - _now()))
    while _now() < until:
        _sleep(min(ISSUE_POLL_S, max(0.0, until - _now())))
        if poll_issues(s.paths.run_dir, s.state.url, _issues_since(s), settings, s.log) or pending_changes(
                s.paths.run_dir):
            return True
    s.log.log(AGENT, "issues_wait_end", reason="no new issue arrived")
    return False


def _save_request(run_dir: Path, feature_id: str, request: str) -> None:
    """The feature request (the prompt the feature's agents work from), for the trail in factory-logs/."""
    folder = run_dir / "requests"
    folder.mkdir(parents=True, exist_ok=True)
    write_atomic(folder / f"{feature_id}.md", request)


def _take_changes(s: _Session) -> int:
    """Plan every change request queued since the last look (new GitHub issues first become requests); their features
    are appended to the run. Returns how many features were added. A Manager failure marks that request failed and
    the run goes on."""
    poll_issues(s.paths.run_dir, s.state.url, _issues_since(s), s.settings, s.log)
    added = 0
    for path in pending_changes(s.paths.run_dir):
        name = path.stem
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue  # being written: the next look picks it up
        first_line = (text.strip().splitlines() or [""])[0][:200]
        s.log.log(AGENT, "change_request", name=name, chars=len(text), first_line=first_line)
        plan, error = _plan_change(s, path, name, text)
        if plan is None:
            _best_effort(s.log, "change", write_atomic, path.with_suffix(".error"), error + "\n")
            s.log.log(AGENT, "change_request_failed", name=name, error=error)
            continue
        write_atomic(path.with_suffix(".plan.json"), plan.model_dump_json(indent=2))
        s.feature_plans.update({f.id: (f, plan, {}) for f in plan.features})
        s.state.features.extend(FeatureState(id=f.id, title=f.title, depends_on=f.depends_on) for f in plan.features)
        save_state(s.paths.run_dir, s.state)
        s.log.log(AGENT, "change_request_planned", name=name, summary=plan.summary[:300],
                  features=[{"id": f.id, "title": f.title} for f in plan.features],
                  assumed=[q.default_assumption for q in plan.questions][:5])
        added += len(plan.features)
    return added


def _plan_change(s: _Session, path: Path, name: str, text: str) -> tuple[ManagerPlan | None, str]:
    """(the change's plan, "") or (None, why it is not built). With the approval step on, a person sees the plan first;
    without an approval everything the impact check did for it is undone and the run goes on."""
    marker, gated = path.with_suffix(".impact.json"), s.settings.approval == "required"
    ids = [f.id for f in s.state.features]
    known = [(f.id, f.title, f.status) for f in s.state.features]
    for _ in range(max(1, s.settings.approval_max_rounds) if gated else 1):
        notes = [r["note"] for r in _decisions(s, name, "change")]
        wanted = "\n\n".join([text.strip(), *(f"A person read a plan for this change request and asked for: {n}"
                                             for n in notes)])
        try:
            problem = change_problem(s.problem, wanted, known)
            plan = s.hooks.make_features(problem, *_manager_inputs(s, problem), s.llm, s.settings.json_retries,
                                         feature_limit(s.settings))
            plan = renumber(plan, next_number(ids), ids)
        except Exception as exc:
            return None, redact_url(f"{type(exc).__name__}: {exc}")[:500]
        if too_big(s.settings, plan):  # the run itself goes on; only this request is not built
            return None, too_big(s.settings, plan)[:500]
        plan = _assess_impact(s, name, text, plan, marker)
        if not gated:
            return plan, ""
        decision = _ask_approval(s, name, f"{s.state.run_id}, change request {name}", plan, {}, _read_record(marker))
        if decision.action == "approve":
            return plan, ""
        _undo_impact(s, name, marker)
        if decision.action == "none":
            approval.close_request(s.paths.run_dir, "expired")
            return None, "nobody approved its plan in time, so it was not built; send it again to get a new plan"
    return None, f"no plan was approved in {s.settings.approval_max_rounds} rounds, so it was not built"


def _undo_impact(s: _Session, name: str, marker: Path) -> None:
    """Put the tests back that the impact check removed for a change nobody approved."""
    removed = [x for x in s.state.superseded if x.get("name") == name]
    if removed:
        reset_hard(s.paths.repo, removed[0]["before"])
        s.state.last_green_sha = removed[0]["before"]
        s.state.superseded = [x for x in s.state.superseded if x.get("name") != name]
        save_state(s.paths.run_dir, s.state)
    marker.unlink(missing_ok=True)


def _built_criteria(s: _Session) -> list[tuple[str, str, list[str]]]:
    """(id, title, acceptance criteria) of every feature with work in the tree: the Manager's and the Planner's."""
    out = []
    for fs in s.state.features:
        if fs.status not in ("done", "partial"):
            continue
        criteria = list(s.feature_plans[fs.id][0].acceptance_criteria) if fs.id in s.feature_plans else []
        try:
            planned = json.loads((s.paths.run_dir / "plans" / f"{fs.id}.json").read_text(encoding="utf-8"))
            criteria += [c for c in planned.get("acceptance_criteria") or [] if c not in criteria]
        except (OSError, ValueError, AttributeError):
            pass
        out.append((fs.id, fs.title, criteria))
    return out


def _test_files_by_feature(events: list[dict]) -> dict[str, list[str]]:
    """The test files each feature's Test Writer wrote (visible and hold-out), from its last `tests_written`."""
    out: dict[str, list[str]] = {}
    for e in events:
        if e.get("kind") == "tests_written" and e.get("feature") and e.get("collected"):
            out[e["feature"]] = [*(e.get("files") or []), *(e.get("holdout") or [])]
    return out


def _assess_impact(s: _Session, name: str, text: str, plan: ManagerPlan, marker: Path,
                   test_ids: set[str] | None = None) -> ManagerPlan:
    """Best effort: does this change replace tested behaviour? If so the hook retires those tests in a commit (now
    the last green sha) and returns the plan with the replacement feature told about it. Any failure: plan as is."""
    if not s.settings.supersede_tests or s.state.profile is None:
        return plan
    repo = s.paths.repo
    before = head(repo)
    inp = ImpactInput(name=name, text=text, plan=plan, settings=s.settings, llm=s.llm, log=s.log, repo=repo,
                      run_dir=s.paths.run_dir, profile=s.state.profile, earlier=_built_criteria(s), marker=marker,
                      test_ids=test_ids, files_by_feature=_test_files_by_feature(s.log.read()))
    try:
        out = s.hooks.assess_change(inp)
    except Exception as exc:
        s.log.log(AGENT, "change_impact_failed", name=name, error=redact_url(f"{type(exc).__name__}: {exc}")[:500])
        _best_effort(s.log, "change_impact_reset", reset_hard, repo, before)
        return plan
    if out is None:
        return plan
    if out.sha and not any(x.get("sha") == out.sha for x in s.state.superseded):
        s.state.last_green_sha = out.sha
        s.state.superseded.append({"name": name, "tests": out.retired, "sha": out.sha, "feature": out.feature,
                                   "before": before})
        save_state(s.paths.run_dir, s.state)
    return out.plan


def _deliver(s: _Session) -> None:
    """Best effort: refresh the local delivery branch (and push when asked). Never changes a verdict."""
    state, log = s.state, s.log
    if not any(f.status in ("done", "partial") for f in state.features):
        return
    sha = head(s.paths.repo)
    if sha == s.delivered_sha:
        return
    branch = delivery_branch(state.run_id)
    try:
        deliver_branch(s.paths.repo, s.pristine, branch)
    except Exception as exc:
        log.log(AGENT, "delivery", branch=branch, ok=False, error=f"{type(exc).__name__}: {exc}"[:500])
    else:
        s.delivered_sha = sha
        state.delivery_branch = branch
        save_state(s.paths.run_dir, state)
        log.log(AGENT, "delivery", branch=branch, ok=True, sha=sha)
    _push(s, branch, sha)


def _push(s: _Session, branch: str, sha: str, retry: bool = False) -> None:
    if not (s.settings.push and s.state.url):
        return
    try:
        push_branch(s.paths.repo, s.state.url, branch)
    except Exception as exc:
        s.log.log(AGENT, "push", branch=branch, ok=False, retry=retry,
                  error=redact_url(f"{type(exc).__name__}: {exc}")[:500])  # git quotes the URL, token and all
    else:
        s.pushed_sha = sha
        s.log.log(AGENT, "push", branch=branch, ok=True, retry=retry)


def _retry_push(s: _Session) -> None:
    """The run's last push is tried once more: a transient failure there would otherwise leave the branch behind."""
    if not (s.settings.push and s.state.url) or not any(f.status in ("done", "partial") for f in s.state.features):
        return
    sha = head(s.paths.repo)
    if sha != s.pushed_sha:
        _push(s, delivery_branch(s.state.run_id), sha, retry=True)


def _verdict(features: list[FeatureState]) -> Verdict:
    """From the features' statuses only: a zero-test (`empty`) result is all-green but never a success, and neither is
    a feature that ended `done` with no new test (every test set was rejected: nothing checks it)."""
    if features and all(f.status == "satisfied" for f in features):
        return "already_satisfied"  # the code already does it: nothing was changed, nothing is delivered
    built = [f for f in features if f.status != "satisfied"]
    if built and all(f.status == "done" for f in built):
        return "full_green" if all(f.new_total > 0 for f in built) else "partial"
    if any(f.status in ("done", "partial") for f in features):
        return "partial"
    return "no_progress"


def _final_sha(s: _Session) -> str:
    try:
        return head(s.paths.repo)
    except Exception:
        return ""


def _end_fields(s: _Session, verdict: str) -> dict:
    features = s.state.features
    return {"verdict": verdict, "final_sha": _final_sha(s), "features_done": sum(f.status == "done" for f in features),
            "features_total": len(features), "delivery_branch": s.state.delivery_branch}


def _conclude(s: _Session, verdict: Verdict) -> RunOutcome:
    pristine_changed = False
    try:
        pristine_changed = snapshot(s.pristine) != s.pristine_before  # HEAD and working tree; refs may change
    except Exception as exc:
        s.log.log(AGENT, "pristine_check_failed", error=f"{type(exc).__name__}: {exc}"[:500])
    if pristine_changed:
        s.log.log(AGENT, "pristine_changed", pristine=str(s.pristine))
        verdict = "error"
    # before the verdict is saved: an interrupt during the (slow) GitHub steps leaves a run `resume` can finish
    _best_effort(s.log, "delivery_end", _delivery_end, s, verdict)
    if verdict == "full_green" and _build_failed(s.log.read()):  # the merge was blocked: not a success
        verdict = "partial"
        s.log.log(AGENT, "verdict_downgraded", to=verdict, reason="the build check failed")
    s.state.verdict = verdict
    save_state(s.paths.run_dir, s.state)
    s.log.log(AGENT, "run_end", **_end_fields(s, verdict))
    outcome = RunOutcome(s.state.run_id, verdict, _final_sha(s), s.state.features, s.paths, s.state.delivery_branch,
                         s.stop_note)
    _best_effort(s.log, "report", lambda: write_report(s.paths, outcome, s.state, s.log.read()))
    return outcome


def _build_failed(events: list[dict]) -> bool:
    """True when this run's last end-of-run build check failed."""
    last = next((e for e in reversed(events) if e.get("kind") == "build_check"), None)
    return last is not None and last.get("status") == "failed"


def _manager_inputs(s: _Session, problem: str) -> tuple[str, str]:
    """(context, rules) for the Manager: CONTEXT.md plus excerpts of the source the problem names, and the rules
    cut to each standard's title and "Applies when" line. The other agents keep the full CONTEXT.md and RULES.md."""
    context = s.context
    excerpts = source_excerpts(s.paths.repo, problem, s.state.profile)
    if excerpts:
        context = f"{context.rstrip()}\n\n{excerpts}"
    earlier = earlier_specs(s.paths.repo, s.settings.spec_dir, skip=s.state.run_id)
    if earlier:
        context = f"{context.rstrip()}\n\n{EARLIER_HEADING}\n\n{earlier}\n"
    files = [line[4:] for line in excerpts.splitlines() if line.startswith("--- ")]
    s.log.log(AGENT, "manager_inputs", source_files=files, source_chars=len(excerpts), earlier_spec_chars=len(earlier))
    return context, manager_rules(s.rules)


def _find_builds(s: _Session) -> None:
    """Before any change: find the repo's build commands and keep those that build the original code, so the
    end-of-run build check only runs commands that worked, and a failure there is the factory's doing."""
    try:
        found = s.hooks.find_builds(s.paths.repo, s.state.profile, s.settings)
    except Exception as exc:  # our own tooling failed: no build check, and say why
        found = ([], redact_url(f"build search error: {type(exc).__name__}: {exc}")[:500])
    if found is None:
        return
    cmds, note = found
    s.state.profile = s.state.profile.model_copy(update={"build_cmds": cmds})
    s.state.build_note = "" if cmds else note
    s.log.log(AGENT, "build_found", cmds=cmds, note=s.state.build_note)


def _check_lint(s: _Session) -> None:
    """A lint that already fails on the original code would fail every loop: it is dropped, and the run says so."""
    lint = s.settings.lint_cmd or s.state.profile.lint_cmd
    if not lint:
        return
    try:
        ok, output = run_lint(s.paths.repo, lint)
    except Exception as exc:
        ok, output = False, f"{type(exc).__name__}: {exc}"
    if ok:
        return
    s.state.profile = s.state.profile.model_copy(update={"lint_cmd": []})
    if s.settings.lint_cmd:
        s.settings = s.settings.model_copy(update={"lint_cmd": []})
    s.log.log(AGENT, "lint_dropped", cmd=lint, reason="the lint already fails on the original code",
              tail=output[-500:])


def _build_check(s: _Session) -> BuildResult:
    if s.state.build_note and not s.state.profile.build_cmds:  # the start found no build that works
        build = BuildResult("not_checked", [], s.state.build_note)
        s.log.log(AGENT, "build_check", status=build.status, cmd=build.cmd, tail=build.tail)
        return build
    try:
        build = s.hooks.build_check(s.paths.repo, s.state.profile, s.settings)
    except Exception as exc:  # our own tooling failed, not the build: say so and go on
        build = BuildResult("not_checked", [], redact_url(f"build check error: {type(exc).__name__}: {exc}")[:500])
    s.log.log(AGENT, "build_check", status=build.status, cmd=build.cmd, tail=build.tail)
    return build


def _ship_skip_reason(s: _Session) -> str | None:
    if not s.settings.pr:
        return "pull requests are off (pr = false)"
    if not s.state.url:
        return "no repo URL (a local repo is never pushed)"
    if github_repo(s.state.url) is None:
        return "not a GitHub URL"
    if not s.pushed_sha or s.pushed_sha != _final_sha(s):
        return "push failed"
    return None


def _push_main(s: _Session, verdict: str, build: BuildResult | None) -> None:
    """Fast-forward the target branch (pr_base, else the run's --ref, else main) to the run's last green commit.
    Only a run whose delivered suite is green (full_green or partial: a partial feature drops its failing tests) and
    whose build did not fail; never forced. Logged as `push_main`."""
    target = s.settings.pr_base or s.state.ref or "main"
    sha = _final_sha(s)
    blocked = []
    if verdict not in ("full_green", "partial"):
        blocked.append(f"the verdict is {verdict}")
    if build is not None and build.status == "failed":
        blocked.append("the build fails")
    if not s.state.url:
        blocked.append("no repo URL (a local repo is never pushed)")
    if blocked:
        s.log.log(AGENT, "push_main", ok=False, target=target, sha=sha, reason="; ".join(blocked))
        return
    try:
        ok, reason, before = push_target(s.paths.repo, s.state.url, target)
    except Exception as exc:  # never fatal: the delivery branch is already pushed
        ok, reason, before = False, redact_url(f"{type(exc).__name__}: {exc}")[:500], ""
    s.log.log(AGENT, "push_main", ok=ok, target=target, sha=sha, before=before, reason=reason)


def _delivery_end(s: _Session, verdict: str) -> None:
    """After the pristine check, before `run_end`: build the code, then PR / review / checks / merge / deploy.
    Never changes the verdict; the steps contain their own failures."""
    settings, state = s.settings, s.state
    if not any(f.status in ("done", "partial") for f in state.features):
        return
    build = _build_check(s) if settings.build_check and state.profile is not None else None
    browser = _best_effort(s.log, "browser_check", check_app, s.paths.repo, s.paths.run_dir, settings, s.log)
    if settings.trail:
        _write_trail(s, verdict, browser)
    if not settings.push:
        return
    if settings.push_target == "main":  # no PR and no squash merge: the factory's own commits go on the branch
        _push_main(s, verdict, build)
        return
    reason = _ship_skip_reason(s)
    if reason:
        s.log.log(AGENT, "pr", ok=False, skipped=True, reason=reason)
        return
    events = s.log.read()
    outcome = RunOutcome(state.run_id, verdict, _final_sha(s), state.features, s.paths, state.delivery_branch)
    report = render_report(s.paths, outcome, state, events, for_pr=True)
    try:  # summary + ledger + gate results on top; the plain report if that fails
        body = pr_body(s.paths.run_dir, state, events, report, verdict, s.llm if settings.pr_summary else None, s.log)
    except Exception as exc:
        s.log.log(AGENT, "pr_summary", source="none", reason=f"{type(exc).__name__}: {exc}"[:300])
        body = report
    inp = ShipInput(
        settings=settings, url=state.url or "", branch=delivery_branch(state.run_id), run_id=state.run_id,
        ref=state.ref, pushed_sha=s.pushed_sha, verdict=verdict, features=state.features, build=build, events=events,
        body=body, problem=s.problem, run_dir=s.paths.run_dir, log=s.log,
    )
    result = s.hooks.ship(inp)
    if result is not None and getattr(result, "pr_number", None):
        state.pr_number, state.pr_url = result.pr_number, result.pr_url
        save_state(s.paths.run_dir, state)


def _write_trail(s: _Session, verdict: str, browser: dict | None) -> None:
    """Commit factory-logs/, FACTORY.md and the README section on top of the delivered work, then deliver again."""
    shots = [Path(p) for p in (browser or {}).get("screenshots") or []]
    try:
        sha = trail.write_trail(s.paths.repo, s.paths.run_dir, s.state, s.log.read(), verdict, s.problem,
                                PROMPTS_DIR, shots, s.settings.spec_dir)
    except Exception as exc:  # the trail never costs the delivery
        s.log.log(AGENT, "trail", ok=False, error=redact_url(f"{type(exc).__name__}: {exc}")[:500])
        _best_effort(s.log, "trail_reset", reset_hard, s.paths.repo, s.state.last_green_sha or s.state.start_sha)
        return
    s.log.log(AGENT, "trail", ok=True, sha=sha or "", changed=sha is not None)
    if sha:
        s.state.last_green_sha = sha
        save_state(s.paths.run_dir, s.state)
        _deliver(s)


def _fail(s: _Session, exc: BaseException) -> None:
    """Record an aborted run (the original error is re-raised by the caller; nothing here may mask it)."""
    try:
        s.state.verdict = "error"
        save_state(s.paths.run_dir, s.state)
    except Exception:
        pass
    try:
        s.log.log(AGENT, "run_end", error=redact_url(f"{type(exc).__name__}: {exc}")[:500], **_end_fields(s, "error"))
        outcome = RunOutcome(s.state.run_id, "error", _final_sha(s), s.state.features, s.paths, s.state.delivery_branch)
        _best_effort(s.log, "report", lambda: write_report(s.paths, outcome, s.state, s.log.read()))
    except Exception:
        pass


# ---- report ----

def _cell(text: object) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def _reviewer(fs: FeatureState) -> str:
    return {True: "approved", False: "not approved (capped)", None: "n/a"}[fs.reviewer_approved]


def write_report(paths: RunPaths, outcome: RunOutcome, state: RunState, events: list[dict]) -> None:
    write_atomic(paths.report, render_report(paths, outcome, state, events))


def render_report(paths: RunPaths, outcome: RunOutcome, state: RunState, events: list[dict],
                  for_pr: bool = False) -> str:
    """The report text. `for_pr` is the pull request body: no local paths, and no Delivery section (the PR is
    opened after this is rendered)."""
    status = build_status(events, datetime.now(timezone.utc))
    branch = outcome.delivery_branch or (delivery_branch(state.run_id) if for_pr else "")
    lines = [f"# Run report: {outcome.run_id}", "", f"Verdict: {outcome.verdict}"]
    built = any(f.status in ("done", "partial") for f in state.features)
    if branch:
        lines.append(f"Delivery branch: {branch}")
        if not for_pr:
            lines.append(f"Check it out: git -C {state.pristine} checkout {branch}")
    elif built:
        lines.append(f"Delivery branch: NOT created. Delivering the branch to the pristine repository failed (see the "
                     f"delivery event in events.jsonl); the code is in the run copy: {paths.repo}")
    else:
        lines.append("Delivery branch: none (no feature went green, so there was nothing to deliver)")
    pushes = [e for e in events if e.get("kind") == "push"]
    if pushes and not pushes[-1].get("ok"):
        lines.append(f"Push: FAILED ({pushes[-1].get('error', 'unknown error')})" if for_pr else
                     f"Push: FAILED ({pushes[-1].get('error', 'unknown error')}); the code is on the local branch "
                     f"and in the run copy: {paths.repo}")
    lines += [f"Final commit: {outcome.final_sha or 'n/a'}"]
    if not for_pr:
        lines.append(f"Run copy: {paths.repo}")
    lines += [human_input_line(status["human_input"]), f"Size: {state.size}", _approval_line(paths, state),
              *_spec_line(events), ""]
    if outcome.note:
        lines += [outcome.note, ""]
    end = next((e for e in reversed(events) if e.get("kind") == "run_end"), None)
    if end and end.get("error"):
        lines += [f"ERROR: {end['error']}", ""]
    if any(e.get("kind") == "pristine_changed" for e in events):
        lines += ["ERROR: the pristine repository's HEAD or working tree changed during the run", ""]
    if not for_pr:
        lines += ["## Delivery", "", *delivery_lines(delivery_info(events)), ""]
        lines += _tickets_section(events)

    baseline = next((e for e in reversed(events) if e.get("kind") == "stack_baseline"), None)
    lines += ["## Stack", ""]
    if state.profile:
        lines.append(f"Profile: {state.profile.name}" + (f" ({baseline['source']})" if baseline else ""))
        lines.append(f"Test command: {' '.join(state.profile.test_cmd)}")
    else:
        lines.append("Not resolved.")
    lines.append("")

    lines += ["## Features", ""]
    if state.features:
        lines += ["| id | title | status | attempts | new tests | hold-out | reviewer |",
                  "|---|---|---|---|---|---|---|"]
        for f in state.features:
            title = f.title + (f" (needs {', '.join(f.depends_on)})" if f.depends_on else "")
            lines.append(f"| {f.id} | {_cell(title)} | {f.status} | {f.attempts} | {f.new_passed}/{f.new_total} | "
                         f"{f.holdout_passed}/{f.holdout_total} | {_reviewer(f)} |")
    else:
        lines.append("None.")
    lines.append("")
    warnings = []
    for f in state.features:
        if f.status == "done" and f.new_total == 0:
            warnings.append(f"WARNING: {f.id} is done but has no new tests, so green proves nothing about it")
        if f.status == "done" and f.reviewer_approved is not True:
            warnings.append(f"WARNING: {f.id} is green but the reviewer did not approve")
        if f.status in ("failed", "partial", "skipped") and f.summary:
            warnings.append(f"{f.id} {f.status}: {f.summary}")
        if f.dropped_tests:
            warnings.append(f"{f.id}: Unfinished tests removed from the delivered branch (they still failed; "
                            f"new tests {f.new_passed}/{f.new_total} passed before the removal): "
                            f"files {', '.join(f.dropped_tests)}; failing tests {', '.join(f.dropped_test_names[:50])}")
        warnings += event_warnings(f.id, events)
        plan = _plan_summary(paths, f.id)
        if plan:
            warnings.append(f"Plan {f.id}: {plan}")
    lines += [*warnings, *([""] if warnings else [])]
    if not for_pr:  # the PR body puts the ledger and gates at its top (factory/ledger.py, pr_body)
        lines += ledger_sections(paths.run_dir, state, events)

    lines += _questions_section(paths)
    lines += _changes_section(events)
    lines += _approvals_section(state)
    lines += _superseded_section(events)
    known = (baseline or {}).get("known_failing") or []
    lines += ["## Known-failing baseline tests", "", *([f"- {t}" for t in known] or ["None."]), ""]
    lines += _secrets_section(events)
    lines += _standards_section(events)
    lines += _security_section(events)
    lines += _guardrails_section(status["guardrails"])
    lines += ["## Usage", "", f"Total tokens: {status['tokens']}", f"LLM calls: {status['llm_calls']}",
              f"Rate limited (429): {status['rate_limited']}", f"Wall time: {_duration(status['elapsed_s'])}", ""]
    lines += _usage_table(status["usage_by_agent"])
    lines += _quality_section(state, events)
    return "\n".join(lines)


def _plan_summary(paths: RunPaths, feature_id: str) -> str:
    """The Planner's summary for a feature (`run_dir/plans/<id>.json`, written by run_feature); "" when absent."""
    try:
        data = json.loads((paths.run_dir / "plans" / f"{feature_id}.json").read_text(encoding="utf-8"))
        return " ".join(str(data["summary"]).split())
    except (OSError, ValueError, KeyError, TypeError):
        return ""


def _questions_section(paths: RunPaths) -> list[str]:
    lines = ["## Questions", ""]
    try:
        plan = ManagerPlan.model_validate_json(paths.features.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [*lines, "None.", ""]
    answers, answered = _read_answers_used(paths)
    for q in plan.questions:
        if q.id in answered:
            lines.append(f"- {q.id}: {q.question} answered: {answers.get(q.id, '')}")
        else:
            lines.append(f"- {q.id}: {q.question} assumed: {answers.get(q.id, q.default_assumption)}")
    return [*lines, *([] if plan.questions else ["None."]), ""]


def _approval_line(paths: RunPaths, state: RunState) -> str:
    approved = [r for r in state.approvals if r.get("name") == INITIAL and r.get("action") == "approve"]
    if approved:
        text = approved_text(approved[-1])
        return f"Plan: {text[0].lower()}{text[1:]}"
    if state.replan_note:
        return "Plan: changes were asked for and are not planned yet; resume the run to get the new plan"
    if (approval.read_request(paths.run_dir) or {}).get("state") == "open":
        return "Plan: waiting for approval, nothing was built (see spec.md); approve it, then resume the run"
    return "Plan: not approved by a person (the approval step was off)"


def _spec_line(events: list[dict]) -> list[str]:
    saved = next((e for e in reversed(events) if e.get("kind") == "spec_saved"), None)
    if saved is None:
        return []
    return [f"Spec: {saved['path']}" if saved.get("ok") else f"Spec: NOT saved in the repo ({saved.get('error')})"]


def _approvals_section(state: RunState) -> list[str]:
    """Every decision on a plan, change requests included (empty when the approval step never asked)."""
    lines = []
    for r in state.approvals:
        when = datetime.fromtimestamp(r["ts"], timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        what = "approved" if r["action"] == "approve" else f"changes asked for: {_cell(r['note'])[:300]}"
        lines.append(f"- {when} {r['name']}, round {r['round']}, {r['by'] or 'no name given'}: {what}")
    return ["## Approvals", "", "The names were typed in; nothing checks them.", "", *lines, ""] if lines else []


def _changes_section(events: list[dict]) -> list[str]:
    """Change requests received during the run and the features each one added (empty when there were none)."""
    lines = []
    for e in events:
        when = datetime.fromtimestamp(e.get("ts", 0)).strftime("%H:%M") if e.get("ts") else "?"
        if e.get("kind") == "change_request":
            lines.append(f"- {when} received {e.get('name')}: {e.get('first_line', '')}")
        elif e.get("kind") == "change_request_planned":
            added = ", ".join(f"{f.get('id')} {f.get('title')}" for f in e.get("features") or [])
            lines.append(f"- {when} planned {e.get('name')}: added {added or 'no feature'}")
        elif e.get("kind") == "change_request_failed":
            lines.append(f"- {when} FAILED to plan {e.get('name')}: {e.get('error', '')}")
    return ["## Change requests", "", *lines, ""] if lines else []


def _superseded_section(events: list[dict]) -> list[str]:
    """Changes that modify tested behaviour and the tests retired for them (empty when every change was additive)."""
    lines = []
    for e in events:
        kind, name = e.get("kind"), e.get("name", "?")
        if kind == "change_impact" and e.get("impact") == "modifies":
            lines.append(f"- {name}: modifies earlier behaviour ({e.get('reason', '')})")
        elif kind == "tests_superseded":
            tests = e.get("tests") or []
            lines.append(f"- {name}: retired {len(tests)} test(s) in commit {str(e.get('sha', ''))[:10]}: "
                         f"{', '.join(tests)}")
        elif kind == "tests_supersede_capped":
            lines.append(f"- {name}: NOT retired (over the cap of {e.get('cap')}): "
                         f"{', '.join(e.get('not_retired') or [])}")
        elif kind == "tests_supersede_failed":
            tests = e.get("tests") or []
            lines.append(f"- {name}: could not retire ({e.get('reason', '')}): {', '.join(tests)}")
        elif kind == "change_impact_failed":
            lines.append(f"- {name}: classification failed, built as additive ({e.get('error', '')})")
    return ["## Superseded tests", "", *lines, ""] if lines else []


def _tickets_section(events: list[dict]) -> list[str]:
    """Failed checks or deploys turned into a GitHub issue and a change request (empty when there were none)."""
    lines = []
    for e in events:
        names = ", ".join(e.get("names") or [])
        if e.get("kind") == "ticket":
            issue = e.get("issue") or f"no issue ({e.get('issue_error') or e.get('error') or 'failed'})"
            change = e.get("change") or "no change request"
            lines.append(f"- {e.get('failure', '?')} {names}: {issue}; queued as {change} (built on resume)")
        elif e.get("kind") == "ticket_skipped":
            lines.append(f"- {e.get('failure', '?')} {names}: not ticketed ({e.get('reason', '')})")
    return ["## Auto-tickets", "", *lines, ""] if lines else []


def _secrets_section(events: list[dict]) -> list[str]:
    lines = ["## Secrets findings", ""]
    for e in events:
        if e.get("kind") == "secrets_found":
            lines += [f"- {e.get('feature', '?')}: {hit}" for hit in e.get("hits") or []]  # file and line only
    return [*(lines if len(lines) > 2 else [*lines, "None."]), ""]


def _standards_section(events: list[dict]) -> list[str]:
    found = [e for e in events if e.get("kind") == "standards_found"]
    lines = ["## House standards", "", f"Standards fixes: {len(found)}", ""]
    for e in found:
        lines += [f"- {e.get('feature', '?')}: {hit}" for hit in e.get("hits") or []]
    return [*lines, *([""] if found else [])]


def _security_section(events: list[dict]) -> list[str]:
    """The security gate: findings fixed (reverted once), waived (kept by the Coder), advisory, and tools skipped."""
    labels = {"security_found": "fixed", "security_waived": "WAIVED (still in the code)", "security_advisory": "advisory"}
    lines = ["## Security", ""]
    for e in events:
        label = labels.get(e.get("kind"))
        if label:
            lines += [f"- {e.get('feature', '?')} {label}: {f}" for f in e.get("findings") or []]
    skipped = sorted({f"{e.get('tool')}: {e.get('reason')}" for e in events if e.get("kind") == "security_skipped"})
    if skipped:
        lines.append("Skipped: " + "; ".join(skipped))
    return [*(lines if len(lines) > 2 else [*lines, "No findings on the lines and dependencies the run added."]), ""]


def _guardrails_section(g: dict) -> list[str]:
    """Every gate in one table: what it blocked (reverted, never committed) and what it let through."""
    d, sec, rev, t = g["destructive"], g["security"], g["reviewer"], g["tests"]
    rows = [
        ("Destructive operations", d["blocked"], 0,
         f"{d['commands_refused']} command(s) refused" + (f"; last: {', '.join(d['hits'][-3:])}" if d["hits"] else "")),
        ("Secrets", g["secrets"]["blocked"], 0, ""),
        ("House standards", g["standards"]["blocked"], g["standards"]["waived"], ""),
        ("Security scan", sec["blocked"], sec["waived"],
         f"{sec['advisory']} advisory" + (f"; skipped: {', '.join(sec['skipped'])}" if sec["skipped"] else "")),
        ("Protected test files", t["protected_files"], 0, ""),
        ("Regressions", t["regressions"], 0, ""),
        ("Hold-out tests", t["holdout_failed"], 0, f"{t['holdout_checks']} check(s)"),
        ("Reviewer", rev["rejections"], rev["capped"],
         (f"{rev['reviews']} review(s), {rev['uncited_dropped']} uncited point(s) dropped, "
          f"{rev['unavailable']} unavailable")),
    ]
    env = g["env"]
    lines = ["## Guardrails", "", "| Gate | Blocked | Let through | Notes |", "|---|---|---|---|"]
    lines += [f"| {name} | {blocked} | {through} | {_cell(notes)} |" for name, blocked, through, notes in rows]
    removed = ", ".join(env["removed"]) or "none present"
    lines += ["", f"Environment: database and cloud variables removed before any command ran: {removed}.", ""]
    return lines


def _model_time(seconds: float | None) -> str:
    if seconds is None:
        return "not measured"
    return f"{seconds:.1f}s" if seconds < 10 else _duration(seconds)


def _usage_table(usage: dict[str, dict]) -> list[str]:
    if not usage:
        return []
    lines = ["| Agent | Calls | Failed | Tokens | Model time |", "|---|---|---|---|---|"]
    lines += [f"| {agent} | {u['calls']} | {u['failed']} | {u['tokens']} | {_model_time(u['seconds'])} |"
              for agent, u in usage.items()]
    return [*lines, ""]


def _quality_section(state: RunState, events: list[dict]) -> list[str]:
    lines = ["## Test quality", ""]
    for f in state.features:
        part = _test_quality_lines([e for e in events if e.get("feature") == f.id])
        lines += [f"### {f.id}: {f.title}", "", *part[2:]]
    return lines
