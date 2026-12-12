"""The run loop wired to the real stages (no fake hooks): `_default_hooks()` must fit what the runner passes,
and one tiny run goes through the real stack resolver, Analyst, Manager, questions and `run_feature`.
Only the LLM and the coder are fakes."""

import inspect
import json
import subprocess
from pathlib import Path

from factory import runner, ship
from factory.config import Settings
from factory.events import RunLog
from factory.orchestrator import FeatureContext, FeatureOutcome
from factory.schemas import Question
from factory.ship import ShipInput
from factory.stack_setup import StackUnknown
from factory.stacks import BUILTIN
from factory.state import load_state
from tests.fakes import FakeCoder, FakeLLM

CHECKLIST = Path(__file__).resolve().parent.parent / "checklists" / "standards.md"
MANAGER = {
    "summary": "Add multiplication", "assumptions": [], "questions": [
        {"id": "q1", "question": "Integers only?", "default_assumption": "yes", "blocking": False}],
    "features": [{"id": "f1", "title": "Add mul", "description": "Add a mul function to calc.py",
                  "acceptance_criteria": ["calc.mul(2, 3) == 6"]}],
}
PLAN = {
    "summary": "Add mul", "acceptance_criteria": ["calc.mul(2, 3) == 6"],
    "tasks": [{"id": "t1", "description": "add mul to calc.py", "files": ["calc.py"]}],
    "test_plan": ["test mul"], "assumptions": [],
}
MUL_TEST = "import calc\n\n\ndef test_mul():\n    assert calc.mul(2, 3) == 6\n"
TEST_FILES = {"files": [{"path": "tests/test_factory_mul.py", "content": MUL_TEST}]}


def _bind(fn, *args, **kwargs):
    inspect.signature(fn).bind(*args, **kwargs)  # TypeError if the runner's call does not fit


def test_default_hooks_are_the_real_stages_and_fit_the_runners_calls(tmp_path):
    hooks = runner._default_hooks()
    for name in ("resolve_stack", "build_context", "collect_rules", "example_test", "make_features", "run_feature",
                 "post_questions", "wait_for_answers", "make_feature_context"):
        assert callable(getattr(hooks, name)), name
    assert hooks.stack_unknown_error is StackUnknown and issubclass(StackUnknown, Exception)
    assert callable(hooks.build_check) and hooks.ship is ship.deliver  # the delivery end is real, not the no-op defaults
    assert hooks.make_feature_context is FeatureContext

    repo = run_dir = tmp_path
    log, llm, q = RunLog(tmp_path / "e.jsonl"), FakeLLM({}), Question(id="q", question="?", default_assumption="")
    # the exact argument lists runner.py uses
    _bind(hooks.resolve_stack, repo, Settings(), llm, log, run_dir, lambda question: None)
    _bind(hooks.build_context, repo, llm, tmp_path / "cache", BUILTIN["python-pytest"])
    _bind(hooks.collect_rules, repo, None)
    _bind(hooks.make_features, "problem", "context", "rules", llm, 3, 8)
    _bind(hooks.run_feature, object(), "request", "f1", 1, 2, 123.0, None)
    _bind(hooks.run_feature, object(), "request", "f1", 1, 2, 123.0, "feedback")
    _bind(hooks.post_questions, run_dir, [q], log)
    _bind(hooks.wait_for_answers, run_dir, [q], 0, log)
    _bind(hooks.build_check, repo, BUILTIN["python-pytest"], Settings())
    _bind(hooks.ship, ShipInput(settings=Settings(), url="u", branch="b", run_id="r", ref=None, pushed_sha="s",
                                verdict="full_green", features=[], build=None, events=[], body="", problem="",
                                run_dir=run_dir, log=log))


def test_default_build_check_hook_builds_a_real_python_repo(mini_repo):
    build = runner._default_hooks().build_check(mini_repo, BUILTIN["python-pytest"], Settings(build_timeout_s=120))
    assert build.status == "passed" and build.cmd[1:3] == ["-m", "compileall"]


def test_fake_hooks_without_the_delivery_hooks_do_nothing_real():
    hooks = runner.RunHooks(*([lambda *a, **k: None] * 9), stack_unknown_error=StackUnknown)
    assert hooks.build_check(Path("."), BUILTIN["python-pytest"], Settings()).status == "not_checked"
    assert hooks.ship(None) is None


def test_make_feature_context_builds_a_real_feature_context(tmp_path):
    hooks = runner._default_hooks()
    fields = dict(settings=Settings(), llm=FakeLLM({}), coder=FakeCoder([]), repo=tmp_path, run_dir=tmp_path,
                  log=RunLog(tmp_path / "e.jsonl"), profile=BUILTIN["python-pytest"], context="c", rules="r",
                  checklist="- ok", satisfied_claim="")
    fc = hooks.make_feature_context(**fields)
    assert isinstance(fc, FeatureContext) and fc.profile.name == "python-pytest" and fc.checklist == "- ok"
    assert set(fields) == set(FeatureContext.__dataclass_fields__)  # the runner passes every field, no more


def test_runner_builds_its_feature_context_with_every_real_field(mini_repo, tmp_path):
    """The call in `_run_features` is made with real hooks: a missing or extra keyword would raise here."""
    seen = {}

    def spy(fc, request, feature_id, index, total, deadline, retry_feedback=None):
        seen["fc"] = fc
        return FeatureOutcome(feature_id, "failed", "", "", 0, 0, 0, 0, 0, None, "no")

    hooks = runner._default_hooks()
    hooks.run_feature = spy
    out = _run(mini_repo, tmp_path, hooks, FakeLLM({"manager": [json.dumps(MANAGER)], "analyst": ["notes"]}))
    assert isinstance(seen["fc"], FeatureContext) and out.verdict == "no_progress"
    assert seen["fc"].profile.name == "python-pytest" and "calc.py" in seen["fc"].context


def _settings(tmp_path: Path) -> Settings:
    return Settings(runs_root=tmp_path / "runs", workspace_root=tmp_path / "ws", checklist=CHECKLIST,
                    rules_dir=tmp_path / "no-rules", question_timeout_s=0, ask_questions=False, retry_failed_features=False)


def _run(mini_repo, tmp_path, hooks, llm, coder=None):
    problem = tmp_path / "problem.md"
    problem.write_text("Add a multiplication function.\n", encoding="utf-8")
    return runner.run_problem(problem, str(mini_repo), _settings(tmp_path), llm=llm, coder=coder or FakeCoder([]),
                              run_id="r1", start_reporter=False, hooks=hooks)


def test_run_problem_end_to_end_with_real_stages_and_fake_llm_and_coder(mini_repo, tmp_path):
    def add_mul(repo: Path) -> None:
        (repo / "calc.py").write_text("def add(a, b): return a + b\ndef mul(a, b): return a * b\n",
                                      encoding="utf-8", newline="\n")

    llm = FakeLLM({
        "manager": [json.dumps(MANAGER)], "analyst": ["Plain functions in calc.py."], "planner": [json.dumps(PLAN)],
        "test_writer": [json.dumps(TEST_FILES)], "reviewer": [json.dumps({"approved": True, "required_changes": []})],
    })
    before = subprocess.run(["git", "rev-parse", "HEAD"], cwd=mini_repo, capture_output=True, text=True).stdout
    out = _run(mini_repo, tmp_path, runner._default_hooks(), llm, FakeCoder([add_mul]))

    assert out.verdict == "full_green" and out.delivery_branch == "factory/r1"
    fs = out.features[0]
    assert fs.status == "done" and (fs.new_passed, fs.new_total) == (1, 1) and fs.reviewer_approved is True
    run_dir = out.paths.run_dir
    assert (run_dir / "plans" / "f1.json").exists() and not (run_dir / "plan.json").exists()
    assert load_state(run_dir).profile.name == "python-pytest"
    delivered = subprocess.run(["git", "rev-parse", "factory/r1"], cwd=mini_repo, capture_output=True, text=True)
    assert delivered.stdout.strip() == out.final_sha
    assert subprocess.run(["git", "rev-parse", "HEAD"], cwd=mini_repo, capture_output=True, text=True).stdout == before
    report = out.paths.report.read_text(encoding="utf-8")
    assert "| f1 | Add mul | done | 1 | 1/1 |" in report and "Plan f1: Add mul" in report
    events = RunLog(out.paths.events).read()
    assert any(e["kind"] == "stack" for e in events) and any(e["kind"] == "context" for e in events)
