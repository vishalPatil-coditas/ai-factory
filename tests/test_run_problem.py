"""Run-level loop tests. `run_feature` and the stack/analyst hooks are fakes (built in parallel by other tasks);
everything else (intake, workspace, state, delivery, questions, manager, reporter) is real."""

import json
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from factory import questions as questions_mod
from factory import runner
from factory.agents import manager
from factory.changes import submit_change
from factory.config import Settings
from factory.errors import FactoryError
from factory.events import RunLog
from factory.intake import Pristine
from factory.schemas import Feature, Question
from factory.stacks import BUILTIN, StackProfile
from factory.state import FeatureState, load_state, save_state
from factory.verifier import TestResult, protected_violations
from factory.workspace import commit_all, head, reset_hard, snapshot
from tests.fakes import FakeCoder, FakeLLM


# ---- local copies of the interfaces other tasks build (coded to the plan, exactly) ----

class StackUnknown(FactoryError):
    pass


@dataclass
class StackResolution:
    profile: StackProfile
    baseline: TestResult
    source: str
    install_output: str


@dataclass
class FeatureContext:
    settings: Settings
    llm: object
    coder: object
    repo: Path
    run_dir: Path
    log: RunLog
    profile: StackProfile
    context: str
    rules: str
    checklist: str
    satisfied_claim: str = ""


@dataclass
class FeatureOutcome:
    feature_id: str
    status: str
    start_sha: str
    end_sha: str
    loops: int
    new_passed: int
    new_total: int
    holdout_passed: int
    holdout_total: int
    reviewer_approved: bool | None
    summary: str
    dropped_tests: list[str] = field(default_factory=list)
    dropped_test_names: list[str] = field(default_factory=list)


# ---- helpers ----

def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True,
                          encoding="utf-8", errors="replace").stdout.strip()


def manager_json(n: int = 2, questions: list[dict] | None = None) -> str:
    return json.dumps({
        "summary": "Build a shop",
        "features": [{"id": f"f{i}", "title": f"Feature {i}", "description": f"do thing {i}",
                      "acceptance_criteria": [f"thing {i} works"]} for i in range(1, n + 1)],
        "questions": questions or [],
        "assumptions": ["python 3"],
    })


def feature_of(request: str) -> str:
    return request.split("\n", 1)[0].split(":")[0].replace("# Feature ", "").strip()


def _outcome(fid, status, start, end, *, new=(2, 2), holdout=(1, 1), approved=True, summary="") -> FeatureOutcome:
    return FeatureOutcome(fid, status, start, end, 1, new[0], new[1], holdout[0], holdout[1], approved, summary)


def done(**kw):
    def behave(fc, request, feedback):
        fid = feature_of(request)
        start = head(fc.repo)
        (fc.repo / f"{fid}-{start[:6]}.txt").write_text("x\n", encoding="utf-8", newline="\n")
        end = commit_all(fc.repo, f"factory: {fid} done")
        return _outcome(fid, "done", start, end, **kw)
    return behave


def failed(summary: str = "tests still failing"):
    def behave(fc, request, feedback):
        sha = head(fc.repo)
        return _outcome(feature_of(request), "failed", sha, sha, new=(0, 2), holdout=(0, 0), approved=None,
                        summary=summary)
    return behave


def raising(exc: BaseException, checkpoint: bool = True):
    """Mimics run_feature interrupted after a green checkpoint: tree reset to it, then the error propagates."""
    def behave(fc, request, feedback):
        if checkpoint:
            (fc.repo / "checkpoint.txt").write_text("c\n", encoding="utf-8", newline="\n")
            commit_all(fc.repo, "factory: f green after loop 1")
        (fc.repo / "junk.txt").write_text("half applied\n", encoding="utf-8", newline="\n")
        reset_hard(fc.repo, head(fc.repo))
        raise exc
    return behave


class ScriptedFeatures:
    def __init__(self, scripts: dict[str, list[Callable]]):
        self.scripts = {k: list(v) for k, v in scripts.items()}
        self.calls: list[dict] = []
        self.contexts: list[FeatureContext] = []

    def __call__(self, fc, request, feature_id, index, total, deadline, retry_feedback=None):
        self.calls.append({"id": feature_id, "index": index, "total": total, "deadline": deadline,
                           "feedback": retry_feedback, "request": request})
        self.contexts.append(fc)
        return self.scripts[feature_id].pop(0)(fc, request, retry_feedback)


def baseline(passed=("tests.test_calc::test_add",), failed=(), empty=False) -> TestResult:
    return TestResult(passed=set(passed), failed=set(failed), crashed=False, output="", empty=empty)


def make_hooks(features, *, base: TestResult | None = None, resolve=None, post=None, wait=None, **over):
    def default_resolve(repo, settings, llm, log, run_dir, ask):
        return StackResolution(BUILTIN["python-pytest"], base or baseline(), "detected", "")

    values = dict(
        resolve_stack=resolve or default_resolve,
        build_context=lambda repo, llm, cache_dir, profile: "# Context\n",
        collect_rules=lambda repo, rules_dir: "Always write docstrings.\n",
        example_test=lambda repo, profile, max_lines=60: "",
        make_features=manager.make_features,
        run_feature=features,
        post_questions=post or questions_mod.post_questions,
        wait_for_answers=wait or questions_mod.wait_for_answers,
        make_feature_context=FeatureContext,
        stack_unknown_error=StackUnknown,
    )
    values.update(over)
    return runner.RunHooks(**values)


@pytest.fixture
def settings(tmp_path) -> Settings:
    checklist = tmp_path / "standards.md"
    checklist.write_text("- be good\n", encoding="utf-8")
    return Settings(runs_root=tmp_path / "runs", workspace_root=tmp_path / "ws", checklist=checklist,
                    rules_dir=tmp_path / "no-rules", question_timeout_s=0, run_budget_s=1000,
                    trail=False)  # the trail's own commit is tested in test_hackathon_day.py


@pytest.fixture
def problem(tmp_path) -> Path:
    p = tmp_path / "problem.md"
    p.write_text("Build a small shop with a cart and checkout.\n", encoding="utf-8")
    return p


def go(problem, source, settings, hooks, *, n=2, replies=None, run_id="r1", start_reporter=False):
    llm = FakeLLM({"manager": [manager_json(n)] if replies is None else replies})
    return runner.run_problem(problem, str(source), settings, llm=llm, coder=FakeCoder([]), run_id=run_id,
                              start_reporter=start_reporter, hooks=hooks)


def events_of(outcome, kind=None) -> list[dict]:
    return [e for e in RunLog(outcome.paths.events).read() if kind is None or e["kind"] == kind]


# ---- tests ----

def test_two_features_both_done_full_green(mini_repo, settings, problem):
    feats = ScriptedFeatures({"f1": [done()], "f2": [done()]})
    out = go(problem, mini_repo, settings, make_hooks(feats))

    assert out.verdict == "full_green"
    assert [f.status for f in out.features] == ["done", "done"]
    assert [c["id"] for c in feats.calls] == ["f1", "f2"]
    assert [(c["index"], c["total"]) for c in feats.calls] == [(1, 2), (2, 2)]
    assert out.final_sha == head(out.paths.repo)
    assert out.features[0].new_passed == 2 and out.features[0].holdout_total == 1
    assert out.features[1].start_sha == out.features[0].end_sha  # f2 builds on f1's green commit
    st = load_state(out.paths.run_dir)
    assert st.verdict == "full_green" and st.last_green_sha == out.final_sha
    assert st.profile is not None and st.profile.name == "python-pytest"
    assert out.paths.problem.read_text(encoding="utf-8").startswith("Build a small shop")
    assert (out.paths.run_dir / "RULES.md").read_text(encoding="utf-8") == "Always write docstrings.\n"
    assert json.loads(out.paths.features.read_text(encoding="utf-8"))["features"][1]["id"] == "f2"
    assert out.paths.context.read_text(encoding="utf-8") == "# Context\n"


def test_feature_context_is_built_for_the_run_copy(mini_repo, settings, problem):
    feats = ScriptedFeatures({"f1": [done()]})
    coder = FakeCoder([])
    out = runner.run_problem(problem, str(mini_repo), settings, llm=FakeLLM({"manager": [manager_json(1)]}),
                             coder=coder, run_id="r1", start_reporter=False, hooks=make_hooks(feats))
    fc = feats.contexts[0]
    assert fc.repo == out.paths.repo and fc.run_dir == out.paths.run_dir
    assert fc.profile.name == "python-pytest" and fc.context == "# Context\n"
    assert fc.rules == "Always write docstrings.\n" and fc.checklist == "- be good\n"
    assert coder.read_files == [out.paths.run_dir / "RULES.md"]
    assert feats.calls[0]["request"].startswith("# Feature f1: Feature 1")


def test_run_start_run_end_and_events(mini_repo, settings, problem):
    settings.team_name = "team-x"
    feats = ScriptedFeatures({"f1": [done()], "f2": [done()]})
    out = go(problem, mini_repo, settings, make_hooks(feats))
    start = events_of(out, "run_start")[0]
    assert start["run_id"] == "r1" and start["team"] == "team-x" and start["repo_source"] == str(mini_repo)
    assert start["problem"] == str(problem)
    assert start["pristine_sha"] == head(mini_repo)  # the run copy's start sha
    assert out.features[0].start_sha == events_of(out, "spec_saved")[0]["sha"]  # the plan is committed first
    mgr = events_of(out, "manager")[0]
    assert mgr["features"] == [{"id": "f1", "title": "Feature 1"}, {"id": "f2", "title": "Feature 2"}]
    assert mgr["questions"] == 0
    fs = events_of(out, "feature_start")
    assert [(e["index"], e["total"], e["id"], e["title"]) for e in fs] == [(1, 2, "f1", "Feature 1"),
                                                                           (2, 2, "f2", "Feature 2")]
    fe = events_of(out, "feature_end")[0]
    assert (fe["id"], fe["status"], fe["new_passed"], fe["new_total"], fe["holdout_passed"],
            fe["holdout_total"]) == ("f1", "done", 2, 2, 1, 1)
    end = events_of(out, "run_end")[0]
    assert (end["verdict"], end["features_done"], end["features_total"]) == ("full_green", 2, 2)
    assert end["final_sha"] == out.final_sha and end["delivery_branch"] == "factory/r1"
    kinds = [e["kind"] for e in events_of(out)]
    assert kinds.index("run_start") < kinds.index("manager") < kinds.index("feature_start") < kinds.index("run_end")


def test_second_feature_fails_first_kept_partial(mini_repo, settings, problem):
    feats = ScriptedFeatures({"f1": [done()], "f2": [failed("boom"), failed("boom again")]})
    out = go(problem, mini_repo, settings, make_hooks(feats))
    assert out.verdict == "partial"
    assert [f.status for f in out.features] == ["done", "failed"]
    assert out.features[1].summary == "boom again" and out.features[1].attempts == 2
    assert out.final_sha == out.features[0].end_sha  # f1 kept
    assert (out.paths.run_dir / "requests" / "f1.md").is_file()  # the prompt, for the trail
    assert git(mini_repo, "rev-parse", "factory/r1") == out.features[0].end_sha


def test_all_features_failed_is_no_progress(mini_repo, settings, problem):
    feats = ScriptedFeatures({"f1": [failed(), failed()], "f2": [failed(), failed()]})
    out = go(problem, mini_repo, settings, make_hooks(feats))
    assert out.verdict == "no_progress"
    assert out.delivery_branch == ""
    assert git(mini_repo, "branch", "--list", "factory/*") == ""


def test_verdict_comes_from_feature_statuses_only(mini_repo, settings, problem):
    """An empty (zero-test) baseline is all_green, but a failed feature is never success."""
    feats = ScriptedFeatures({"f1": [failed(), failed()]})
    out = go(problem, mini_repo, settings, make_hooks(feats, base=baseline(passed=(), empty=True)), n=1)
    assert out.verdict == "no_progress"


def test_partial_feature_counts_as_partial_verdict(mini_repo, settings, problem):
    def partial(fc, request, feedback):
        start = head(fc.repo)
        (fc.repo / "p.txt").write_text("p\n", encoding="utf-8", newline="\n")
        end = commit_all(fc.repo, "factory: f1 green after loop 1")
        return _outcome("f1", "partial", start, end, new=(1, 2), approved=None, summary="1 of 2")

    feats = ScriptedFeatures({"f1": [partial, failed()]})
    out = go(problem, mini_repo, settings, make_hooks(feats), n=1)
    assert out.verdict == "partial"
    assert git(mini_repo, "rev-parse", "factory/r1") == out.features[0].end_sha


def test_partial_feature_lists_its_dropped_tests_in_state_event_and_report(mini_repo, settings, problem):
    def partial(fc, request, feedback):
        start = head(fc.repo)
        (fc.repo / "p.txt").write_text("p\n", encoding="utf-8", newline="\n")
        end = commit_all(fc.repo, "factory: f1 partial drop unfinished tests")
        out = _outcome("f1", "partial", start, end, new=(1, 2), approved=None, summary="1 of 2")
        out.dropped_tests, out.dropped_test_names = ["tests/test_factory_div.py"], ["test_div"]
        return out

    feats = ScriptedFeatures({"f1": [partial, failed()]})
    out = go(problem, mini_repo, settings, make_hooks(feats), n=1)
    fs = out.features[0]
    assert fs.status == "partial" and fs.dropped_tests == ["tests/test_factory_div.py"]
    assert load_state(out.paths.run_dir).features[0].dropped_test_names == ["test_div"]
    [end] = [e for e in RunLog(out.paths.events).read() if e["kind"] == "feature_end" and e["id"] == "f1"][-1:]
    assert end["dropped_tests"] == ["tests/test_factory_div.py"] and end["dropped_test_names"] == ["test_div"]
    report = out.paths.report.read_text(encoding="utf-8")
    assert "Unfinished tests removed" in report
    assert "tests/test_factory_div.py" in report and "test_div" in report
    assert "1/2" in report  # what passed before the removal stays reported


def test_feature_n_tests_protect_feature_1(mini_repo, settings, problem):
    """f2 runs on top of f1's commit with the resolved profile: editing f1's test is a protected violation."""
    seen = {}

    def f1(fc, request, feedback):
        start = head(fc.repo)
        (fc.repo / "tests").mkdir(exist_ok=True)
        (fc.repo / "tests" / "test_factory_f1.py").write_text("def test_f1():\n    assert True\n", encoding="utf-8",
                                                              newline="\n")
        return _outcome("f1", "done", start, commit_all(fc.repo, "factory: f1/2 done"))

    def f2(fc, request, feedback):
        start = head(fc.repo)
        (fc.repo / "tests" / "test_factory_f1.py").write_text("def test_f1():\n    assert False\n", encoding="utf-8",
                                                              newline="\n")
        seen["violations"] = protected_violations(fc.repo, start, fc.profile)
        reset_hard(fc.repo, start)
        return _outcome("f2", "failed", start, start, new=(0, 1), approved=None, summary="protected files changed")

    feats = ScriptedFeatures({"f1": [f1], "f2": [f2, f2]})
    out = go(problem, mini_repo, settings, make_hooks(feats))
    assert any("test_factory_f1.py" in v for v in seen["violations"])
    assert out.verdict == "partial"
    assert "True" in (out.paths.repo / "tests" / "test_factory_f1.py").read_text(encoding="utf-8")


def test_retry_pass_reattempts_failed_once(mini_repo, settings, problem):
    feats = ScriptedFeatures({"f1": [done()], "f2": [failed("f2 broke on edge case"), done()]})
    out = go(problem, mini_repo, settings, make_hooks(feats))
    assert [(c["id"], c["feedback"]) for c in feats.calls] == [("f1", None), ("f2", None),
                                                               ("f2", "f2 broke on edge case")]
    assert out.verdict == "full_green" and out.features[1].attempts == 2
    assert len(events_of(out, "feature_end")) == 3


def test_retry_pass_is_once_and_can_be_disabled(mini_repo, settings, problem):
    feats = ScriptedFeatures({"f1": [failed(), failed(), failed()]})
    go(problem, mini_repo, settings, make_hooks(feats), n=1)
    assert len(feats.calls) == 2  # attempt + one retry, never a third

    settings.retry_failed_features = False
    feats = ScriptedFeatures({"f1": [failed()]})
    go(problem, mini_repo, settings, make_hooks(feats), n=1, run_id="r2")
    assert len(feats.calls) == 1


# ---- features that need another one ----

def plan_needing(needs: dict[str, list[str]], n: int) -> str:
    """The Manager's plan with n features, where `needs` gives the earlier ones a feature depends on."""
    plan = json.loads(manager_json(n))
    for f in plan["features"]:
        f["depends_on"] = needs.get(f["id"], [])
    return json.dumps(plan)


def partly(summary: str = "one test still fails"):
    def behave(fc, request, feedback):
        out = done()(fc, request, feedback)
        out.status, out.summary = "partial", summary
        return out
    return behave


def ids(feats) -> list[str]:
    return [c["id"] for c in feats.calls]


def resume(settings, feats, run_id="r1"):
    return runner.resume_run(run_id, settings, llm=FakeLLM({}), coder=FakeCoder([]), start_reporter=False,
                             hooks=make_hooks(feats))


def test_blocked_by_names_what_failed_or_was_skipped():
    feature = Feature(id="f6", title="t", description="d", acceptance_criteria=["c"],
                      depends_on=["f1", "f2", "f3", "f4", "f5"])
    states = [FeatureState(id=f"f{i}", title="t", status=status)
              for i, status in enumerate(["failed", "done", "partial", "skipped", "satisfied"], 1)]
    assert runner.blocked_by(feature, states) == ["f1", "f4"]
    assert runner.blocked_by(feature, []) == []


def test_dependent_feature_is_skipped_when_its_dependency_fails(mini_repo, settings, problem):
    feats = ScriptedFeatures({"f1": [failed(), failed()], "f2": []})
    out = go(problem, mini_repo, settings, make_hooks(feats), replies=[plan_needing({"f2": ["f1"]}, 2)])
    assert ids(feats) == ["f1", "f1"]  # f2 is never built, not even in the retry pass
    f2 = out.features[1]
    assert (f2.status, f2.attempts, f2.summary) == ("skipped", 0, "needs f1, which failed")
    assert f2.depends_on == ["f1"] and out.verdict == "no_progress"
    [event] = events_of(out, "feature_skipped")  # said once, although the retry pass looked again
    assert (event["id"], event["title"], event["needs"]) == ("f2", "Feature 2", ["f1"])
    assert event["summary"] == "needs f1, which failed"
    assert not [e for e in events_of(out) if e["kind"] in ("feature_start", "feature_end") and e["id"] == "f2"]
    assert not (out.paths.run_dir / "requests" / "f2.md").exists()


def test_skip_passes_down_a_chain(mini_repo, settings, problem):
    feats = ScriptedFeatures({"f1": [failed(), failed()]})
    out = go(problem, mini_repo, settings, make_hooks(feats), replies=[plan_needing({"f2": ["f1"], "f3": ["f2"]}, 3)])
    assert [f.status for f in out.features] == ["failed", "skipped", "skipped"] and ids(feats) == ["f1", "f1"]
    assert out.features[2].summary == "needs f2, which was skipped"


def test_a_skip_names_every_feature_that_stands_in_the_way(mini_repo, settings, problem):
    settings.retry_failed_features = False
    feats = ScriptedFeatures({"f1": [failed()]})
    out = go(problem, mini_repo, settings, make_hooks(feats),
             replies=[plan_needing({"f2": ["f1"], "f3": ["f1", "f2"]}, 3)])
    assert out.features[2].summary == "needs f1, which failed, and f2, which was skipped"


def test_independent_feature_still_runs(mini_repo, settings, problem):
    feats = ScriptedFeatures({"f1": [failed(), failed()], "f3": [done()]})
    out = go(problem, mini_repo, settings, make_hooks(feats), replies=[plan_needing({"f2": ["f1"]}, 3)])
    assert ids(feats) == ["f1", "f3", "f1"]
    assert [f.status for f in out.features] == ["failed", "skipped", "done"]
    assert out.verdict == "partial"  # never full_green while a feature was skipped


def test_skipped_feature_runs_after_a_successful_retry(mini_repo, settings, problem):
    feats = ScriptedFeatures({"f1": [failed(), done()], "f2": [done()], "f3": [done()]})
    out = go(problem, mini_repo, settings, make_hooks(feats), replies=[plan_needing({"f2": ["f1"], "f3": ["f2"]}, 3)])
    assert ids(feats) == ["f1", "f1", "f2", "f3"]
    assert [c["feedback"] for c in feats.calls] == [None, "tests still failing", None, None]  # a skip is no feedback
    assert [(f.status, f.attempts, f.summary) for f in out.features[1:]] == [("done", 1, ""), ("done", 1, "")]
    assert out.verdict == "full_green"
    assert [e["id"] for e in events_of(out, "feature_unblocked")] == ["f2", "f3"]


def test_skipped_feature_stays_skipped_without_the_retry_pass(mini_repo, settings, problem):
    settings.retry_failed_features = False
    feats = ScriptedFeatures({"f1": [failed()]})
    out = go(problem, mini_repo, settings, make_hooks(feats), replies=[plan_needing({"f2": ["f1"]}, 2)])
    assert ids(feats) == ["f1"] and out.features[1].status == "skipped"


def test_a_partly_done_dependency_does_not_block(mini_repo, settings, problem):
    settings.retry_failed_features = False
    feats = ScriptedFeatures({"f1": [partly()], "f2": [done()]})
    out = go(problem, mini_repo, settings, make_hooks(feats), replies=[plan_needing({"f2": ["f1"]}, 2)])
    assert ids(feats) == ["f1", "f2"] and [f.status for f in out.features] == ["partial", "done"]
    [event] = events_of(out, "dependency_partial")
    assert (event["id"], event["needs"]) == ("f2", ["f1"])


def test_resume_tries_a_skipped_feature_again_once_its_dependency_is_done(mini_repo, settings, problem):
    settings.retry_failed_features = False
    plan = plan_needing({"f2": ["f1"], "f3": ["f2"]}, 3)
    go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [failed()]})), replies=[plan])

    feats = ScriptedFeatures({"f1": [failed("still red")]})
    out = resume(settings, feats)
    assert ids(feats) == ["f1"] and [f.status for f in out.features] == ["failed", "skipped", "skipped"]

    settings.retry_failed_features = True
    feats = ScriptedFeatures({"f1": [done()], "f2": [failed("f2 broke"), done()], "f3": [done()]})
    out = resume(settings, feats)
    # f2 is new to this run: no feedback on its first try, and it still gets its retry; f3 follows it
    assert [(c["id"], c["feedback"]) for c in feats.calls] == [("f1", "still red"), ("f2", None), ("f2", "f2 broke"),
                                                               ("f3", None)]
    assert out.verdict == "full_green"


def test_a_feature_whose_dependency_was_never_tried_stays_pending(mini_repo, settings, problem, monkeypatch):
    clock = {"t": 0.0}
    monkeypatch.setattr(runner, "_now", lambda: clock["t"])
    settings.run_budget_s = 100

    def slow(behave):
        def run(fc, request, feedback):
            clock["t"] += 150
            return behave(fc, request, feedback)
        return run

    feats = ScriptedFeatures({"f1": [slow(done())]})
    out = go(problem, mini_repo, settings, make_hooks(feats), replies=[plan_needing({"f3": ["f2"]}, 3)])
    assert [f.status for f in out.features] == ["done", "pending", "pending"]

    # the budget is gone after f1 failed: f2 can say why it was not built, f3 was simply not reached
    clock["t"] = 0.0
    feats = ScriptedFeatures({"f1": [slow(failed())]})
    out = go(problem, mini_repo, settings, make_hooks(feats), replies=[plan_needing({"f2": ["f1"]}, 3)], run_id="r2")
    assert [f.status for f in out.features] == ["failed", "skipped", "pending"]


def test_a_budget_that_ends_after_the_retry_leaves_no_wrong_skip_reason(mini_repo, settings, problem, monkeypatch):
    clock = {"t": 0.0}
    monkeypatch.setattr(runner, "_now", lambda: clock["t"])
    settings.run_budget_s = 100

    def slow(fc, request, feedback):
        clock["t"] += 150
        return done()(fc, request, feedback)

    feats = ScriptedFeatures({"f1": [failed(), slow]})
    out = go(problem, mini_repo, settings, make_hooks(feats), replies=[plan_needing({"f2": ["f1"], "f3": ["f2"]}, 3)])
    assert ids(feats) == ["f1", "f1"]
    assert [(f.status, f.summary) for f in out.features[1:]] == [("pending", ""), ("pending", "")]
    status = json.loads((out.paths.run_dir / "status.json").read_text(encoding="utf-8"))
    assert [f["status"] for f in status["features"]] == ["done", "pending", "pending"]


def test_an_earlier_attempt_is_kept_when_its_dependency_fails_on_resume(mini_repo, settings, problem):
    """A run from before the skip rule, or with work in the tree: the feature is not tried, its own result stays."""
    settings.retry_failed_features = False
    plan = plan_needing({"f2": ["f1"]}, 2)
    out = go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [partly()], "f2": [partly("half")]})),
             replies=[plan])
    state = load_state(out.paths.run_dir)
    state.features[0].status = "failed"
    save_state(out.paths.run_dir, state)
    feats = ScriptedFeatures({"f1": [failed()]})
    out = resume(settings, feats)
    assert ids(feats) == ["f1"] and (out.features[1].status, out.features[1].summary) == ("partial", "half")
    assert events_of(out, "retry_blocked")[0]["needs"] == ["f1"] and out.verdict == "partial"


def test_a_change_requests_features_respect_their_dependencies(mini_repo, settings, problem):
    settings.retry_failed_features = False

    def f1(fc, request, feedback):
        submit_change(fc.run_dir, "Add coupons.")
        return done()(fc, request, feedback)

    feats = ScriptedFeatures({"f1": [f1], "f2": [failed()]})
    out = go(problem, mini_repo, settings, make_hooks(feats),
             replies=[manager_json(1), plan_needing({"f2": ["f1"]}, 2)])
    assert ids(feats) == ["f1", "f2"]  # the change's f1 and f2 are the run's f2 and f3
    assert (out.features[2].status, out.features[2].summary) == ("skipped", "needs f2, which failed")
    assert out.features[2].depends_on == ["f2"] and out.verdict == "partial"


def test_report_shows_what_a_feature_needs_and_why_it_was_skipped(mini_repo, settings, problem):
    feats = ScriptedFeatures({"f1": [failed(), failed()], "f3": [done()]})
    out = go(problem, mini_repo, settings, make_hooks(feats), replies=[plan_needing({"f2": ["f1"]}, 3)])
    report = out.paths.report.read_text(encoding="utf-8")
    assert "| f2 | Feature 2 (needs f1) | skipped | 0 |" in report and "| f3 | Feature 3 | done |" in report
    assert "f2 skipped: needs f1, which failed" in report


def test_blocking_question_waits_then_defaults(mini_repo, settings, problem):
    q = [{"id": "q1", "question": "Which currency?", "default_assumption": "EUR", "blocking": True}]
    waited = []

    def wait(run_dir, qs, timeout_s, log, **kw):
        waited.append(timeout_s)
        return questions_mod.wait_for_answers(run_dir, qs, timeout_s, log, **kw)

    feats = ScriptedFeatures({"f1": [done()]})
    out = go(problem, mini_repo, settings, make_hooks(feats, wait=wait), n=1, replies=[manager_json(1, q)])
    assert waited == [0]  # question_timeout_s
    rows = json.loads((out.paths.run_dir / "questions.json").read_text(encoding="utf-8"))
    assert rows[0]["id"] == "q1"
    assert "Which currency? A (assumed): EUR" in feats.calls[0]["request"]
    assert events_of(out, "questions_done")[0]["defaulted"] == ["q1"]
    assert "assumed" in out.paths.report.read_text(encoding="utf-8")


def test_answered_question_reaches_the_feature_request(mini_repo, settings, problem):
    q = [{"id": "q1", "question": "Which currency?", "default_assumption": "EUR", "blocking": True}]

    def post(run_dir, qs, log):
        questions_mod.post_questions(run_dir, qs, log)
        questions_mod.save_answers(run_dir, {"q1": "CHF"})  # the operator answers on the screen

    settings.question_timeout_s = 5
    feats = ScriptedFeatures({"f1": [done()]})
    out = go(problem, mini_repo, settings, make_hooks(feats, post=post), n=1, replies=[manager_json(1, q)])
    assert "Which currency? A: CHF" in feats.calls[0]["request"]
    report = out.paths.report.read_text(encoding="utf-8")
    assert "CHF" in report and "answered" in report


def test_no_questions_flag_skips_wait(mini_repo, settings, problem):
    q = [{"id": "q1", "question": "Which currency?", "default_assumption": "EUR", "blocking": True}]

    def boom(*a, **kw):
        raise AssertionError("must not be called with ask_questions=False")

    settings.ask_questions = False
    feats = ScriptedFeatures({"f1": [done()]})
    out = go(problem, mini_repo, settings, make_hooks(feats, post=boom, wait=boom), n=1, replies=[manager_json(1, q)])
    assert out.verdict == "full_green"
    assert "A (assumed): EUR" in feats.calls[0]["request"]


def test_stack_question_uses_the_same_mechanism(mini_repo, settings, problem):
    asked = {}

    def resolve(repo, settings_, llm, log, run_dir, ask):
        asked["answer"] = ask(Question(id="stack", question="cmd?", default_assumption="", blocking=True))
        return StackResolution(BUILTIN["python-pytest"], baseline(), "answer", "")

    def post(run_dir, qs, log):
        questions_mod.post_questions(run_dir, qs, log)
        if qs[0].id == "stack":
            questions_mod.save_answers(run_dir, {"stack": "pytest --junitxml={junit}"})

    settings.question_timeout_s = 5
    out = go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [done()]}), resolve=resolve, post=post),
             n=1)
    assert asked["answer"] == "pytest --junitxml={junit}"
    assert out.verdict == "full_green"

    settings.ask_questions = False  # --no-questions: the stack question is not asked either
    go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [done()]}), resolve=resolve, post=post), n=1,
       run_id="r2")
    assert asked["answer"] is None


def test_delivery_branch_created_in_pristine(mini_repo, settings, problem):
    before = snapshot(mini_repo)
    feats = ScriptedFeatures({"f1": [done()], "f2": [done()]})
    out = go(problem, mini_repo, settings, make_hooks(feats))
    assert out.delivery_branch == "factory/r1"
    assert git(mini_repo, "rev-parse", "factory/r1") == out.final_sha
    assert snapshot(mini_repo) == before  # HEAD and working tree untouched
    assert load_state(out.paths.run_dir).delivery_branch == "factory/r1"


def test_delivery_follows_each_feature(mini_repo, settings, problem):
    tips = []

    def f2(fc, request, feedback):
        tips.append(git(mini_repo, "rev-parse", "factory/r1"))  # already delivered after f1
        return done()(fc, request, feedback)

    feats = ScriptedFeatures({"f1": [done()], "f2": [f2]})
    out = go(problem, mini_repo, settings, make_hooks(feats))
    assert tips == [out.features[0].end_sha]


def test_delivery_failure_is_not_fatal(mini_repo, settings, problem, monkeypatch):
    def boom(*a, **kw):
        raise FactoryError("cannot fetch")

    monkeypatch.setattr(runner, "deliver_branch", boom)
    out = go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [done()]})), n=1)
    assert out.verdict == "full_green" and out.delivery_branch == ""
    assert any(not e["ok"] and "cannot fetch" in e["error"] for e in events_of(out, "delivery"))


def test_push_off_by_default_and_only_with_url(mini_repo, settings, problem, monkeypatch):
    pushed = []
    monkeypatch.setattr(runner, "push_branch", lambda *a: pushed.append(a))
    go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [done()]})), n=1)
    settings.push = True
    go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [done()]})), n=1, run_id="r2")  # no URL
    assert pushed == []


def test_push_success_lands_on_origin(mini_repo, settings, problem):
    settings.push = True
    out = go(problem, mini_repo.as_uri(), settings, make_hooks(ScriptedFeatures({"f1": [done()], "f2": [done()]})))
    assert git(mini_repo, "rev-parse", "refs/heads/factory/r1") == out.final_sha
    assert [e["ok"] for e in events_of(out, "push")] == [True, True]


def test_push_failure_is_not_fatal(mini_repo, settings, problem, monkeypatch):
    def boom(run_repo, url, branch):
        raise FactoryError("remote rejected")

    monkeypatch.setattr(runner, "push_branch", boom)
    settings.push = True
    out = go(problem, mini_repo.as_uri(), settings, make_hooks(ScriptedFeatures({"f1": [done()], "f2": [done()]})))
    assert out.verdict == "full_green"
    pushes = events_of(out, "push")
    assert len(pushes) == 3 and all(e["ok"] is False and "remote rejected" in e["error"] for e in pushes)  # 2 + the retry


def test_pristine_head_change_is_error(mini_repo, settings, problem):
    def meddle(fc, request, feedback):
        (mini_repo / "meddled.txt").write_text("x\n", encoding="utf-8", newline="\n")
        git(mini_repo, "add", "-A")
        git(mini_repo, "commit", "--no-verify", "-m", "meddle")
        return done()(fc, request, feedback)

    out = go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [meddle]})), n=1)
    assert out.verdict == "error"
    assert events_of(out, "pristine_changed")
    assert events_of(out, "run_end")[0]["verdict"] == "error"


def test_pristine_dirty_tree_is_error(mini_repo, settings, problem):
    def meddle(fc, request, feedback):
        (mini_repo / "calc.py").write_text("# edited\n", encoding="utf-8", newline="\n")
        return done()(fc, request, feedback)

    out = go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [meddle]})), n=1)
    assert out.verdict == "error"


def test_resume_skips_done_and_retries_running(mini_repo, settings, problem):
    first = ScriptedFeatures({"f1": [done()], "f2": [raising(KeyboardInterrupt())]})
    with pytest.raises(KeyboardInterrupt):
        go(problem, mini_repo, settings, make_hooks(first))
    run_dir = settings.runs_root / "r1"
    st = load_state(run_dir)
    assert [f.status for f in st.features] == ["done", "running"]
    f1_end = st.features[0].end_sha
    assert st.last_green_sha == f1_end

    def f2(fc, request, feedback):
        assert head(fc.repo) == f1_end  # reset to the last green sha
        assert not (fc.repo / "checkpoint.txt").exists()
        return done()(fc, request, feedback)

    second = ScriptedFeatures({"f2": [f2]})  # f1 must not run again
    mgr_calls = []
    hooks = make_hooks(second, make_features=lambda *a, **kw: mgr_calls.append(a))
    resume_settings = settings.model_copy(update={"run_budget_s": 777})
    out = runner.resume_run("r1", resume_settings, llm=FakeLLM({}), coder=FakeCoder([]), start_reporter=False,
                            hooks=hooks)
    assert out.verdict == "full_green" and [c["id"] for c in second.calls] == ["f2"]
    assert mgr_calls == []  # the Manager is not asked again
    assert "Feature 2" in second.calls[0]["request"]
    assert out.features[1].attempts == 2 and out.features[0].status == "done"
    assert git(mini_repo, "rev-parse", "factory/r1") == out.final_sha
    resume_events = events_of(out, "run_resume")
    assert len(resume_events) == 1 and resume_events[0]["run_id"] == "r1"
    assert load_state(run_dir).verdict == "full_green"
    assert second.calls[0]["deadline"] - runner._now() <= 777  # fresh budget, counted from now


def test_resume_gives_failed_feature_its_summary_as_feedback(mini_repo, settings, problem):
    settings.retry_failed_features = False
    go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [done()], "f2": [failed("edge case")]})))
    second = ScriptedFeatures({"f2": [done()]})
    out = runner.resume_run("r1", settings, llm=FakeLLM({}), coder=FakeCoder([]), start_reporter=False,
                            hooks=make_hooks(second))
    assert second.calls[0]["feedback"] == "edge case" and out.verdict == "full_green"
    assert len(second.calls) == 1


def test_resume_unknown_run(settings):
    with pytest.raises(FactoryError, match="nope"):
        runner.resume_run("nope", settings, llm=FakeLLM({}), coder=FakeCoder([]), start_reporter=False,
                          hooks=make_hooks(ScriptedFeatures({})))


def test_resume_reuses_answers(mini_repo, settings, problem):
    q = [{"id": "q1", "question": "Which currency?", "default_assumption": "EUR", "blocking": True}]
    with pytest.raises(KeyboardInterrupt):
        go(problem, mini_repo, settings,
           make_hooks(ScriptedFeatures({"f1": [raising(KeyboardInterrupt(), checkpoint=False)]})),
           n=1, replies=[manager_json(1, q)])
    second = ScriptedFeatures({"f1": [done()]})
    runner.resume_run("r1", settings, llm=FakeLLM({}), coder=FakeCoder([]), start_reporter=False,
                      hooks=make_hooks(second))
    assert "A (assumed): EUR" in second.calls[0]["request"]


def test_stack_unknown_verdict(mini_repo, settings, problem):
    def resolve(*a, **kw):
        raise StackUnknown("no test command")

    feats = ScriptedFeatures({})
    hooks = make_hooks(feats, resolve=resolve, make_features=lambda *a, **kw: pytest.fail("manager must not run"))
    out = go(problem, mini_repo, settings, hooks)
    assert out.verdict == "stack_unknown" and out.features == [] and feats.calls == []
    assert events_of(out, "run_end")[0]["verdict"] == "stack_unknown"
    assert "stack_unknown" in out.paths.report.read_text(encoding="utf-8")


def test_other_stack_errors_propagate_as_error(mini_repo, settings, problem):
    def resolve(*a, **kw):
        raise FactoryError("proxy down")

    with pytest.raises(FactoryError, match="proxy down"):
        go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({}), resolve=resolve))
    end = [e for e in RunLog(settings.runs_root / "r1" / "events.jsonl").read() if e["kind"] == "run_end"][0]
    assert end["verdict"] == "error" and "proxy down" in end["error"]


def test_zero_test_repo_proceeds(mini_repo, settings, problem):
    feats = ScriptedFeatures({"f1": [done()]})
    out = go(problem, mini_repo, settings, make_hooks(feats, base=baseline(passed=(), empty=True)), n=1)
    assert out.verdict == "full_green" and len(feats.calls) == 1


def test_run_budget_stops_before_next_feature(mini_repo, settings, problem, monkeypatch):
    clock = {"t": 0.0}
    monkeypatch.setattr(runner, "_now", lambda: clock["t"])
    settings.run_budget_s = 100

    def f1(fc, request, feedback):
        clock["t"] += 150  # the first feature eats the whole budget
        return done()(fc, request, feedback)

    feats = ScriptedFeatures({"f1": [f1], "f2": [done()]})
    out = go(problem, mini_repo, settings, make_hooks(feats))
    assert [c["id"] for c in feats.calls] == ["f1"]
    assert feats.calls[0]["deadline"] == 100
    assert [f.status for f in out.features] == ["done", "pending"]
    assert out.verdict == "partial"
    assert events_of(out, "budget_exceeded")


def test_run_budget_skips_retry_pass(mini_repo, settings, problem, monkeypatch):
    clock = {"t": 0.0}
    monkeypatch.setattr(runner, "_now", lambda: clock["t"])
    settings.run_budget_s = 100

    def f2(fc, request, feedback):
        clock["t"] += 150
        return failed()(fc, request, feedback)

    feats = ScriptedFeatures({"f1": [done()], "f2": [f2]})
    out = go(problem, mini_repo, settings, make_hooks(feats))
    assert [c["id"] for c in feats.calls] == ["f1", "f2"] and out.verdict == "partial"


def test_report_has_feature_table_and_branch(mini_repo, settings, problem):
    def f1(fc, request, feedback):
        fc.log.log("orchestrator", "secrets_found", feature="f1", hits=["app/config.py:3 (aws-key)"])
        fc.log.log("orchestrator", "standards_found", feature="f1", loop=1, hits=["src/App.jsx:1 (sunset-foreign-ui)"])
        fc.log.log("orchestrator", "tests_wrong_reason", feature="f1", attempt=1,
                   tests={"tests.test_x::test_a": "TypeError: bad setup"})
        fc.log.log("orchestrator", "destructive_blocked", feature="f1", stage="coder", loop=1,
                   hits=["db/reset.sql:1 (drop-database)"])
        return done(approved=False)(fc, request, feedback)

    q = [{"id": "q1", "question": "Which currency?", "default_assumption": "EUR", "blocking": False}]
    feats = ScriptedFeatures({"f1": [f1], "f2": [failed("could not make it"), failed("still not")]})
    base = baseline(passed=("tests.test_calc::test_add",), failed=("tests.test_calc::test_legacy",))
    out = go(problem, mini_repo, settings, make_hooks(feats, base=base), replies=[manager_json(2, q)])
    report = out.paths.report.read_text(encoding="utf-8")
    assert "# Run report: r1" in report
    assert "Verdict: partial" in report
    assert "factory/r1" in report and f"git -C {mini_repo} checkout factory/r1" in report
    assert "Human input: " in report
    assert "| f1 | Feature 1 | done | 1 | 2/2 | 1/1 |" in report
    assert "| f2 | Feature 2 | failed | 2 | 0/2 | 0/0 |" in report
    assert "python-pytest" in report and "detected" in report
    assert "Which currency?" in report and "EUR" in report and "assumed" in report
    assert "tests.test_calc::test_legacy" in report  # known-failing baseline test
    assert "app/config.py:3" in report  # secrets finding (file and line only)
    assert "Standards fixes: 1" in report and "src/App.jsx:1 (sunset-foreign-ui)" in report
    assert "TypeError: bad setup" in report  # test quality, per feature
    assert "## Usage" in report and "## Test quality" in report
    assert "## Guardrails" in report
    assert "| Destructive operations | 1 | 0 | 0 command(s) refused; last: db/reset.sql:1 (drop-database) |" in report
    assert "| Secrets | 1 | 0 |  |" in report
    table = runner._usage_table({"planner": {"calls": 3, "failed": 0, "tokens": 1200, "seconds": 75.0},
                                 "reviewer": {"calls": 1, "failed": 0, "tokens": 90, "seconds": 0.5},
                                 "coder": {"calls": 2, "failed": 0, "tokens": 5000, "seconds": None}})
    assert "| Agent | Calls | Failed | Tokens | Model time |" in table and "| planner | 3 | 0 | 1200 | 1m 15s |" in table
    assert "| reviewer | 1 | 0 | 90 | 0.5s |" in table and "| coder | 2 | 0 | 5000 | not measured |" in table


def test_final_status_snapshot_uses_team_export_and_prices(mini_repo, settings, problem, monkeypatch, tmp_path):
    seen = []
    real = runner.write_status

    def spy(*args, **kwargs):
        seen.append((args, kwargs))
        return real(*args, **kwargs)

    monkeypatch.setattr(runner, "write_status", spy)
    settings.team_name = "team-y"
    settings.status_export_path = tmp_path / "export" / "status.md"
    settings.prices_per_mtok = {"planner": 1.5}
    out = go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [done()]})), n=1)
    assert len(seen) == 1
    args, kwargs = seen[0]
    merged = dict(zip(["run_dir", "runs_root", "team", "export_path", "prices_per_mtok"], args)) | kwargs
    assert merged == {"run_dir": out.paths.run_dir, "runs_root": settings.runs_root, "team": "team-y",
                      "export_path": settings.status_export_path, "prices_per_mtok": {"planner": 1.5}}
    status = json.loads((out.paths.run_dir / "status.json").read_text(encoding="utf-8"))
    assert status["verdict"] == "full_green" and status["delivery_branch"] == "factory/r1"
    assert status["commits"] == 2  # the plan and f1, counted from the run copy's start sha
    assert (tmp_path / "export" / "status.md").exists()


def test_reporter_failure_never_changes_the_verdict(mini_repo, settings, problem, monkeypatch):
    def boom(*a, **kw):
        raise OSError("disk full")

    monkeypatch.setattr(runner, "write_status", boom)
    monkeypatch.setattr(runner, "_start_reporter", boom)
    out = go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [done()]})), n=1, start_reporter=True)
    assert out.verdict == "full_green"
    assert any(e["kind"] == "reporter_error" for e in events_of(out))


def test_reporter_is_started_and_stopped(mini_repo, settings, problem, monkeypatch):
    calls = []
    proc = object()
    monkeypatch.setattr(runner, "_start_reporter", lambda s, run_dir: calls.append(("start", run_dir)) or proc)
    monkeypatch.setattr(runner, "_stop_reporter", lambda p: calls.append(("stop", p)))
    out = go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [done()]})), n=1, start_reporter=True)
    assert calls == [("start", out.paths.run_dir), ("stop", proc)]


def test_interrupt_leaves_checkpoint_and_running_state(mini_repo, settings, problem):
    feats = ScriptedFeatures({"f1": [done()], "f2": [raising(KeyboardInterrupt())]})
    with pytest.raises(KeyboardInterrupt):
        go(problem, mini_repo, settings, make_hooks(feats))
    run_dir = settings.runs_root / "r1"
    repo = run_dir / "repo"
    assert (repo / "checkpoint.txt").exists() and not (repo / "junk.txt").exists()  # reset to the checkpoint
    assert snapshot(repo)[1] == ""
    st = load_state(run_dir)
    assert [(f.id, f.status) for f in st.features] == [("f1", "done"), ("f2", "running")]
    assert st.verdict == "error"
    end = [e for e in RunLog(run_dir / "events.jsonl").read() if e["kind"] == "run_end"][0]
    assert end["verdict"] == "error" and "KeyboardInterrupt" in end["error"]
    assert (run_dir / "status.json").exists()  # the final status is written on the way out too
    assert (run_dir / "report.md").exists()


def test_exception_in_feature_logs_run_end_with_error_then_reraises(mini_repo, settings, problem, monkeypatch):
    monkeypatch.setattr(runner, "preflight", _proxy_down)
    feats = ScriptedFeatures({"f1": [raising(RuntimeError("kaboom"), checkpoint=False)]})
    with pytest.raises(RuntimeError, match="kaboom"):
        go(problem, mini_repo, settings, make_hooks(feats), n=1)
    events = RunLog(settings.runs_root / "r1" / "events.jsonl").read()
    end = [e for e in events if e["kind"] == "run_end"][0]
    assert end["verdict"] == "error" and "RuntimeError: kaboom" in end["error"]


def _proxy_down(settings):
    raise FactoryError("LiteLLM proxy not reachable")


def test_feature_error_fails_only_that_feature_and_the_run_goes_on(mini_repo, settings, problem, monkeypatch):
    monkeypatch.setattr(runner, "preflight", lambda settings: None)  # the proxy is up: the error was this feature's
    settings.retry_failed_features = False
    feats = ScriptedFeatures({"f1": [done()], "f2": [raising(RuntimeError("bad json"), checkpoint=False)],
                              "f3": [done()]})
    out = go(problem, mini_repo, settings, make_hooks(feats), n=3)
    assert [c["id"] for c in feats.calls] == ["f1", "f2", "f3"]
    assert [f.status for f in out.features] == ["done", "failed", "done"]
    f2 = out.features[1]
    assert f2.summary == "error: RuntimeError: bad json"
    assert f2.start_sha == f2.end_sha == out.features[0].end_sha
    assert (f2.new_passed, f2.new_total, f2.holdout_passed, f2.holdout_total) == (0, 0, 0, 0)
    assert out.verdict == "partial"
    assert [e["id"] for e in events_of(out, "feature_error")] == ["f2"]
    assert "RuntimeError" in events_of(out, "feature_error")[0]["error"]
    assert out.features[2].start_sha == out.features[0].end_sha  # f3 builds on f1's green commit
    assert load_state(out.paths.run_dir).verdict == "partial"


def test_feature_error_resets_tree_to_last_green(mini_repo, settings, problem, monkeypatch):
    monkeypatch.setattr(runner, "preflight", lambda settings: None)
    settings.retry_failed_features = False

    def dirty_then_raise(fc, request, feedback):
        (fc.repo / "half.txt").write_text("half\n", encoding="utf-8", newline="\n")
        raise ValueError("oops")

    out = go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [dirty_then_raise]})), n=1)
    assert out.features[0].status == "failed" and out.verdict == "no_progress"
    assert not (out.paths.repo / "half.txt").exists() and snapshot(out.paths.repo)[1] == ""


def test_feature_error_is_retried_with_its_summary_as_feedback(mini_repo, settings, problem, monkeypatch):
    monkeypatch.setattr(runner, "preflight", lambda settings: None)
    feats = ScriptedFeatures({"f1": [raising(RuntimeError("429"), checkpoint=False), done()]})
    out = go(problem, mini_repo, settings, make_hooks(feats), n=1)
    assert out.verdict == "full_green" and out.features[0].attempts == 2
    assert feats.calls[1]["feedback"] == "error: RuntimeError: 429"


def test_feature_error_summary_is_capped(mini_repo, settings, problem, monkeypatch):
    monkeypatch.setattr(runner, "preflight", lambda settings: None)
    settings.retry_failed_features = False
    feats = ScriptedFeatures({"f1": [raising(RuntimeError("x" * 1000), checkpoint=False)]})
    out = go(problem, mini_repo, settings, make_hooks(feats), n=1)
    assert len(out.features[0].summary) == 300


def test_feature_error_with_proxy_down_still_aborts_and_stays_resumable(mini_repo, settings, problem, monkeypatch):
    monkeypatch.setattr(runner, "preflight", _proxy_down)
    feats = ScriptedFeatures({"f1": [done()], "f2": [raising(RuntimeError("conn refused"), checkpoint=False)],
                              "f3": [done()]})
    with pytest.raises(RuntimeError, match="conn refused"):  # the original error, not the preflight's
        go(problem, mini_repo, settings, make_hooks(feats), n=3)
    assert [c["id"] for c in feats.calls] == ["f1", "f2"]
    st = load_state(settings.runs_root / "r1")
    assert [f.status for f in st.features] == ["done", "running", "pending"] and st.verdict == "error"


def test_feature_error_on_retry_keeps_a_partial_feature_partial(mini_repo, settings, problem, monkeypatch):
    monkeypatch.setattr(runner, "preflight", lambda settings: None)

    def partial(fc, request, feedback):
        start = head(fc.repo)
        (fc.repo / "p.txt").write_text("p\n", encoding="utf-8", newline="\n")
        end = commit_all(fc.repo, "factory: f1 green after loop 1")
        return _outcome("f1", "partial", start, end, new=(1, 2), approved=None, summary="1 of 2")

    feats = ScriptedFeatures({"f1": [partial, raising(RuntimeError("rate limit"), checkpoint=False)]})
    out = go(problem, mini_repo, settings, make_hooks(feats), n=1)
    fs = out.features[0]
    tip = git(out.paths.repo, "rev-parse", "HEAD")
    assert fs.status == "partial" and fs.summary == "error: RuntimeError: rate limit"
    assert fs.end_sha == tip and (out.paths.repo / "p.txt").exists()
    assert out.verdict == "partial"


def test_missing_problem_file_fails_before_any_run_dir(mini_repo, settings, tmp_path):
    with pytest.raises(FactoryError, match="problem"):
        runner.run_problem(tmp_path / "missing.md", str(mini_repo), settings, llm=FakeLLM({}),
                           coder=FakeCoder([]), run_id="r1", start_reporter=False,
                           hooks=make_hooks(ScriptedFeatures({})))
    assert not (settings.runs_root / "r1").exists()


def test_stages_are_reached_through_hooks_only():
    # the stack resolver, Analyst and run_feature are imported lazily by _default_hooks, never at module level
    assert not any(hasattr(runner, name) for name in ("resolve_stack", "run_feature", "build_context", "make_features"))


# ---- integration carry items ----

def test_overrides_are_saved_and_reapplied_on_resume(mini_repo, settings, problem):
    overrides = {"coder": "aider", "stack": "python-pytest", "test_cmd": ["pytest", "-q"], "push": True,
                 "ask_questions": False, "team_name": "team-z", "run_budget_s": 1}  # last one is not an override key
    first = ScriptedFeatures({"f1": [done()], "f2": [raising(KeyboardInterrupt())]})
    with pytest.raises(KeyboardInterrupt):
        runner.run_problem(problem, str(mini_repo), settings, llm=FakeLLM({"manager": [manager_json(2)]}),
                           coder=FakeCoder([]), run_id="r1", start_reporter=False, hooks=make_hooks(first),
                           overrides=overrides)
    saved = load_state(settings.runs_root / "r1").overrides
    assert saved == {k: v for k, v in overrides.items() if k != "run_budget_s"}

    fresh = settings.model_copy()  # what `factory resume r1` loads: none of the flags
    assert fresh.push is False and fresh.team_name == "promptstorm" and fresh.coder == "openhands"
    second = ScriptedFeatures({"f2": [done()]})
    runner.resume_run("r1", fresh, llm=FakeLLM({}), coder=FakeCoder([]), start_reporter=False,
                      hooks=make_hooks(second))
    seen = second.contexts[0].settings
    assert (seen.coder, seen.stack, seen.test_cmd, seen.push, seen.ask_questions, seen.team_name) == (
        "aider", "python-pytest", ["pytest", "-q"], True, False, "team-z")
    assert seen.run_budget_s == 1000  # not an override key


def test_partial_that_stays_partial_on_retry_ends_at_head(mini_repo, settings, problem):
    def partial(fc, request, feedback):
        start = head(fc.repo)
        (fc.repo / "p.txt").write_text("p\n", encoding="utf-8", newline="\n")
        end = commit_all(fc.repo, "factory: f1 green after loop 1")
        return _outcome("f1", "partial", start, end, new=(1, 2), approved=None, summary="1 of 2")

    def retry_adds_nothing(fc, request, feedback):
        return _outcome("f1", "failed", "", "", new=(0, 2), approved=None, summary="no luck")  # no usable shas

    feats = ScriptedFeatures({"f1": [partial, retry_adds_nothing]})
    out = go(problem, mini_repo, settings, make_hooks(feats), n=1)
    fs = out.features[0]
    tip = git(out.paths.repo, "rev-parse", "HEAD")
    assert fs.status == "partial" and fs.summary == "no luck"
    assert fs.end_sha == tip and load_state(out.paths.run_dir).last_green_sha == tip
    assert git(mini_repo, "rev-parse", "factory/r1") == tip


def test_last_push_is_retried_once(mini_repo, settings, problem, monkeypatch):
    calls = []

    def flaky(run_repo, url, branch):
        calls.append(branch)
        if len(calls) < 3:  # f1's push and f2's push fail; the end-of-run retry succeeds
            raise FactoryError("network down")

    monkeypatch.setattr(runner, "push_branch", flaky)
    settings.push = True
    out = go(problem, mini_repo.as_uri(), settings, make_hooks(ScriptedFeatures({"f1": [done()], "f2": [done()]})))
    pushes = events_of(out, "push")
    assert [e["ok"] for e in pushes] == [False, False, True]
    assert [bool(e.get("retry")) for e in pushes] == [False, False, True]
    assert out.verdict == "full_green"


def test_last_push_retry_is_only_once_and_never_fatal(mini_repo, settings, problem, monkeypatch):
    def boom(run_repo, url, branch):
        raise FactoryError("remote rejected")

    monkeypatch.setattr(runner, "push_branch", boom)
    settings.push = True
    out = go(problem, mini_repo.as_uri(), settings, make_hooks(ScriptedFeatures({"f1": [done()]})), n=1)
    assert len(events_of(out, "push")) == 2 and out.verdict == "full_green"  # the push and one retry
    assert "Push: FAILED" in out.paths.report.read_text(encoding="utf-8")


def test_no_push_retry_when_the_last_push_succeeded(mini_repo, settings, problem):
    settings.push = True
    out = go(problem, mini_repo.as_uri(), settings, make_hooks(ScriptedFeatures({"f1": [done()]})), n=1)
    assert [e["ok"] for e in events_of(out, "push")] == [True]


def test_report_says_code_is_in_run_copy_when_delivery_fails(mini_repo, settings, problem, monkeypatch):
    def boom(*a, **kw):
        raise FactoryError("cannot fetch")

    monkeypatch.setattr(runner, "deliver_branch", boom)
    out = go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [done()]})), n=1)
    report = out.paths.report.read_text(encoding="utf-8")
    assert "nothing was delivered" not in report
    assert "NOT created" in report and f"the code is in the run copy: {out.paths.repo}" in report


def test_report_says_nothing_to_deliver_when_no_feature_went_green(mini_repo, settings, problem):
    out = go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [failed(), failed()]})), n=1)
    report = out.paths.report.read_text(encoding="utf-8")
    assert "no feature went green" in report and "NOT created" not in report


def test_report_shows_per_feature_plan_summaries(mini_repo, settings, problem):
    def f1(fc, request, feedback):
        plans = fc.run_dir / "plans"
        plans.mkdir()
        (plans / "f1.json").write_text(json.dumps({"summary": "Add the cart\nmodel"}), encoding="utf-8")
        return done()(fc, request, feedback)

    out = go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [f1], "f2": [done()]})))
    report = out.paths.report.read_text(encoding="utf-8")
    assert not (out.paths.run_dir / "plan.json").exists()  # run_feature writes plans/<id>.json only
    assert "Plan f1: Add the cart model" in report and "Plan f2" not in report


def test_events_of_a_running_feature_carry_its_id(mini_repo, settings, problem):
    def f1(fc, request, feedback):
        fc.log.log("coder", "coder_call", tokens=5)  # as the coder and the llm client do: no feature field
        return done()(fc, request, feedback)

    out = go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [f1], "f2": [done()]})))
    assert [e.get("feature") for e in events_of(out, "coder_call")] == ["f1"]
    assert all("feature" not in e for e in events_of(out, "run_start") + events_of(out, "run_end"))
    assert RunLog(out.paths.events).feature is None


# ---- repo URLs carry credentials: shown without them, used with them ----

SECRET_URL = "https://bob:s3cret@example.com/acme/shop.git"


def _with_secret_url(monkeypatch, mini_repo, pushes):
    monkeypatch.setattr(runner, "resolve_repo", lambda source, root, ref=None: Pristine(path=mini_repo, url=source))

    def push(run_repo, url, branch):
        pushes.append(url)
        raise FactoryError(f"git command failed: git push {url} +HEAD:refs/heads/{branch} (cwd=x): fatal: denied")

    monkeypatch.setattr(runner, "push_branch", push)


def test_repo_url_credentials_are_not_logged_or_displayed(mini_repo, settings, problem, monkeypatch):
    pushes = []
    _with_secret_url(monkeypatch, mini_repo, pushes)
    settings.push = True
    settings.retry_failed_features = False
    out = go(problem, SECRET_URL, settings, make_hooks(ScriptedFeatures({"f1": [done()]})), n=1)

    assert pushes and set(pushes) == {SECRET_URL}  # git itself still gets the real URL
    assert load_state(out.paths.run_dir).url == SECRET_URL  # needed to push again on resume
    for path in (out.paths.events, out.paths.report, out.paths.run_dir / "status.md"):
        if path.exists():
            assert "s3cret" not in path.read_text(encoding="utf-8"), path.name
    assert events_of(out, "run_start")[0]["repo_source"] == "https://example.com/acme/shop.git"
    assert load_state(out.paths.run_dir).repo_source == "https://example.com/acme/shop.git"
    push_events = events_of(out, "push")
    assert push_events and all("s3cret" not in e["error"] and "bob" not in e["error"] for e in push_events)
    assert "denied" in push_events[0]["error"]


# ---- the delivery end: build check, then the GitHub steps ----

from factory.ship import ShipResult  # noqa: E402
from factory.verifier import BuildResult  # noqa: E402

GITHUB_URL = "https://github.com/acme/shop.git"
PASSED = BuildResult("passed", ["npm", "run", "build"], "built")


class Spy:
    """A stand-in for the build_check / ship hooks that records its calls."""

    def __init__(self, result=None, error: Exception | None = None, side_effect=None):
        self.calls, self.result, self.error, self.side_effect = [], result, error, side_effect

    def __call__(self, *args):
        self.calls.append(args)
        if self.side_effect:
            self.side_effect(*args)
        if self.error:
            raise self.error
        return self.result


def _github(monkeypatch, mini_repo, push_error: Exception | None = None, url=GITHUB_URL):
    monkeypatch.setattr(runner, "resolve_repo", lambda source, root, ref=None: Pristine(path=mini_repo, url=source))

    def push(run_repo, url_, branch):
        if push_error:
            raise push_error

    monkeypatch.setattr(runner, "push_branch", push)
    return url


def test_build_check_runs_without_push_and_a_failed_build_is_not_full_green(mini_repo, settings, problem):
    # run 20261211-222201: the build failed and the merge was blocked, yet the run said full_green
    build, ship_spy = Spy(BuildResult("failed", ["npm", "run", "build"], "boom")), Spy()
    out = go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [done()]}), build_check=build,
                                                      ship=ship_spy), n=1)
    assert out.verdict == "partial"
    assert [(e["to"], e["reason"]) for e in events_of(out, "verdict_downgraded")] == [
        ("partial", "the build check failed")]
    assert events_of(out, "run_end")[0]["verdict"] == "partial"
    (repo, profile, seen_settings), = build.calls
    assert repo == out.paths.repo and profile.name == "python-pytest" and seen_settings is settings
    (event,) = events_of(out, "build_check")
    assert (event["agent"], event["status"], event["cmd"], event["tail"]) == (
        "orchestrator", "failed", ["npm", "run", "build"], "boom")
    assert ship_spy.calls == []  # no push: no GitHub steps
    assert events_of(out, "pr") == []
    assert events_of(out, "build_check")[0]["ts"] <= events_of(out, "run_end")[0]["ts"]
    assert [e["kind"] for e in events_of(out)].index("build_check") < [e["kind"] for e in events_of(out)].index("run_end")


def test_build_check_off_or_nothing_built_does_not_run(mini_repo, settings, problem):
    build = Spy(PASSED)
    settings.build_check = False
    go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [done()]}), build_check=build), n=1)
    assert build.calls == []
    settings.build_check = True
    out = go(problem, mini_repo, settings,
             make_hooks(ScriptedFeatures({"f1": [failed(), failed()], "f2": [failed(), failed()]}), build_check=build),
             run_id="r2")
    assert out.verdict == "no_progress" and build.calls == [] and events_of(out, "build_check") == []


def test_build_check_that_raises_is_logged_as_not_checked_and_the_run_goes_on(mini_repo, settings, problem):
    build = Spy(error=RuntimeError("tool broke"))
    out = go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [done()]}), build_check=build), n=1)
    (event,) = events_of(out, "build_check")
    assert out.verdict == "full_green" and event["status"] == "not_checked" and "tool broke" in event["tail"]


def test_partial_runs_are_built_too(mini_repo, settings, problem):
    build = Spy(PASSED)
    out = go(problem, mini_repo, settings,
             make_hooks(ScriptedFeatures({"f1": [done()], "f2": [failed(), failed()]}), build_check=build))
    assert out.verdict == "partial" and len(build.calls) == 1


def test_ship_runs_only_with_push_a_github_url_and_the_pushed_head(mini_repo, settings, problem, monkeypatch):
    url = _github(monkeypatch, mini_repo)
    settings.push = True
    ship_spy = Spy(ShipResult(pr_number=5, pr_url="https://github.com/acme/shop/pull/5"))
    out = go(problem, url, settings, make_hooks(ScriptedFeatures({"f1": [done()], "f2": [done()]}),
                                                build_check=Spy(PASSED), ship=ship_spy))
    (inp,) = ship_spy.calls[0]
    assert len(ship_spy.calls) == 1
    assert (inp.url, inp.branch, inp.run_id, inp.verdict, inp.ref) == (url, "factory/r1", "r1", "full_green", None)
    assert inp.pushed_sha == out.final_sha == head(out.paths.repo)
    assert inp.build == PASSED and [f.id for f in inp.features] == ["f1", "f2"] and inp.problem.startswith("Build a small shop")
    assert inp.run_dir == out.paths.run_dir and inp.settings is settings
    assert any(e["kind"] == "build_check" for e in inp.events) and not any(e["kind"] == "run_end" for e in inp.events)
    state = load_state(out.paths.run_dir)
    assert (state.pr_number, state.pr_url) == (5, "https://github.com/acme/shop/pull/5")
    assert events_of(out, "pr") == []  # the hook logs its own events; the runner logs a `pr` event only to skip


def test_ship_input_body_is_the_report_without_local_paths(mini_repo, settings, problem, monkeypatch):
    url = _github(monkeypatch, mini_repo)
    settings.push = True
    ship_spy = Spy()
    out = go(problem, url, settings, make_hooks(ScriptedFeatures({"f1": [done()]}), ship=ship_spy), n=1)
    body = ship_spy.calls[0][0].body
    # summary, ledger and gate results on top (factory/ledger.py), then the report
    assert body.startswith("## What changed and why") and "\n# Run report: r1" in body
    assert "Verdict: full_green" in body
    assert "Delivery branch: factory/r1" in body and "| f1 | Feature 1 | done |" in body
    for local in (str(mini_repo), str(out.paths.repo), str(out.paths.run_dir), "Check it out", "Run copy", "## Delivery"):
        assert local not in body, local
    report = out.paths.report.read_text(encoding="utf-8")  # the file report keeps them
    assert "Run copy: " in report and "Check it out: git -C" in report and "## Delivery" in report


@pytest.mark.parametrize("setup, reason", [
    ("local", "no repo URL"),
    ("gitlab", "not a GitHub URL"),
    ("push_failed", "push failed"),
    ("pr_off", "pull requests are off"),
])
def test_ship_is_skipped_with_a_reason_when_push_is_on(mini_repo, settings, problem, monkeypatch, setup, reason):
    settings.push = True
    source = str(mini_repo)
    if setup == "gitlab":
        source = _github(monkeypatch, mini_repo, url="https://gitlab.com/acme/shop.git")
        source = "https://gitlab.com/acme/shop.git"
    elif setup == "push_failed":
        source = _github(monkeypatch, mini_repo, push_error=FactoryError("rejected"))
    elif setup == "pr_off":
        source = _github(monkeypatch, mini_repo)
        settings.pr = False
    ship_spy = Spy()
    out = go(problem, source, settings, make_hooks(ScriptedFeatures({"f1": [done()]}), ship=ship_spy), n=1)
    assert ship_spy.calls == [] and out.verdict == "full_green"
    (event,) = events_of(out, "pr")
    assert event["ok"] is False and event["skipped"] is True and reason in event["reason"]
    assert "PR: skipped (" in out.paths.report.read_text(encoding="utf-8")


def test_no_pr_event_and_no_ship_when_push_is_off(mini_repo, settings, problem, monkeypatch):
    url = _github(monkeypatch, mini_repo)
    ship_spy = Spy()
    out = go(problem, url, settings, make_hooks(ScriptedFeatures({"f1": [done()]}), ship=ship_spy), n=1)
    assert ship_spy.calls == [] and events_of(out, "pr") == []


def test_no_ship_when_nothing_was_built(mini_repo, settings, problem, monkeypatch):
    url = _github(monkeypatch, mini_repo)
    settings.push = True
    ship_spy = Spy()
    out = go(problem, url, settings, make_hooks(ScriptedFeatures({"f1": [failed(), failed()]}), ship=ship_spy), n=1)
    assert out.verdict == "no_progress" and ship_spy.calls == [] and events_of(out, "pr") == []


def test_a_ship_hook_that_raises_is_contained(mini_repo, settings, problem, monkeypatch):
    url = _github(monkeypatch, mini_repo)
    settings.push = True
    out = go(problem, url, settings,
             make_hooks(ScriptedFeatures({"f1": [done()]}), ship=Spy(error=RuntimeError("gh exploded"))), n=1)
    assert out.verdict == "full_green" and load_state(out.paths.run_dir).verdict == "full_green"
    assert events_of(out, "run_end") and out.paths.report.exists()
    assert any(e["what"] == "delivery_end" and "gh exploded" in e["error"] for e in events_of(out, "reporter_error"))


def test_ship_never_changes_the_verdict_even_when_it_reports_trouble(mini_repo, settings, problem, monkeypatch):
    url = _github(monkeypatch, mini_repo)
    settings.push = True

    def trouble(inp):
        inp.log.log("orchestrator", "pr", ok=False, error="HTTP 401")
        inp.log.log("orchestrator", "merge", ok=False, blocked=["the build check failed"])

    out = go(problem, url, settings, make_hooks(ScriptedFeatures({"f1": [done()], "f2": [failed(), failed()]}),
                                                ship=Spy(side_effect=trouble)))
    assert out.verdict == "partial"


def test_delivery_section_in_the_file_report_lists_every_step(mini_repo, settings, problem, monkeypatch):
    url = _github(monkeypatch, mini_repo)
    settings.push = True

    def delivered(inp):
        log = inp.log
        log.log("orchestrator", "pr", ok=True, action="created", number=5, url="https://github.com/acme/shop/pull/5",
                draft=False, base="main")
        log.log("orchestrator", "pr_review", ok=True)
        log.log("orchestrator", "pr_checks", result="passed", failed=[], counts={"pass": 1})
        log.log("orchestrator", "merge", ok=True, sha="abcdef1234")

    out = go(problem, url, settings, make_hooks(ScriptedFeatures({"f1": [done()]}), build_check=Spy(PASSED),
                                                ship=Spy(side_effect=delivered)), n=1)
    report = out.paths.report.read_text(encoding="utf-8")
    section = report[report.index("## Delivery"):report.index("## Stack")]
    assert section.splitlines()[2:8] == [
        "Build: passed (npm run build)", "PR: https://github.com/acme/shop/pull/5", "Review comment: posted",
        "Checks: passed", "Merge: merged abcdef1", "Deploy: off"]
    status = json.loads((out.paths.run_dir / "status.json").read_text(encoding="utf-8"))
    assert status["delivery"]["pr"]["number"] == 5 and status["delivery"]["merge"]["sha"] == "abcdef1234"


def test_report_without_delivery_still_has_the_section(mini_repo, settings, problem):
    out = go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [done()]})), n=1)
    report = out.paths.report.read_text(encoding="utf-8")
    assert report.index("Human input:") < report.index("## Delivery") < report.index("## Stack")
    assert "PR: none" in report and "Merge: off" in report


def test_an_aborted_run_neither_builds_nor_ships(mini_repo, settings, problem, monkeypatch):
    url = _github(monkeypatch, mini_repo)
    settings.push = True
    build, ship_spy = Spy(PASSED), Spy()
    feats = ScriptedFeatures({"f1": [done()], "f2": [raising(KeyboardInterrupt())]})
    with pytest.raises(KeyboardInterrupt):
        go(problem, url, settings, make_hooks(feats, build_check=build, ship=ship_spy))
    assert build.calls == [] and ship_spy.calls == []


def test_resume_ships_again_and_the_overrides_include_merge_and_deploy(mini_repo, settings, problem, monkeypatch):
    url = _github(monkeypatch, mini_repo)
    overrides = {"push": True, "merge": True, "deploy": True}
    settings.push = settings.merge = settings.deploy = True
    first = Spy(ShipResult(pr_number=8, pr_url="https://github.com/acme/shop/pull/8"))
    runner.run_problem(problem, url, settings, llm=FakeLLM({"manager": [manager_json(1)]}), coder=FakeCoder([]),
                       run_id="r1", start_reporter=False, overrides=overrides,
                       hooks=make_hooks(ScriptedFeatures({"f1": [done()]}), ship=first))
    assert load_state(settings.runs_root / "r1").overrides == overrides
    fresh = settings.model_copy(update={"push": False, "merge": False, "deploy": False})
    second = Spy()
    runner.resume_run("r1", fresh, llm=FakeLLM({}), coder=FakeCoder([]), start_reporter=False,
                      hooks=make_hooks(ScriptedFeatures({}), ship=second))
    (inp,) = second.calls[0]
    assert (inp.settings.push, inp.settings.merge, inp.settings.deploy) == (True, True, True)
    assert inp.pushed_sha == head(settings.runs_root / "r1" / "repo")
    assert load_state(settings.runs_root / "r1").pr_number == 8  # a ship that returns no PR keeps the known one


def test_render_report_matches_write_report_and_for_pr_drops_local_paths(mini_repo, settings, problem):
    out = go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [done()]})), n=1)
    state = load_state(out.paths.run_dir)
    events = RunLog(out.paths.events).read()
    file_text = runner.render_report(out.paths, out, state, events)
    assert str(out.paths.repo) in file_text and "## Delivery" in file_text
    pr_text = runner.render_report(out.paths, out, state, events, for_pr=True)
    assert str(out.paths.repo) not in pr_text and str(mini_repo) not in pr_text and "## Delivery" not in pr_text
    assert "# Features".lstrip("# ") in pr_text and "## Features" in pr_text


def test_the_report_names_dropped_criteria_unread_files_and_flaky_tests(mini_repo, settings, problem):
    out = go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [done()]})), n=1)
    state = load_state(out.paths.run_dir)
    log = RunLog(out.paths.events)
    log.log("orchestrator", "plan", feature="f1", missing_criteria=["mul(0, 5) == 0"])
    log.log("orchestrator", "review_partial", feature="f1", files=["calc.py"])
    log.log("orchestrator", "flaky_tests", feature="f1", tests=["tests/test_calc.py::test_add"])
    for for_pr in (False, True):
        text = runner.render_report(out.paths, out, state, log.read(), for_pr=for_pr)
        assert "mul(0, 5) == 0" in text and "did not see all of: calc.py" in text
        assert "(flaky): tests/test_calc.py::test_add" in text


def test_run_removes_database_and_cloud_variables_before_anything_runs(mini_repo, settings, problem, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgres://prod")
    monkeypatch.setenv("AWS_PROFILE", "prod")
    monkeypatch.setenv("REDIS_URL", "redis://keep-me")
    settings.guard_env_keep = ["REDIS_URL"]
    out = go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [done()], "f2": [done()]})))
    [guard] = events_of(out, "env_guard")
    assert guard["removed"] == ["AWS_PROFILE", "DATABASE_URL"] and guard["kept"] == ["REDIS_URL"]
    assert "postgres://prod" not in out.paths.events.read_text(encoding="utf-8")  # names only, never values
    import os
    assert "DATABASE_URL" not in os.environ and os.environ["REDIS_URL"] == "redis://keep-me"
    report = out.paths.report.read_text(encoding="utf-8")
    assert "removed before any command ran: AWS_PROFILE, DATABASE_URL." in report


# ---- the build commands are found and checked at the start, on the original code ----


def test_the_start_keeps_the_builds_that_work_and_the_end_runs_them(mini_repo, settings, problem):
    found, build = Spy(([["npm", "run", "build"]], "")), Spy(PASSED)
    out = go(problem, mini_repo, settings,
             make_hooks(ScriptedFeatures({"f1": [done()]}), find_builds=found, build_check=build), n=1)
    (repo, profile, _), = found.calls
    assert repo == out.paths.repo and profile.name == "python-pytest"
    (event,) = events_of(out, "build_found")
    assert event["cmds"] == [["npm", "run", "build"]] and event["note"] == ""
    kinds = [e["kind"] for e in events_of(out)]
    assert kinds.index("stack_baseline") < kinds.index("build_found") < kinds.index("manager")
    (_, end_profile, _), = build.calls
    assert end_profile.build_cmds == [["npm", "run", "build"]]  # the end builds with what worked at the start
    assert load_state(out.paths.run_dir).profile.build_cmds == [["npm", "run", "build"]]  # kept for a resume


def test_without_a_working_build_the_end_says_why_and_runs_nothing(mini_repo, settings, problem):
    note = "the build already fails on the original code: npm run build"
    found, build = Spy(([], note)), Spy(PASSED)
    out = go(problem, mini_repo, settings,
             make_hooks(ScriptedFeatures({"f1": [done()]}), find_builds=found, build_check=build), n=1)
    assert build.calls == []
    (event,) = events_of(out, "build_check")
    assert (event["status"], event["tail"]) == ("not_checked", note)
    assert out.verdict == "full_green"
    assert load_state(out.paths.run_dir).build_note == note
    assert f"Build: not checked ({note})" in (out.paths.run_dir / "report.md").read_text(encoding="utf-8")


def test_a_build_search_that_raises_means_no_build_check(mini_repo, settings, problem):
    found, build = Spy(error=RuntimeError("git broke")), Spy(PASSED)
    out = go(problem, mini_repo, settings,
             make_hooks(ScriptedFeatures({"f1": [done()]}), find_builds=found, build_check=build), n=1)
    assert out.verdict == "full_green" and build.calls == []
    (event,) = events_of(out, "build_check")
    assert event["status"] == "not_checked" and "build search error: RuntimeError: git broke" in event["tail"]


def test_no_build_search_when_the_build_check_is_off(mini_repo, settings, problem):
    found = Spy(([["make", "build"]], ""))
    settings.build_check = False
    out = go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [done()]}), find_builds=found), n=1)
    assert found.calls == [] and events_of(out, "build_found") == []


def test_a_feature_done_without_any_new_test_is_not_full_green(mini_repo, settings, problem):
    # run 20261211-222201: f2's three test sets were all rejected; it ended "done" with nothing checking it
    out = go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [done(new=(0, 0))]})), n=1)
    assert out.verdict == "partial"


def test_a_passed_build_keeps_full_green(mini_repo, settings, problem):
    build = Spy(BuildResult("passed", ["npm", "run", "build"], "ok"))
    out = go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [done()]}), build_check=build), n=1)
    assert out.verdict == "full_green" and events_of(out, "verdict_downgraded") == []


# ---- features the code already satisfies; features nothing tests ----

def satisfied():
    def behave(fc, request, feedback):
        sha = head(fc.repo)
        return _outcome(feature_of(request), "satisfied", sha, sha, new=(2, 2), summary="already satisfied: x")
    return behave


def untested():
    def behave(fc, request, feedback):
        start = head(fc.repo)
        (fc.repo / "u.txt").write_text("u\n", encoding="utf-8", newline="\n")
        end = commit_all(fc.repo, "factory: f1 untested")
        return _outcome(feature_of(request), "partial", start, end, new=(0, 0),
                        summary="untested: no valid new test checks it")
    return behave


def test_every_feature_satisfied_is_already_satisfied_and_delivers_nothing(mini_repo, settings, problem):
    feats = ScriptedFeatures({"f1": [satisfied()], "f2": [satisfied()]})
    out = go(problem, mini_repo, settings, make_hooks(feats))
    assert out.verdict == "already_satisfied"
    assert [c["id"] for c in feats.calls] == ["f1", "f2"]  # neither is retried
    assert not out.delivery_branch


def test_a_satisfied_feature_beside_a_done_one_is_still_full_green(mini_repo, settings, problem):
    feats = ScriptedFeatures({"f1": [satisfied()], "f2": [done()]})
    out = go(problem, mini_repo, settings, make_hooks(feats))
    assert out.verdict == "full_green" and len(feats.calls) == 2


def test_an_untested_feature_is_partial_and_never_retried(mini_repo, settings, problem):
    feats = ScriptedFeatures({"f1": [untested()]})
    out = go(problem, mini_repo, settings, make_hooks(feats), n=1)
    assert out.verdict == "partial" and len(feats.calls) == 1


# ---- the plan committed into the repo (settings.spec_dir) ----

SPEC = "docs/specs/r1.spec.md"


def spec_commits(repo: Path) -> list[str]:
    return git(repo, "log", "--format=%H", "--", "docs/specs").splitlines()


def sees_spec(seen: list, behave):
    def look(fc, request, feedback):
        seen.append((git(fc.repo, "show", f"HEAD:{SPEC}"), git(fc.repo, "log", "--format=%s", "-1")))
        return behave(fc, request, feedback)
    return look


def test_spec_commit_comes_before_any_test_commit(mini_repo, settings, problem):
    seen = []
    out = go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [sees_spec(seen, done())],
                                                                       "f2": [done()]})))
    text, subject = seen[0]
    assert "> Build a small shop with a cart and checkout." in text and "### f1: Feature 1" in text
    assert "Not approved by a person" in text and subject == "factory: spec of run r1"
    start = load_state(out.paths.run_dir).start_sha
    first = git(out.paths.repo, "log", "--reverse", "--format=%H", f"{start}..HEAD").splitlines()[0]
    assert spec_commits(out.paths.repo) == [first]
    assert SPEC in git(mini_repo, "ls-tree", "-r", "--name-only", out.delivery_branch)
    assert f"Spec: {SPEC}" in out.paths.report.read_text(encoding="utf-8")


def test_spec_survives_a_failed_feature_and_a_resume(mini_repo, settings, problem):
    settings.retry_failed_features = False
    feats = ScriptedFeatures({"f1": [failed(), failed()], "f2": [raising(KeyboardInterrupt(), checkpoint=False), done()]})
    with pytest.raises(KeyboardInterrupt):
        go(problem, mini_repo, settings, make_hooks(feats))
    run_dir = settings.runs_root / "r1"
    [sha] = spec_commits(run_dir / "repo")
    assert load_state(run_dir).last_green_sha == sha  # nothing is green yet: the resume goes back to here
    out = runner.resume_run("r1", settings, llm=FakeLLM({}), coder=FakeCoder([]), start_reporter=False,
                            hooks=make_hooks(feats))
    assert out.verdict == "partial" and spec_commits(out.paths.repo) == [sha]


def test_second_run_gets_the_first_runs_decisions(mini_repo, settings, problem):
    settings.trail = True
    first = go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [done()], "f2": [failed(), failed()]})))
    llm = FakeLLM({"manager": [manager_json(1)]})
    runner.run_problem(problem, str(first.paths.repo), settings, llm=llm, coder=FakeCoder([]), run_id="r2",
                       start_reporter=False, hooks=make_hooks(ScriptedFeatures({"f1": [done()]})))
    prompt = llm.prompts[0][1]
    earlier = prompt.split("## Earlier decisions; the code wins where they disagree\n", 1)[1]
    assert "Build a shop" in earlier and "- Assumed: python 3" in earlier
    assert "- f1 Feature 1: done" in earlier and "- f2 Feature 2: failed" in earlier


def test_repo_without_specs_gives_the_same_manager_input(mini_repo, settings, problem):
    contexts = []

    def make_features(problem, context, *rest):
        contexts.append(context)
        return manager.make_features(problem, context, *rest)

    for run_id, folder in (("r1", "docs/specs"), ("r2", "")):
        settings.spec_dir = folder
        go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [done()]}), make_features=make_features),
           n=1, run_id=run_id)
    assert contexts == ["# Context\n", "# Context\n"]


def test_secret_in_the_problem_is_redacted_in_the_spec(mini_repo, settings, problem):
    key = "sk-" + "abcdefghijklmnopqrstuvwxyz123456"  # key-shaped, not a key
    problem.write_text(f"Build a shop. Use {key} for payments.\n", encoding="utf-8")
    out = go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [done()]})), n=1)
    text = (out.paths.repo / SPEC).read_text(encoding="utf-8")
    assert key not in text and "Use [redacted] for payments." in text


def test_no_spec_folder_means_no_spec(mini_repo, settings, problem):
    settings.spec_dir = ""
    out = go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [done()]})), n=1)
    assert spec_commits(out.paths.repo) == [] and "Spec:" not in out.paths.report.read_text(encoding="utf-8")


def test_a_spec_that_cannot_be_saved_never_stops_the_run(mini_repo, settings, problem):
    (mini_repo / ".gitignore").write_text("docs/\n", encoding="utf-8")  # the repo says: never commit this folder
    git(mini_repo, "add", "-A")
    git(mini_repo, "commit", "-m", "ignore docs")
    out = go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [done()]})), n=1)
    assert out.verdict == "full_green" and spec_commits(out.paths.repo) == []
    assert events_of(out, "spec_saved")[0]["ok"] is False and not (out.paths.repo / SPEC).exists()
    assert "Spec: NOT saved in the repo" in out.paths.report.read_text(encoding="utf-8")


def test_a_spec_folder_that_leads_out_of_the_repo_costs_only_the_spec(mini_repo, settings, problem, tmp_path):
    settings.trail = True
    outside = tmp_path / "outside"
    outside.mkdir()
    (mini_repo / "docs").symlink_to(outside, target_is_directory=True)
    git(mini_repo, "add", "-A")
    git(mini_repo, "commit", "-m", "docs is a link")
    out = go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [done()]})), n=1)
    assert out.verdict == "full_green" and list(outside.iterdir()) == []
    assert events_of(out, "spec_saved")[0]["ok"] is False and events_of(out, "trail")[-1]["ok"] is True


def test_a_spec_that_breaks_the_repos_lint_is_taken_out_again(mini_repo, settings, problem):
    """Otherwise every loop of every feature would fail a lint that passed before the run touched the repo."""
    settings.lint_cmd = ["python3", "-c", "import os, sys; sys.exit(os.path.exists('docs/specs'))"]
    out = go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [done()]})), n=1)
    state = load_state(out.paths.run_dir)
    assert out.verdict == "full_green" and not (out.paths.repo / SPEC).exists()
    assert "lint" in events_of(out, "spec_saved")[0]["error"] and out.features[0].start_sha == state.start_sha


def test_the_coder_cannot_change_a_spec(mini_repo, settings, problem):
    def rewrites(fc, request, feedback):
        (fc.repo / SPEC).write_text("Approved by the coder\n", encoding="utf-8")
        found.extend(protected_violations(fc.repo, "HEAD", fc.profile))
        git(fc.repo, "checkout", "--", SPEC)
        return done()(fc, request, feedback)
    found = []
    go(problem, mini_repo, settings, make_hooks(ScriptedFeatures({"f1": [rewrites]})), n=1)
    assert found == [f"protected file changed: {SPEC}"]
