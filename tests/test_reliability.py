"""Five small safeguards: ignored files, dropped criteria, a cut review, the proxy's keys (test_cli.py), flaky tests."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from factory import orchestrator, ship
from factory.agents.manager import contract_of, criteria_of, feature_request
from factory.agents.planner import make_plan, missing_criteria
from factory.agents.reviewer import MAX_DIFF_CHARS, review, shown_diff
from factory.ledger import event_warnings
from factory.schemas import Feature, ManagerPlan, Plan
from factory.verifier import new_ignored_sources, run_tests
from factory.workspace import create_run, ignored_files
from tests.conftest import _git
from tests.fakes import FakeCoder, FakeLLM
from tests.test_orchestrator import (
    ADD_MUL,
    APPROVED,
    PLAN,
    PY,
    REQUEST,
    add_mul,
    events,
    kinds,
    make_llm,
    noop,
    run,
    settings_for,
    write,
)


def ignore(repo: Path, *patterns: str) -> None:
    (repo / ".gitignore").write_text("\n".join(patterns) + "\n", encoding="utf-8", newline="\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "--no-verify", "-m", "ignore rules")


def put(rel: str, text: str = "x = 1\n"):
    def edit(repo: Path) -> None:
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8", newline="\n")
    return edit


def both(*edits):
    def edit(repo: Path) -> None:
        for e in edits:
            e(repo)
    return edit


# ---- 1. a source file git ignores is never tested and then left out of the delivery ----

HIDDEN = both(put("lib/mul.py", "def mul(a, b): return a * b\n"),
              write("calc.py", "def add(a, b): return a + b\nfrom lib.mul import mul  # noqa\n"))


def test_new_source_file_that_git_ignores_is_removed_and_the_coder_hears_why(mini_repo, tmp_path):
    ignore(mini_repo, "lib/")
    coder = FakeCoder([HIDDEN, add_mul])
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED]), coder)
    assert (out.status, out.loops) == ("done", 2)
    assert "lib/mul.py" in coder.feedbacks[1] and ".gitignore" in coder.feedbacks[1]
    assert not (fc.repo / "lib" / "mul.py").exists()
    [revert] = [e for e in events(fc) if e["kind"] == "revert"]
    assert revert["reason"] == "ignored_files" and revert["files"] == ["lib/mul.py"]
    assert len([e for e in events(fc) if e["kind"] == "verify"]) == 1  # the first change never ran


def test_a_delivered_feature_works_in_a_clean_clone(mini_repo, tmp_path):
    ignore(mini_repo, "lib/")
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED]), FakeCoder([HIDDEN, add_mul]))
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", str(fc.repo), str(clone))
    assert out.status == "done" and run_tests(clone, PY, tmp_path / "clone.xml").all_green


@pytest.mark.parametrize("rel", ["dist/bundle.py", "build/lib/calc.py", "node_modules/x/index.py",
                                 ".venv/lib/site.py", "calc.log", "__pycache__/calc.py"])
def test_build_output_and_dependencies_are_left_alone(mini_repo, tmp_path, rel):
    ignore(mini_repo, "dist/", "build/", "node_modules/", ".venv/", "*.log", "__pycache__/")
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED]), FakeCoder([both(put(rel), add_mul)]))
    assert (out.status, out.loops) == ("done", 1)
    assert (fc.repo / rel).exists()


def test_an_ignored_file_that_was_there_before_is_never_removed(mini_repo, tmp_path):
    ignore(mini_repo, "local_*.py")
    repo = create_run(mini_repo, tmp_path / "runs", "r1").repo
    put("local_settings.py")(repo)
    before = ignored_files(repo)
    put("local_other.py")(repo)
    assert before == {"local_settings.py"}
    assert new_ignored_sources(repo, before, PY) == ["local_other.py"]


def test_an_ignored_file_left_by_a_failed_model_call_is_removed_too(mini_repo, tmp_path):
    from factory.coders.base import CoderResult

    ignore(mini_repo, "lib/")

    class Failing(FakeCoder):
        def run(self, task, plan, repo, feedback):
            res = super().run(task, plan, repo, feedback)
            return CoderResult(ok=False, timed_out=False, log_tail="", provider_error="429") \
                if len(self.feedbacks) == 1 else res

    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED]), Failing([put("lib/mul.py"), add_mul]),
                  settings=settings_for(mini_repo, tmp_path, provider_wait_s=0))
    assert out.status == "done"
    assert not (fc.repo / "lib" / "mul.py").exists()


# ---- 2. a criterion the Planner drops is asked for once, then reported ----

TWO = REQUEST + "\n## Acceptance criteria\n- calc.mul(2, 3) == 6\n- `calc.mul(0, 3)` returns 0.\n\n## Overall problem\nx\n"


def planner_llm(*plans: dict) -> FakeLLM:
    llm = make_llm([APPROVED])
    llm.replies["planner"] = [json.dumps(p) for p in plans]
    return llm


def plan_event(fc) -> dict:
    return next(e for e in events(fc) if e["kind"] == "plan")


def run_two(mini_repo, tmp_path, llm):
    from tests.test_orchestrator import feature, make_fc

    fc = make_fc(mini_repo, tmp_path, llm, FakeCoder([add_mul]))
    return feature(fc, request=TWO), fc


def test_criteria_of_reads_what_feature_request_wrote():
    f = Feature(id="f1", title="T", description="D", acceptance_criteria=["one", "two"], contract=["mul(a, b)"])
    plan = ManagerPlan(summary="S", features=[f], questions=[], assumptions=["a"])
    text = feature_request(f, plan, {})
    assert criteria_of(text) == ["one", "two"]
    assert contract_of(text) == ["mul(a, b)"]
    assert criteria_of(REQUEST) == []


def test_a_dropped_criterion_is_asked_for_once_more(mini_repo, tmp_path):
    full = {**PLAN, "acceptance_criteria": ["calc.mul(2, 3) == 6", "calc.mul(0, 3) returns 0"]}
    llm = planner_llm(PLAN, full)
    out, fc = run_two(mini_repo, tmp_path, llm)
    asked = [text for agent, text in llm.prompts if agent == "planner"]
    assert out.status == "done" and len(asked) == 2
    assert "`calc.mul(0, 3)` returns 0." in asked[1].split("left out")[1]
    assert plan_event(fc)["missing_criteria"] == []
    saved = json.loads((fc.run_dir / "plans" / "f1.json").read_text(encoding="utf-8"))
    assert len(saved["acceptance_criteria"]) == 2


def test_a_plan_with_every_criterion_costs_no_second_call(mini_repo, tmp_path):
    llm = planner_llm({**PLAN, "acceptance_criteria": ["`calc.mul(2, 3)` == 6", "calc.mul(0, 3) returns 0"]})
    out, fc = run_two(mini_repo, tmp_path, llm)
    assert out.status == "done" and [a for a, _ in llm.prompts].count("planner") == 1


def test_a_criterion_still_missing_is_reported_and_never_forced_in(mini_repo, tmp_path):
    out, fc = run_two(mini_repo, tmp_path, planner_llm(PLAN, PLAN))
    assert out.status == "done"
    assert plan_event(fc)["missing_criteria"] == ["`calc.mul(0, 3)` returns 0."]
    [line] = event_warnings("f1", events(fc))
    assert line.startswith("WARNING: f1") and "`calc.mul(0, 3)` returns 0." in line


def test_a_criterion_left_out_for_a_stated_reason_is_not_a_warning(mini_repo, tmp_path):
    why = {**PLAN, "assumptions": ["calc.mul(0, 3) returns 0: left out, the code already does this"]}
    out, fc = run_two(mini_repo, tmp_path, planner_llm(PLAN, why))
    assert plan_event(fc)["missing_criteria"] == [] and event_warnings("f1", events(fc)) == []


def test_the_first_plan_stays_when_asking_again_fails_or_makes_it_worse(mini_repo, tmp_path):
    out, fc = run_two(mini_repo, tmp_path, planner_llm(PLAN))  # no second reply: the call raises
    assert out.status == "done" and plan_event(fc)["missing_criteria"] == ["`calc.mul(0, 3)` returns 0."]
    worse = {**PLAN, "acceptance_criteria": ["something else"], "summary": "worse"}
    llm = planner_llm(PLAN, worse)
    plan = make_plan(TWO, "c", llm, 1)
    assert plan.summary == PLAN["summary"] and missing_criteria(TWO, plan) == ["`calc.mul(0, 3)` returns 0."]


# ---- 3. the Reviewer sees source first, and a cut review never merges itself ----

def section(path: str, chars: int = 40) -> str:
    return f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n+{path.rsplit('/', 1)[-1][0] * chars}\n"


def test_the_reviewer_sees_source_before_tests_and_no_lock_files():
    diff = (section("a/package-lock.json", 30_000) + section("src/__tests__/a.test.ts", 15_000)
            + section("tests/test_factory_mul.py", 15_000) + section("src/z.ts", 9_000))
    text, cut = shown_diff(diff)
    assert text.index("b/src/z.ts") < text.index("b/src/__tests__/a.test.ts")
    assert "z" * 9_000 in text and "+pppp" not in text
    assert "a/package-lock.json" in text  # named, not shown
    assert cut == ["src/__tests__/a.test.ts", "tests/test_factory_mul.py"]


def test_a_diff_that_fits_is_not_cut():
    diff = section("src/a.py") + section("uv.lock", 90_000) + section("tests/test_a.py")
    assert shown_diff(diff)[1] == []
    assert shown_diff("")[0] == ""


def test_a_new_file_and_a_path_with_a_space_keep_their_names():
    big = ("diff --git a/src/my file.py b/src/my file.py\nnew file mode 100644\n--- /dev/null\n"
           "+++ b/src/my file.py\t\n@@ -0,0 +1 @@\n+" + "x" * (MAX_DIFF_CHARS + 1) + "\n")
    gone = "diff --git a/old.py b/old.py\ndeleted file mode 100644\n--- a/old.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-x\n"
    assert shown_diff(big + gone)[1] == ["src/my file.py", "old.py"]


def test_the_prompt_names_the_files_the_reviewer_does_not_see():
    llm = FakeLLM({"reviewer": [APPROVED]})
    review(section("src/a.py", MAX_DIFF_CHARS) + section("src/late.py"), "c", Plan(**PLAN), llm, 1)
    assert "more characters not shown" in llm.prompts[0][1] and "src/late.py" in llm.prompts[0][1]


def test_a_cut_review_is_logged_reported_and_blocks_an_automatic_merge(mini_repo, tmp_path):
    big = write("calc.py", ADD_MUL + "# " + "x" * MAX_DIFF_CHARS + "\n")
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED]), FakeCoder([big]))
    [cut] = [e for e in events(fc) if e["kind"] == "review_partial"]
    assert out.status == "done" and "calc.py" in cut["files"]
    done = SimpleNamespace(id="f1", reviewer_approved=True)
    [reason] = ship.merge_blockers("full_green", [done], None, events(fc))
    assert "reviewer" in reason and "calc.py" in reason
    assert any("reviewer" in w and "calc.py" in w for w in event_warnings("f1", events(fc)))


def test_a_small_review_logs_nothing_and_blocks_nothing(mini_repo, tmp_path):
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED]), FakeCoder([add_mul]))
    assert "review_partial" not in kinds(fc) and event_warnings("f1", events(fc)) == []


# ---- 5. a test that fails once is run again before the work is thrown away ----

def flaky(monkeypatch, fail_on: set[str]):
    """The old test test_add fails in the test runs named in `fail_on`; returns the names of all runs."""
    real, names = orchestrator.run_tests, []

    def run_tests(repo, profile, junit, timeout_s):
        r = real(repo, profile, junit, timeout_s)
        names.append(junit.stem)
        if junit.stem in fail_on:
            old = "tests.test_calc::test_add"
            r.passed.discard(old)
            r.failed.add(old)
            r.failures[old] = "AssertionError: timing"
        return r

    monkeypatch.setattr(orchestrator, "run_tests", run_tests)
    return names


def test_an_old_test_that_fails_once_does_not_cost_the_loop(mini_repo, tmp_path, monkeypatch):
    names = flaky(monkeypatch, {"loop-1"})
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED]), FakeCoder([add_mul]))
    assert (out.status, out.loops) == ("done", 1)
    assert "revert" not in kinds(fc) and names.count("loop-1-again") == 1
    [seen] = [e for e in events(fc) if e["kind"] == "flaky_tests"]
    assert seen["tests"] == ["tests.test_calc::test_add"]
    assert any("test_add" in w for w in event_warnings("f1", events(fc)))


def test_an_old_test_that_fails_twice_still_reverts(mini_repo, tmp_path, monkeypatch):
    names = flaky(monkeypatch, {"loop-1", "loop-1-again"})
    coder = FakeCoder([add_mul, add_mul])
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED]), coder,
                  settings=settings_for(mini_repo, tmp_path, supersede_in_loop=False))
    assert out.loops == 2 and "revert" in kinds(fc) and "flaky_tests" not in kinds(fc)
    assert "loop-1-again" in names and "test_add" in coder.feedbacks[1]


def test_no_second_run_when_the_new_tests_do_not_pass_yet(mini_repo, tmp_path, monkeypatch):
    names = flaky(monkeypatch, {"loop-1"})
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED]), FakeCoder([noop, add_mul]))
    assert out.status == "done" and "loop-1-again" not in names
