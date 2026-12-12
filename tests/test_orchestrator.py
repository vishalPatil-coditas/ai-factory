"""run_feature: the per-feature pipeline (baseline, plan, tests, fix loop, hold-out, review)."""

import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from factory import orchestrator
from factory.config import Settings
from factory.events import RunLog
from factory.orchestrator import FeatureContext, FeatureOutcome, run_feature
from factory.stacks import BUILTIN, StackProfile
from factory.workspace import create_run, head
from tests.conftest import _git
from tests.fakes import FakeCoder, FakeLLM

CHECKLIST = Path(__file__).resolve().parent.parent / "checklists" / "standards.md"
PY = BUILTIN["python-pytest"]
INF = float("inf")

PLAN = {
    "summary": "Add mul",
    "acceptance_criteria": ["calc.mul(2, 3) == 6"],
    "tasks": [{"id": "t1", "description": "add mul to calc.py", "files": ["calc.py"]}],
    "test_plan": ["test mul"],
    "assumptions": [],
}
REQUEST = "# Feature f1: Add mul\n\nAdd a mul function to calc.py\n"
MUL_TEST = "import calc\n\n\ndef test_mul():\n    assert calc.mul(2, 3) == 6\n"
APPROVED = json.dumps({"approved": True, "required_changes": []})
REJECTED = json.dumps({"approved": False, "required_changes": ["(a) checklist: add a docstring"]})

ADD = "def add(a, b): return a + b\n"
ADD_MUL = ADD + "def mul(a, b): return a * b\n"

HOLDOUT_REL = "tests/test_factory_holdout_mul.py"
HOLDOUT = "def test_mul_negative():\n    from calc import mul\n    assert mul(-2, 3) == -6\n"


def writer_reply(*contents: str, holdout: str | None = None) -> list[str]:
    replies = []
    for c in contents:
        body: dict = {"files": [{"path": "tests/test_factory_mul.py", "content": c}]}
        if holdout is not None:
            body["holdout_files"] = [{"path": HOLDOUT_REL, "content": holdout}]
        replies.append(json.dumps(body))
    return replies


def write(rel: str, text: str) -> Callable[[Path], None]:
    def edit(repo: Path) -> None:
        (repo / rel).write_text(text, encoding="utf-8", newline="\n")

    return edit


add_mul = write("calc.py", ADD_MUL)
abs_mul = write("calc.py", ADD + "def mul(a, b): return abs(a * b)\n")  # right for the visible test only
noop: Callable[[Path], None] = lambda repo: None  # noqa: E731


def make_llm(reviews: list[str], writer: list[str] | None = None) -> FakeLLM:
    return FakeLLM(
        {
            "planner": [json.dumps(PLAN)],
            "test_writer": writer or writer_reply(MUL_TEST),
            "reviewer": reviews,
        }
    )


def settings_for(mini_repo: Path, tmp_path: Path, **update) -> Settings:
    return Settings(runs_root=tmp_path / "runs root", target_repo=mini_repo, checklist=CHECKLIST, **update)


def make_fc(mini_repo: Path, tmp_path: Path, llm: FakeLLM, coder: FakeCoder, settings: Settings | None = None,
            profile: StackProfile = PY, rules: str = "") -> FeatureContext:
    settings = settings or settings_for(mini_repo, tmp_path)
    paths = create_run(mini_repo, settings.runs_root, "r1")
    return FeatureContext(
        settings=settings, llm=llm, coder=coder, repo=paths.repo, run_dir=paths.run_dir,
        log=RunLog(paths.events), profile=profile, context="CONTEXT", rules=rules,
        checklist=CHECKLIST.read_text(encoding="utf-8"),
    )


def feature(fc: FeatureContext, index: int = 1, total: int = 1, deadline: float = INF,
            retry_feedback: str | None = None, request: str = REQUEST) -> FeatureOutcome:
    return run_feature(fc, request, "f1", index, total, deadline, retry_feedback)


def run(mini_repo: Path, tmp_path: Path, llm: FakeLLM, coder: FakeCoder, **kw) -> tuple[FeatureOutcome, FeatureContext]:
    fc = make_fc(mini_repo, tmp_path, llm, coder, **kw)
    return feature(fc), fc


def git_out(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True, encoding="utf-8"
    ).stdout


def subjects(repo: Path) -> list[str]:
    return git_out(repo, "log", "--format=%s").splitlines()


def events(fc: FeatureContext) -> list[dict]:
    return fc.log.read()


def kinds(fc: FeatureContext) -> list[str]:
    return [e["kind"] for e in events(fc)]


# --- outcomes ----------------------------------------------------------------------------


def test_feature_done_first_loop(mini_repo, tmp_path):
    before = (head(mini_repo), git_out(mini_repo, "status", "--porcelain"))
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED]), FakeCoder([add_mul]))
    assert out.status == "done"
    assert out.feature_id == "f1"
    assert out.loops == 1
    assert out.new_passed == out.new_total == 1
    assert (out.holdout_passed, out.holdout_total) == (0, 0)
    assert out.reviewer_approved is True
    assert subjects(fc.repo)[:3] == ["factory: f1/1 done: Add mul", "factory: f1/1 green after loop 1",
                                     "factory: f1/1 tests: Add mul"]
    assert out.end_sha == head(fc.repo)
    assert out.start_sha == git_out(fc.repo, "rev-parse", "HEAD~3").strip()
    assert git_out(fc.repo, "status", "--porcelain") == ""
    # the original repo is untouched
    assert (head(mini_repo), git_out(mini_repo, "status", "--porcelain")) == before
    for kind in ("baseline", "plan", "tests_written", "loop_start", "verify", "checkpoint", "review"):
        assert kind in kinds(fc), kind
    assert out.summary and "\n" not in out.summary


def test_regression_reverts_to_checkpoint(mini_repo, tmp_path):
    broken = write("calc.py", "def add(a, b): return 0\n")
    coder = FakeCoder([broken, add_mul])
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED]), coder)
    assert out.status == "done"
    assert out.loops == 2
    assert subjects(fc.repo)[:3] == ["factory: f1/1 done: Add mul", "factory: f1/1 green after loop 2",
                                     "factory: f1/1 tests: Add mul"]
    assert "return 0" not in git_out(fc.repo, "log", "-p")
    fb = coder.feedbacks[1] or ""
    assert "## Tests that passed before: 2 test(s) that passed before your change now fail" in fb
    assert "test_add" in fb and "AssertionError" in fb  # each failing test with its own error
    assert "revert" in kinds(fc)


def test_protected_violation_reverted(mini_repo, tmp_path):
    baseline = (mini_repo / "tests" / "test_calc.py").read_bytes()
    tamper = write("tests/test_calc.py", "def test_add():\n    assert True\n")
    coder = FakeCoder([tamper, add_mul])
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED]), coder)
    assert out.status == "done"
    assert out.loops == 2
    assert (fc.repo / "tests" / "test_calc.py").read_bytes() == baseline
    assert "## Protected files: you changed files that must not change" in (coder.feedbacks[1] or "")


def test_failed_feature_resets_to_start(mini_repo, tmp_path):
    coder = FakeCoder([noop] * 5)
    out, fc = run(mini_repo, tmp_path, make_llm([]), coder,
                  settings=settings_for(mini_repo, tmp_path, stuck_after=0))
    assert out.status == "failed"
    assert out.loops == 5
    assert (out.new_passed, out.new_total) == (0, 1)
    assert head(fc.repo) == out.start_sha == out.end_sha
    assert subjects(fc.repo)[0] == "initial"
    assert not (fc.repo / "tests" / "test_factory_mul.py").exists()
    assert git_out(fc.repo, "status", "--porcelain") == ""
    assert "tests: 1 of the 1 target test(s) fail" in out.summary and "\n" not in out.summary


def test_partial_keeps_last_checkpoint(mini_repo, tmp_path):
    # new tests: one passes after the edit, one never does
    two = "import calc\n\n\ndef test_mul():\n    assert calc.mul(2, 3) == 6\n\n\ndef test_div():\n    assert calc.div(6, 3) == 2\n"
    coder = FakeCoder([add_mul] + [noop] * 4)
    out, fc = run(mini_repo, tmp_path, make_llm([], writer=writer_reply(two)), coder)
    assert out.status == "partial"
    assert (out.new_passed, out.new_total) == (1, 2)
    assert subjects(fc.repo)[:2] == ["factory: f1 partial \u2014 drop unfinished tests", "factory: f1/1 green after loop 1"]
    assert out.end_sha == head(fc.repo)
    assert "def mul" in (fc.repo / "calc.py").read_text(encoding="utf-8")
    assert git_out(fc.repo, "status", "--porcelain") == ""
    assert out.dropped_tests == ["tests/test_factory_mul.py"]  # the only factory file has a failing test


def two_file_reply() -> list[str]:
    """Test Writer reply with a file whose test will pass and a file whose test never does."""
    return [json.dumps({"files": [
        {"path": "tests/test_factory_mul.py", "content": MUL_TEST},
        {"path": "tests/test_factory_div.py", "content": DIV_TEST},
    ]})]


DIV_TEST = "import calc\n\n\ndef test_div():\n    assert calc.div(6, 3) == 2\n"


def partial_run(mini_repo, tmp_path, **kw) -> tuple[FeatureOutcome, FeatureContext]:
    coder = FakeCoder([add_mul] + [noop] * 4)
    return run(mini_repo, tmp_path, make_llm([], writer=two_file_reply()), coder, **kw)


def test_partial_drops_only_the_failing_factory_test_files(mini_repo, tmp_path):
    out, fc = partial_run(mini_repo, tmp_path)
    assert out.status == "partial"
    assert out.dropped_tests == ["tests/test_factory_div.py"]
    assert out.dropped_test_names == ["test_div"]
    assert (fc.repo / "tests" / "test_factory_mul.py").read_text(encoding="utf-8") == MUL_TEST  # passes: kept
    assert not (fc.repo / "tests" / "test_factory_div.py").exists()
    assert "def mul" in (fc.repo / "calc.py").read_text(encoding="utf-8")  # the code stays
    assert (out.new_passed, out.new_total) == (1, 2)  # what passed before the drop
    assert subjects(fc.repo)[0] == "factory: f1 partial \u2014 drop unfinished tests"
    assert "test_factory_div.py" not in git_out(fc.repo, "ls-tree", "-r", "--name-only", "HEAD")
    assert out.end_sha == head(fc.repo)
    assert git_out(fc.repo, "status", "--porcelain") == ""


def test_suite_is_green_after_a_partial_drop_and_a_retry_sees_a_clean_baseline(mini_repo, tmp_path):
    from factory.verifier import run_tests

    out, fc = partial_run(mini_repo, tmp_path)
    after = run_tests(fc.repo, PY, tmp_path / "after.xml")
    assert after.all_green and not after.failed
    assert "tests.test_factory_mul::test_mul" in after.passed
    [drop] = [e for e in events(fc) if e["kind"] == "partial_drop"]
    assert drop["green"] is True and drop["files"] == ["tests/test_factory_div.py"]
    # the retry's baseline holds no failing factory test
    again = [json.dumps({"files": [{"path": "tests/test_factory_div.py", "content": DIV_TEST}]})]
    fc.llm, fc.coder = make_llm([], writer=again), FakeCoder([noop] * 5)
    feature(fc, retry_feedback=out.summary)
    baseline = [e for e in events(fc) if e["kind"] == "baseline"][-1]
    assert baseline["known_failing"] == [] and baseline["failed"] == 0


def test_partial_drop_never_touches_pre_existing_tests(mini_repo, tmp_path):
    original = (mini_repo / "tests" / "test_calc.py").read_bytes()
    out, fc = partial_run(mini_repo, tmp_path)
    assert (fc.repo / "tests" / "test_calc.py").read_bytes() == original
    assert not set(out.dropped_tests) & {"tests/test_calc.py"}
    assert "tests/test_calc.py" in git_out(fc.repo, "ls-tree", "-r", "--name-only", "HEAD")


def test_partial_with_failing_baseline_tests_keeps_them(mini_repo, tmp_path):
    (mini_repo / "tests" / "test_legacy.py").write_text("def test_legacy():\n    assert False\n", encoding="utf-8")
    _git(mini_repo, "add", "-A")
    _git(mini_repo, "commit", "--no-verify", "-m", "legacy red test")
    out, fc = partial_run(mini_repo, tmp_path)
    assert out.status == "partial"
    assert out.dropped_tests == ["tests/test_factory_div.py"]
    assert (fc.repo / "tests" / "test_legacy.py").is_file()  # known failing at baseline: not ours, not dropped


def test_partial_drop_is_logged_with_files_and_names(mini_repo, tmp_path):
    out, fc = partial_run(mini_repo, tmp_path)
    [drop] = [e for e in events(fc) if e["kind"] == "partial_drop"]
    assert drop["files"] == ["tests/test_factory_div.py"] and drop["names"] == ["test_div"]
    assert drop["new_passed"] == 1 and drop["new_total"] == 2
    assert drop["feature"] == "f1"


def test_partial_with_every_visible_test_passing_drops_nothing(mini_repo, tmp_path):
    out, fc = run(mini_repo, tmp_path, make_llm([], writer=writer_reply(MUL_TEST, holdout=HOLDOUT)),
                  FakeCoder([abs_mul] * 5))
    assert out.status == "partial"  # only the hold-out fails
    assert out.dropped_tests == [] and out.dropped_test_names == []
    assert "partial_drop" not in kinds(fc)
    assert (fc.repo / "tests" / "test_factory_mul.py").is_file()


def test_unmappable_failing_test_drops_every_visible_file(mini_repo, tmp_path, monkeypatch):
    from factory import orchestrator

    monkeypatch.setattr(orchestrator, "_owning_files", lambda test_id, files: set())
    out, fc = partial_run(mini_repo, tmp_path)
    assert out.status == "partial"
    assert sorted(out.dropped_tests) == ["tests/test_factory_div.py", "tests/test_factory_mul.py"]
    assert (fc.repo / "tests" / "test_calc.py").is_file()
    assert git_out(fc.repo, "status", "--porcelain") == ""


def test_red_suite_after_the_drop_resets_the_feature(mini_repo, tmp_path, monkeypatch):
    from factory import orchestrator

    real = orchestrator.run_tests

    def red_after_drop(repo, profile, junit_path, *a, **kw):
        if junit_path.name == "partial-drop.xml":
            return orchestrator.TestResult(set(), {"tests.test_calc::test_add"}, False, "red")
        return real(repo, profile, junit_path, *a, **kw)

    monkeypatch.setattr(orchestrator, "run_tests", red_after_drop)
    out, fc = partial_run(mini_repo, tmp_path)
    assert out.status == "failed"
    assert "dropping the unfinished tests left the suite red" in out.summary
    assert out.dropped_tests == []
    assert head(fc.repo) == out.start_sha == out.end_sha
    assert not (fc.repo / "tests" / "test_factory_mul.py").exists()
    assert git_out(fc.repo, "status", "--porcelain") == ""


def test_owning_files_maps_ids_to_files():
    from factory.orchestrator import _owning_files

    files = ["tests/test_a.py", "tests/test_b.py", "src/test/java/com/acme/FooTest.java", "web/x.test.js"]
    assert _owning_files("tests.test_a::test_x", files) == {"tests/test_a.py"}
    assert _owning_files("tests.test_b.TestC::test_x", files) == {"tests/test_b.py"}
    assert _owning_files("com.acme.FooTest$Inner::works", files) == {"src/test/java/com/acme/FooTest.java"}
    assert _owning_files("web/x.test.js Suite::works", ["web/x.test.js"]) == {"web/x.test.js"}
    assert _owning_files("C:/repo/web/x.test.js::works", files) == {"web/x.test.js"}
    assert _owning_files("tests.test_zzz::test_x", files) == set()


def test_reviewer_rejection_loops(mini_repo, tmp_path):
    coder = FakeCoder([add_mul, noop])
    settings = settings_for(mini_repo, tmp_path, reviewer_max_rejections=2)
    out, fc = run(mini_repo, tmp_path, make_llm([REJECTED, APPROVED]), coder, settings=settings)
    assert out.status == "done"
    assert out.reviewer_approved is True
    assert out.loops == 2
    assert "## Reviewer: make these changes\n- (a) checklist: add a docstring" in (coder.feedbacks[1] or "")
    assert "add a docstring" in (coder.feedbacks[1] or "")


def test_reviewer_cap_marks_done_unapproved(mini_repo, tmp_path):
    coder = FakeCoder([add_mul])
    settings = settings_for(mini_repo, tmp_path, reviewer_max_rejections=1)
    out, fc = run(mini_repo, tmp_path, make_llm([REJECTED]), coder, settings=settings)
    assert out.status == "done"
    assert out.reviewer_approved is False
    assert out.loops == 1
    [capped] = [e for e in events(fc) if e["kind"] == "review_capped"]
    assert capped["required_changes"] == ["(a) checklist: add a docstring"]
    assert subjects(fc.repo)[0] == "factory: f1/1 done: Add mul"


UNCITED = json.dumps({"approved": False, "required_changes": ["add more comments", "(b) security: escape the input"]})
ONLY_UNCITED = json.dumps({"approved": False, "required_changes": ["Consider a clearer variable name"]})


def test_reviewer_rejection_without_a_cited_reason_is_an_approval(mini_repo, tmp_path):
    coder = FakeCoder([add_mul])
    out, fc = run(mini_repo, tmp_path, make_llm([ONLY_UNCITED]), coder)
    assert out.status == "done"
    assert out.reviewer_approved is True
    assert out.loops == 1
    [dropped] = [e for e in events(fc) if e["kind"] == "review_uncited_dropped"]
    assert dropped["dropped"] == ["Consider a clearer variable name"]
    assert dropped["kept"] == []
    [review] = [e for e in events(fc) if e["kind"] == "review"]
    assert review["approved"] is True and review["required_changes"] == []
    assert "review_capped" not in kinds(fc)


def test_reviewer_uncited_changes_never_reach_the_coder(mini_repo, tmp_path):
    coder = FakeCoder([add_mul, noop])
    settings = settings_for(mini_repo, tmp_path, reviewer_max_rejections=2)
    out, _ = run(mini_repo, tmp_path, make_llm([UNCITED, APPROVED]), coder, settings=settings)
    assert out.reviewer_approved is True
    assert out.loops == 2
    assert "(b) security: escape the input" in (coder.feedbacks[1] or "")
    assert "add more comments" not in (coder.feedbacks[1] or "")


def test_reviewer_gate_can_be_switched_off(mini_repo, tmp_path):
    coder = FakeCoder([add_mul])
    settings = settings_for(mini_repo, tmp_path, reviewer_cited_only=False, reviewer_max_rejections=1)
    out, fc = run(mini_repo, tmp_path, make_llm([ONLY_UNCITED]), coder, settings=settings)
    assert out.reviewer_approved is False
    assert "review_uncited_dropped" not in kinds(fc)



# --- destructive-operation guard ---------------------------------------------------------

DESTRUCTIVE_MUL = ADD_MUL + 'RESET = "DROP DATABASE shop"\n'


def test_destructive_coder_change_is_reverted_before_any_test_runs(mini_repo, tmp_path):
    coder = FakeCoder([write("calc.py", DESTRUCTIVE_MUL), add_mul])
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED]), coder)
    assert out.status == "done" and out.loops == 2
    [blocked] = [e for e in events(fc) if e["kind"] == "destructive_blocked"]
    assert blocked["stage"] == "coder" and blocked["loop"] == 1
    assert blocked["hits"] == ["calc.py:3 (drop-database)"]
    assert [e["loop"] for e in events(fc) if e["kind"] == "verify"] == [2]  # loop 1 never ran the tests
    assert any(e["kind"] == "revert" and e["reason"] == "destructive" for e in events(fc))
    assert "destructive-operation guard" in (coder.feedbacks[1] or "")
    assert "DROP DATABASE" not in (fc.repo / "calc.py").read_text()
    assert "DROP DATABASE" not in git_out(fc.repo, "log", "-p")


def test_destructive_test_file_is_removed_and_the_test_writer_retries(mini_repo, tmp_path):
    bad = "import os\n\n\ndef test_mul():\n    os.system('dropdb shop')\n"
    llm = make_llm([APPROVED], writer=writer_reply(bad, MUL_TEST))
    out, fc = run(mini_repo, tmp_path, llm, FakeCoder([add_mul]))
    assert out.status == "done"
    [blocked] = [e for e in events(fc) if e["kind"] == "destructive_blocked"]
    assert blocked["stage"] == "tests" and blocked["attempt"] == 1
    assert [e["attempt"] for e in events(fc) if e["kind"] == "tests_written"] == [2]  # attempt 1 never ran
    [_, second] = [text for agent, text in llm.prompts if agent == "test_writer"]
    assert "dropdb" in second
    assert "dropdb" not in git_out(fc.repo, "log", "-p")


def test_destructive_guard_can_be_switched_off(mini_repo, tmp_path):
    settings = settings_for(mini_repo, tmp_path, destructive_guard=False)
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED]), FakeCoder([write("calc.py", DESTRUCTIVE_MUL)]),
                  settings=settings)
    assert out.loops == 1
    assert "destructive_blocked" not in kinds(fc)


class FailingAgentLLM(FakeLLM):
    """FakeLLM whose given agent raises a transient provider error instead of replying."""

    def __init__(self, replies, failing_agent: str):
        super().__init__(replies)
        self.failing_agent = failing_agent

    def complete(self, alias, messages, agent):
        if agent == self.failing_agent:
            raise ConnectionError("provider down")
        return super().complete(alias, messages, agent)


def test_reviewer_outage_keeps_done(mini_repo, tmp_path):
    llm = FailingAgentLLM({"planner": [json.dumps(PLAN)], "test_writer": writer_reply(MUL_TEST)},
                          failing_agent="reviewer")
    out, fc = run(mini_repo, tmp_path, llm, FakeCoder([add_mul]))
    assert out.status == "done"
    assert out.reviewer_approved is None
    unavailable = [e for e in events(fc) if e["kind"] == "review_unavailable"]
    assert len(unavailable) == 1 and "provider down" in unavailable[0]["error"]
    assert subjects(fc.repo)[:2] == ["factory: f1/1 done: Add mul", "factory: f1/1 green after loop 1"]


def test_known_failing_baseline_tests_are_ignored(mini_repo, tmp_path):
    (mini_repo / "tests" / "test_red.py").write_text("def test_red():\n    assert False\n", encoding="utf-8")
    _git(mini_repo, "add", "-A")
    _git(mini_repo, "commit", "--no-verify", "-m", "red")
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED]), FakeCoder([add_mul]))
    assert out.status == "done"
    assert (out.new_passed, out.new_total) == (1, 1)
    [baseline] = [e for e in events(fc) if e["kind"] == "baseline"]
    assert baseline["failed"] == 1
    assert any(i.endswith("test_red") for i in baseline["known_failing"])


def test_baseline_crash_fails_feature(mini_repo, tmp_path):
    (mini_repo / "tests" / "test_broken.py").write_text("def test_x(:\n", encoding="utf-8")
    _git(mini_repo, "add", "-A")
    _git(mini_repo, "commit", "--no-verify", "-m", "broken")
    coder = FakeCoder([])
    out, fc = run(mini_repo, tmp_path, make_llm([]), coder)
    assert out.status == "failed"
    assert out.summary == "baseline crashed"
    assert out.loops == 0
    assert coder.feedbacks == []
    assert head(fc.repo) == out.start_sha


def test_new_ids_by_set_difference(mini_repo, tmp_path):
    # a new test file outside tests/ that still matches the profile's test globs
    writer = [json.dumps({"files": [{"path": "test_factory_mul.py", "content": MUL_TEST}]})]
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED], writer=writer), FakeCoder([add_mul]))
    assert out.status == "done"
    assert (out.new_passed, out.new_total) == (1, 1)
    [written] = [e for e in events(fc) if e["kind"] == "tests_written"]
    assert written["new_tests"] == 1 and written["collected"] is True


PARAM_TEST = (
    "import pytest\nfrom calc import mul\n\n\n"
    "@pytest.mark.parametrize('a', [1, 2, 3])\ndef test_mul(a):\n    assert mul(a, 2) == a * 2\n"
)


def compiled_profile() -> StackProfile:
    """python-pytest, but a collection ImportError counts as a compile error (like javac or tsc)."""
    return PY.model_copy(update={"compile_error": [r"ImportError while importing test module"]})


def test_compile_crash_tests_accepted_and_counted_statically(mini_repo, tmp_path):
    coder = FakeCoder([noop, add_mul])
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED], writer=writer_reply(PARAM_TEST)), coder,
                  profile=compiled_profile())
    [written] = [e for e in events(fc) if e["kind"] == "tests_written"]
    assert written["crashed"] is True and written["collected"] is True
    [loop_start] = [e for e in events(fc) if e["kind"] == "loop_start"]
    assert loop_start["new_tests_total"] == 1  # one `def test_` in the new file, counted statically
    verifies = [e for e in events(fc) if e["kind"] == "verify"]
    assert verifies[0]["crashed"] is True and verifies[0]["new_passed"] == 0
    assert out.status == "done"
    assert (out.new_passed, out.new_total) == (3, 3)  # once it compiles: the set-difference count
    assert "ImportError" in (coder.feedbacks[1] or "")


def test_ts_style_suite_crash_accepted_statically_then_recounted_from_real_ids(mini_repo, tmp_path, monkeypatch):
    """jest/ts-jest: a new test file importing a symbol that does not exist yet makes run_tests return a
    crash (the verifier turns jest's "Test suite failed to run" fake test into one). The tests are
    accepted as red for the right reason and counted statically; once the code compiles the count is
    taken from the real, file-bound ids."""
    from factory import orchestrator
    from factory.verifier import TestResult

    base = {"tests/test_calc.py Calc::adds"}
    real = {"tests/test_factory_mul.py Mul::multiplies", "tests/test_factory_mul.py Mul::by zero"}
    console = (
        "FAIL tests/test_factory_mul.py\n  \u25cf Test suite failed to run\n\n"
        "    tests/test_factory_mul.py:1:10 - error TS2305: Module '\"../src\"' has no exported member 'mul'.\n"
    )
    suite_id = "Test suite failed to run::tests\\test_factory_mul.py"
    calls: list[str] = []

    def fake_run_tests(repo, profile, junit_path, timeout_s=900, python=sys.executable):
        has_test = (Path(repo) / "tests" / "test_factory_mul.py").exists()
        compiles = "def mul" in (Path(repo) / "calc.py").read_text(encoding="utf-8")
        if has_test and not compiles:
            calls.append("crash")
            return TestResult(set(base), {suite_id}, True, console,
                              {suite_id: "Test suite failed to run\nerror TS2305: has no exported member 'mul'"})
        calls.append("real" if has_test else "baseline")
        return TestResult(base | real if has_test else set(base), set(), False, "")

    monkeypatch.setattr(orchestrator, "run_tests", fake_run_tests)
    profile = PY.model_copy(update={"compile_error": BUILTIN["node-jest"].compile_error})
    coder = FakeCoder([noop, add_mul])
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED], writer=writer_reply(PARAM_TEST)), coder,
                  profile=profile)
    [written] = [e for e in events(fc) if e["kind"] == "tests_written"]
    assert written["crashed"] is True and written["collected"] is True
    [loop_start] = [e for e in events(fc) if e["kind"] == "loop_start"]
    assert loop_start["new_tests_total"] == 1  # static count: one `def test_` in the new file
    verifies = [e for e in events(fc) if e["kind"] == "verify"]
    assert verifies[0]["crashed"] is True and verifies[0]["new_passed"] == 0
    assert calls[0] == "baseline" and calls[1] == "crash" and calls[-1] == "real"
    assert out.status == "done"
    assert (out.new_passed, out.new_total) == (2, 2)  # recounted from the real ids once it compiles


def test_secret_in_green_state_reverted_with_feedback(mini_repo, tmp_path):
    key = "AKIA" + "QWERTYUIOPASDFGH"
    leaky = write("calc.py", ADD_MUL + f"KEY = '{key}'\n")
    coder = FakeCoder([leaky, add_mul])
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED]), coder)
    assert out.status == "done"
    assert out.loops == 2
    feedback = coder.feedbacks[1] or ""
    assert feedback.startswith("## Secrets: remove these secrets; read them from configuration or the environment")
    assert "calc.py:3 (aws_access_key)" in feedback
    assert key not in feedback
    [found] = [e for e in events(fc) if e["kind"] == "secrets_found"]
    assert found["hits"] == ["calc.py:3 (aws_access_key)"]
    assert key not in (fc.run_dir / "events.jsonl").read_text(encoding="utf-8")
    assert key not in git_out(fc.repo, "log", "-p")
    assert "factory: f1/1 green after loop 1" not in subjects(fc.repo)


def _react_repo(mini_repo: Path) -> None:
    # the Sunset checks apply only to a repo that lists Sunset UI
    (mini_repo / "package.json").write_text('{"dependencies": {"react": "^19.0.0", "@acme/sunset-ui": "^1.0.0"}}\n',
                                            encoding="utf-8", newline="\n")
    _git(mini_repo, "add", "-A")
    _git(mini_repo, "commit", "--no-verify", "-m", "react app")


def _mui_button(repo: Path) -> None:
    add_mul(repo)
    (repo / "src").mkdir()
    (repo / "src" / "App.jsx").write_text(
        'import Button from "@mui/material/Button"\nexport const App = () => <Button>Go</Button>\n',
        encoding="utf-8", newline="\n",
    )


def test_standards_violation_reverted_with_feedback(mini_repo, tmp_path):
    _react_repo(mini_repo)
    coder = FakeCoder([_mui_button, add_mul])
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED]), coder)
    assert out.status == "done"
    assert out.loops == 2
    feedback = coder.feedbacks[1] or ""
    assert feedback.startswith("## Coding standards: fix these (see rules/)\n")
    assert "src/App.jsx:1 [sunset-foreign-ui]" in feedback
    [found] = [e for e in events(fc) if e["kind"] == "standards_found"]
    assert found["hits"] == ["src/App.jsx:1 (sunset-foreign-ui)"]
    [revert] = [e for e in events(fc) if e["kind"] == "revert"]
    assert revert["reason"] == "standards"
    assert "factory: f1/1 green after loop 1" not in subjects(fc.repo)
    assert not (fc.repo / "src" / "App.jsx").exists()


def test_repeated_standards_hit_is_waived_and_shown_to_the_reviewer(mini_repo, tmp_path):
    _react_repo(mini_repo)
    llm = make_llm([APPROVED])
    coder = FakeCoder([_mui_button, _mui_button])
    out, fc = run(mini_repo, tmp_path, llm, coder)
    assert out.status == "done"
    assert out.loops == 2
    assert [e["reason"] for e in events(fc) if e["kind"] == "revert"] == ["standards"]
    [found] = [e for e in events(fc) if e["kind"] == "standards_found"]
    assert found["loop"] == 1
    [waived] = [e for e in events(fc) if e["kind"] == "standards_waived"]
    assert waived["loop"] == 2 and waived["hits"] == ["src/App.jsx:1 (sunset-foreign-ui)"]
    assert "factory: f1/1 green after loop 2" in subjects(fc.repo)
    assert (fc.repo / "src" / "App.jsx").exists()
    [reviewer_prompt] = [text for agent, text in llm.prompts if agent == "reviewer"]
    assert "waived by the factory" in reviewer_prompt
    assert "src/App.jsx (sunset-foreign-ui)" in reviewer_prompt


def test_standards_check_can_be_switched_off(mini_repo, tmp_path):
    _react_repo(mini_repo)
    settings = settings_for(mini_repo, tmp_path, standards_check=False)
    coder = FakeCoder([_mui_button])
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED]), coder, settings=settings)
    assert out.status == "done" and out.loops == 1
    assert "standards_found" not in kinds(fc)


def test_sunset_component_docs_go_to_the_coder_by_plan_words(mini_repo, tmp_path):
    docs = mini_repo / "node_modules" / "@acme" / "sunset-ui" / "agents" / "components"
    docs.mkdir(parents=True)
    for name in ("button", "date-picker", "dialog", "card", "stack", "grid", "page", "table", "badge"):
        (docs / f"{name}.md").write_text(f"# {name}\n", encoding="utf-8")
    # the docs folder is found through the Sunset package the repo lists
    (mini_repo / "package.json").write_text('{"dependencies": {"@acme/sunset-ui": "^1.0.0"}}\n', encoding="utf-8")
    _git(mini_repo, "add", "-A")  # the run works on a clone, so the installed package must be committed
    _git(mini_repo, "commit", "--no-verify", "-m", "installed sunset")
    plan = dict(PLAN, summary="A page with a Date Picker and a Button in a card inside a dialog, a grid, a table",
                tasks=[{"id": "t1", "description": "add mul with a stack", "files": ["calc.py"]}])
    llm = FakeLLM({"planner": [json.dumps(plan)], "test_writer": writer_reply(MUL_TEST), "reviewer": [APPROVED]})
    coder = FakeCoder([add_mul])
    coder.read_files = [tmp_path / "RULES.md"]
    out, fc = run(mini_repo, tmp_path, llm, coder)
    assert out.status == "done"
    names = [p.name for p in coder.read_files]
    assert names[0] == "RULES.md"
    # exact component names (Button) first, then plain words in plan order; max 5
    assert names[1:] == ["button.md", "page.md", "date-picker.md", "card.md", "dialog.md"]
    assert "badge.md" not in names
    [logged] = [e for e in events(fc) if e["kind"] == "sunset_docs"]
    assert logged["files"] == names[1:]


def test_no_sunset_docs_leaves_read_files_alone(mini_repo, tmp_path):
    coder = FakeCoder([add_mul])
    coder.read_files = [tmp_path / "RULES.md"]
    run(mini_repo, tmp_path, make_llm([APPROVED]), coder)
    assert coder.read_files == [tmp_path / "RULES.md"]


def _clock(monkeypatch):
    from factory import orchestrator

    now = [0.0]
    monkeypatch.setattr(orchestrator, "_now", lambda: now[0])
    return now


def test_feature_deadline_stops(mini_repo, tmp_path, monkeypatch):
    now = _clock(monkeypatch)

    def slow_noop(repo):
        now[0] += 100

    coder = FakeCoder([slow_noop, noop])
    fc = make_fc(mini_repo, tmp_path, make_llm([]), coder)
    out = feature(fc, deadline=50)  # well before the 2400 s feature budget
    assert len(coder.feedbacks) == 1
    assert out.status == "failed"
    [ev] = [e for e in events(fc) if e["kind"] == "budget_exceeded"]
    assert ev["where"] == "before_loop" and ev["reason"] == "deadline"


def test_past_deadline_spends_nothing(mini_repo, tmp_path, monkeypatch):
    _clock(monkeypatch)
    llm, coder = make_llm([]), FakeCoder([])
    fc = make_fc(mini_repo, tmp_path, llm, coder)
    out = feature(fc, deadline=-1)
    assert out.status == "failed" and "deadline" in out.summary
    assert llm.calls == [] and coder.feedbacks == []
    assert head(fc.repo) == out.start_sha


def test_events_carry_feature_id(mini_repo, tmp_path):
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED], writer=writer_reply(MUL_TEST, holdout=HOLDOUT)),
                  FakeCoder([add_mul]))
    assert out.status == "done"
    evs = [e for e in events(fc) if e["agent"] == "orchestrator"]
    assert len(evs) > 5
    assert all(e.get("feature") == "f1" for e in evs), [e["kind"] for e in evs if e.get("feature") != "f1"]


def test_commit_messages_have_feature_prefix(mini_repo, tmp_path):
    fc = make_fc(mini_repo, tmp_path, make_llm([APPROVED], writer=writer_reply(MUL_TEST, holdout=HOLDOUT)),
                 FakeCoder([add_mul]))
    out = feature(fc, index=2, total=3)
    assert out.status == "done"
    assert subjects(fc.repo) == [
        "factory: f2/3 done: Add mul",
        "factory: f2/3 hold-out tests",
        "factory: f2/3 green after loop 1",
        "factory: f2/3 tests: Add mul",
        "initial",
    ]
    assert set(git_out(fc.repo, "log", "-4", "--format=%an").split()) == {"factory"}


def test_title_falls_back_to_first_line(mini_repo, tmp_path):
    fc = make_fc(mini_repo, tmp_path, make_llm([APPROVED]), FakeCoder([add_mul]))
    run_feature(fc, "Add a mul function\nmore text", "f1", 1, 1, INF)
    assert subjects(fc.repo)[0] == "factory: f1/1 done: Add a mul function"


def test_retry_feedback_reaches_first_coder_call(mini_repo, tmp_path):
    coder = FakeCoder([add_mul])
    fc = make_fc(mini_repo, tmp_path, make_llm([APPROVED]), coder)
    feature(fc, retry_feedback="tests never went green")
    assert "tests never went green" in (coder.feedbacks[0] or "")


def test_rules_reach_planner_and_reviewer(mini_repo, tmp_path):
    llm = make_llm([APPROVED])
    seen: list[tuple[str, str]] = []
    real = llm.complete

    def spy(alias, messages, agent):
        seen.append((agent, messages[0]["content"]))
        return real(alias, messages, agent)

    llm.complete = spy
    run(mini_repo, tmp_path, llm, FakeCoder([add_mul]), rules="Screens use Sunset UI.")
    planner = next(p for a, p in seen if a == "planner")
    reviewer = next(p for a, p in seen if a == "reviewer")
    assert "Screens use Sunset UI." in planner
    assert "## Repository and organiser rules\nScreens use Sunset UI." in reviewer


def test_manifest_change_triggers_reinstall(mini_repo, tmp_path, monkeypatch):
    from factory import orchestrator

    calls = []

    def fake_install(repo, profile, timeout_s):
        calls.append((repo, profile.name, timeout_s))
        return True, "installed"

    monkeypatch.setattr(orchestrator, "install", fake_install)

    def add_dep(repo):
        add_mul(repo)
        (repo / "requirements.txt").write_text("tinydb\n", encoding="utf-8")

    settings = settings_for(mini_repo, tmp_path, install_timeout_s=77)
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED]), FakeCoder([add_dep]), settings=settings)
    assert out.status == "done"
    assert calls == [(fc.repo, "python-pytest", 77)]
    assert "reinstall" in kinds(fc)


def test_manifest_install_failure_is_a_failed_verify(mini_repo, tmp_path, monkeypatch):
    from factory import orchestrator

    monkeypatch.setattr(orchestrator, "install", lambda repo, profile, timeout_s: (False, "resolver exploded"))

    def add_dep(repo):
        add_mul(repo)
        (repo / "requirements.txt").write_text("nope==0\n", encoding="utf-8")

    coder = FakeCoder([add_dep, add_mul])
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED]), coder)
    assert out.status == "done"
    assert out.loops == 2
    assert "resolver exploded" in (coder.feedbacks[1] or "")
    assert not (fc.repo / "requirements.txt").exists()
    assert [e["reason"] for e in events(fc) if e["kind"] == "revert"] == ["install_failed"]


# --- Test Writer: right-reason check and repair ------------------------------------------


def test_test_writer_repair(mini_repo, tmp_path):
    writer = writer_reply("def test_mul(:\n", MUL_TEST)
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED], writer=writer), FakeCoder([add_mul]))
    assert out.status == "done"
    tests_commit = git_out(fc.repo, "log", "--format=%H", "--grep=^factory: f1/1 tests: ").split()[0]
    content = git_out(fc.repo, "show", f"{tests_commit}:tests/test_factory_mul.py")
    assert "calc.mul(2, 3)" in content
    assert "def test_mul(:" not in git_out(fc.repo, "log", "-p")
    assert [e["attempt"] for e in events(fc) if e["kind"] == "tests_written"] == [1, 2]


def test_no_valid_tests_is_logged(mini_repo, tmp_path):
    bad = "def test_mul(:\n"
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED], writer=writer_reply(bad, bad, bad)),
                  FakeCoder([add_mul]))
    assert "no_valid_tests" in kinds(fc)
    assert out.new_total == 0
    # the code is kept and delivered, but nothing checks it: never `done` (run 20261211-231516)
    assert out.status == "partial" and out.summary.startswith("untested:")


def test_new_tests_already_pass_warns(mini_repo, tmp_path):
    passing = "def test_trivial():\n    assert True\n"
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED], writer=writer_reply(passing)), FakeCoder([noop]))
    assert "new_tests_already_pass" in kinds(fc)
    assert "satisfied_check" not in kinds(fc)  # without a claim from change impact the Coder still runs


ADD_TEST = "from calc import add\n\n\ndef test_add_again():\n    assert add(2, 3) == 5\n"
ADD_HOLDOUT = "def test_add_zero_again():\n    from calc import add\n    assert add(0, 4) == 4\n"


def test_a_satisfied_claim_and_passing_tests_end_the_feature_without_the_coder(mini_repo, tmp_path):
    """Runs 20261212-021214 / -095008: the code already did it; the Coder spent 28 and 5 minutes finding that out."""
    coder = FakeCoder([add_mul])
    fc = make_fc(mini_repo, tmp_path, make_llm([APPROVED], writer=writer_reply(ADD_TEST, holdout=ADD_HOLDOUT)), coder)
    fc.satisfied_claim = "calc.add already adds"
    start = head(fc.repo)
    out = feature(fc)
    assert out.status == "satisfied" and "calc.add already adds" in out.summary
    assert coder.feedbacks == [] and "coder" not in kinds(fc) and "already_satisfied" in kinds(fc)
    assert head(fc.repo) == start and git_out(fc.repo, "status", "--porcelain") == ""
    assert (out.new_total, out.holdout_passed, out.holdout_total) == (1, 1, 1)


def test_a_satisfied_claim_with_a_red_holdout_goes_on_to_the_coder(mini_repo, tmp_path):
    red = "def test_mul_hidden():\n    from calc import mul\n    assert mul(2, 2) == 4\n"
    fc = make_fc(mini_repo, tmp_path, make_llm([APPROVED], writer=writer_reply(ADD_TEST, holdout=red)),
                 FakeCoder([add_mul]))
    fc.satisfied_claim = "calc.add already adds"
    out = feature(fc)
    assert out.status == "done"
    assert [e["green"] for e in events(fc) if e["kind"] == "satisfied_check"] == [False]
    assert "coder" in kinds(fc)


def test_the_same_failure_three_times_stops_the_feature(mini_repo, tmp_path):
    """Run 20261212-005002: five loops repeated the same failures."""
    out, fc = run(mini_repo, tmp_path, make_llm([]), FakeCoder([noop] * 5))
    assert out.status == "failed" and out.loops == 3
    assert out.summary.startswith("stuck: the same failure ended 3 loops")
    assert [e["loop"] for e in events(fc) if e["kind"] == "stuck"] == [4]
    assert sum(1 for e in events(fc) if e["kind"] == "coder") == 3


BROKEN_SETUP_TEST = "import calc\n\n\ndef test_mul():\n    factor = int('x')\n    assert calc.mul(2, factor) == 6\n"
WRONG_EXPECTATION = "import calc\n\n\ndef test_mul():\n    assert calc.mul(2, 3) == 7\n"


def revision_reply(*pairs: tuple[str, str]) -> str:
    return json.dumps({"files": [{"path": p, "content": c} for p, c in pairs]})


def test_wrong_reason_tests_are_repaired(mini_repo, tmp_path):
    first = json.dumps({"files": [{"path": "tests/test_factory_broken.py", "content": BROKEN_SETUP_TEST}]})
    second = writer_reply(MUL_TEST)[0]
    llm = make_llm([APPROVED], writer=[first, second])
    seen: list[str] = []
    real = llm.complete

    def spy(alias, messages, agent):
        seen.append(messages[0]["content"])
        return real(alias, messages, agent)

    llm.complete = spy
    out, fc = run(mini_repo, tmp_path, llm, FakeCoder([add_mul]))
    assert out.status == "done"
    wrong = [e for e in events(fc) if e["kind"] == "tests_wrong_reason"]
    assert len(wrong) == 1
    assert wrong[0]["attempt"] == 1
    (test_id, detail), = wrong[0]["tests"].items()
    assert test_id.endswith("test_factory_broken::test_mul")
    assert detail.startswith("ValueError")
    tests_commit = git_out(fc.repo, "log", "--format=%H", "--grep=^factory: f1/1 tests: ").split()[0]
    assert "test_factory_broken" not in git_out(fc.repo, "ls-tree", "-r", "--name-only", tests_commit)
    assert not (fc.repo / "tests" / "test_factory_broken.py").exists()
    with_feedback = [p for p in seen if "ValueError" in p]  # attempt 2 prompt carries the feedback
    assert with_feedback and "test_mul" in with_feedback[0] and "fix the test code" in with_feedback[0].lower()
    assert [e["attempt"] for e in events(fc) if e["kind"] == "tests_written"] == [1, 2]


def test_wrong_reason_on_every_attempt_means_no_valid_tests(mini_repo, tmp_path):
    bad = json.dumps({"files": [{"path": "tests/test_factory_broken.py", "content": BROKEN_SETUP_TEST}]})
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED], writer=[bad, bad, bad]), FakeCoder([add_mul]))
    assert kinds(fc).count("tests_wrong_reason") == 3
    assert "no_valid_tests" in kinds(fc)
    assert out.new_total == 0


def test_test_type_errors_send_the_tests_back_before_they_run(mini_repo, tmp_path, monkeypatch):
    error = "tests/test_factory_mul.py(1,1): error TS2591: Cannot find name 'node:fs'."
    calls: list[list[str]] = []

    def fake_typecheck(repo, profile, files, timeout_s):
        calls.append(files)
        return [error] if len(calls) == 1 else []

    monkeypatch.setattr(orchestrator, "new_test_type_errors", fake_typecheck)
    llm = make_llm([APPROVED], writer=writer_reply(MUL_TEST) * 2)
    seen: list[str] = []
    real = llm.complete

    def spy(alias, messages, agent):
        seen.append(messages[0]["content"])
        return real(alias, messages, agent)

    llm.complete = spy
    out, fc = run(mini_repo, tmp_path, llm, FakeCoder([add_mul]))
    assert out.status == "done"
    typed = [e for e in events(fc) if e["kind"] == "tests_type_errors"]
    assert [(e["attempt"], e["errors"]) for e in typed] == [(1, [error])]
    assert [e["attempt"] for e in events(fc) if e["kind"] == "tests_written"] == [2]  # attempt 1 never ran
    assert any("node:fs" in p and "type check" in p for p in seen)  # attempt 2 hears why
    assert "tests/test_factory_mul.py" in calls[0]


def test_test_typecheck_can_be_turned_off(mini_repo, tmp_path, monkeypatch):
    monkeypatch.setattr(orchestrator, "new_test_type_errors", lambda *a: ["x(1,1): error TS2591: nope"])
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED], writer=writer_reply(MUL_TEST)), FakeCoder([add_mul]),
                  settings=settings_for(mini_repo, tmp_path).model_copy(update={"test_typecheck": False}))
    assert out.status == "done" and "tests_type_errors" not in kinds(fc)


# --- mid-run test revision ---------------------------------------------------------------


def test_mid_run_revision_unblocks(mini_repo, tmp_path):
    protected_before = (mini_repo / "tests" / "test_calc.py").read_bytes()
    revised = revision_reply(("tests/test_factory_mul.py", MUL_TEST))
    llm = make_llm([APPROVED], writer=writer_reply(WRONG_EXPECTATION) + [revised])
    coder = FakeCoder([add_mul, noop, noop])
    out, fc = run(mini_repo, tmp_path, llm, coder)
    assert out.status == "done"
    assert out.loops <= 3
    assert (out.new_passed, out.new_total) == (1, 1)
    assert (fc.repo / "tests" / "test_calc.py").read_bytes() == protected_before
    assert "== 6" in (fc.repo / "tests" / "test_factory_mul.py").read_text(encoding="utf-8")
    assert kinds(fc).count("tests_revised") == 1
    assert "tests_revision_rejected" not in kinds(fc)
    assert "factory: f1/1 tests revised" in subjects(fc.repo)
    ev_revised = next(e for e in events(fc) if e["kind"] == "tests_revised")
    assert ev_revised["new_passed"] == 1 and ev_revised["loop"] == 2
    assert [e["loop"] for e in events(fc) if e["kind"] == "verify"] == [1, 2]


def test_revised_tests_become_protected_base(mini_repo, tmp_path):
    revised = revision_reply(("tests/test_factory_mul.py", WRONG_EXPECTATION.replace("7", "6")
                              + "\n\ndef test_other():\n    assert calc.mul(0, 5) == 1\n"))
    llm = make_llm([], writer=writer_reply(WRONG_EXPECTATION) + [revised])
    tamper = write("tests/test_factory_mul.py", "def test_mul():\n    assert True\n")
    coder = FakeCoder([add_mul, noop, tamper, noop, noop])
    out, fc = run(mini_repo, tmp_path, llm, coder)
    assert "tests_revised" in kinds(fc)
    violations = [e for e in events(fc) if e["kind"] == "revert" and e["reason"] == "protected_violation"]
    assert len(violations) == 1  # edits to the revised file are now protected
    assert "def test_other" in _before_drop(fc.repo, "tests/test_factory_mul.py")


def test_revision_prompt_contains_failures_and_coder_diff(mini_repo, tmp_path):
    seen: list[str] = []
    revised = revision_reply(("tests/test_factory_mul.py", MUL_TEST))
    llm = make_llm([APPROVED], writer=writer_reply(WRONG_EXPECTATION) + [revised])
    real = llm.complete

    def spy(alias, messages, agent):
        seen.append(messages[0]["content"])
        return real(alias, messages, agent)

    llm.complete = spy
    run(mini_repo, tmp_path, llm, FakeCoder([add_mul, noop, noop]))
    prompt = next(p for p in seen if "Failures of your new tests" in p)
    assert "AssertionError" in prompt
    assert "def mul(a, b)" in prompt
    assert "calc.mul(2, 3) == 7" in prompt


def test_revision_happens_once_and_respects_protection(mini_repo, tmp_path):
    bad = revision_reply(("tests/test_factory_mul.py", MUL_TEST), ("tests/test_calc.py", "def test_add():\n    pass\n"))
    protected_before = (mini_repo / "tests" / "test_calc.py").read_bytes()
    llm = make_llm([], writer=writer_reply(WRONG_EXPECTATION) + [bad, bad, bad])
    out, fc = run(mini_repo, tmp_path, llm, FakeCoder([add_mul] + [noop] * 4),
                  settings=settings_for(mini_repo, tmp_path, stuck_after=0))
    assert out.loops == 5
    assert out.status == "partial"
    assert kinds(fc).count("tests_revision_rejected") == 1
    assert "tests_revised" not in kinds(fc)
    assert (fc.repo / "tests" / "test_calc.py").read_bytes() == protected_before
    assert out.dropped_tests == ["tests/test_factory_mul.py"]  # still red at the end: removed from the branch
    assert not (fc.repo / "tests" / "test_factory_mul.py").exists()
    assert "factory: f1/1 tests revised" not in subjects(fc.repo)


def test_revision_rejected_if_it_breaks_collection(mini_repo, tmp_path):
    revised = revision_reply(("tests/test_factory_mul.py", "def test_mul(:\n"))
    llm = make_llm([], writer=writer_reply(WRONG_EXPECTATION) + [revised])
    out, fc = run(mini_repo, tmp_path, llm, FakeCoder([add_mul] + [noop] * 4))
    rejected = [e for e in events(fc) if e["kind"] == "tests_revision_rejected"]
    assert len(rejected) == 1
    assert "tests_revised" not in kinds(fc)
    assert out.dropped_tests == ["tests/test_factory_mul.py"]


def test_no_revision_when_some_new_test_passes(mini_repo, tmp_path):
    mixed = "import calc\n\n\ndef test_mul():\n    assert calc.mul(2, 3) == 6\n\n\ndef test_wrong():\n    assert calc.mul(2, 3) == 7\n"
    out, fc = run(mini_repo, tmp_path, make_llm([], writer=writer_reply(mixed)), FakeCoder([add_mul] + [noop] * 4))
    assert "tests_revised" not in kinds(fc)
    assert "tests_revision_rejected" not in kinds(fc)
    assert out.status == "partial"


CONFLICTING = MUL_TEST + "\n\ndef test_add_one():\n    assert calc.add(1, 1) == 3\n"  # contradicts test_add


def test_new_test_that_contradicts_old_tests_is_revised(mini_repo, tmp_path):
    """Run 20261212-005002: a new test passed only when old tests broke; 1 of 2 failing never triggered a revision."""
    seen: list[str] = []
    revised = revision_reply(("tests/test_factory_mul.py",
                              MUL_TEST + "\n\ndef test_add_one():\n    assert calc.add(1, 1) == 2\n"))
    llm = make_llm([APPROVED], writer=writer_reply(CONFLICTING) + [revised])
    real = llm.complete

    def spy(alias, messages, agent):
        seen.append(messages[0]["content"])
        return real(alias, messages, agent)

    llm.complete = spy
    off_by_one = write("calc.py", "def add(a, b): return a + b + 1\ndef mul(a, b): return a * b\n")
    out, fc = run(mini_repo, tmp_path, llm, FakeCoder([off_by_one, add_mul, noop, noop]))
    conflict = [e for e in events(fc) if e["kind"] == "tests_conflict"]
    assert len(conflict) == 1 and conflict[0]["tests"][0].endswith("test_add_one")
    assert "tests_revised" in kinds(fc)
    assert out.status == "done" and (out.new_passed, out.new_total) == (2, 2)
    prompt = next(p for p in seen if "contradict tests that already pass" in p)
    assert "test_add_one" in prompt
    coder = [e for e in events(fc) if e["kind"] == "feedback" and e["to"] == "coder"]
    assert coder[0]["gates"] == ["regression", "conflict"]  # loop 1 broke test_add: the Coder hears why
    assert "Target tests that contradict tests that passed before" in coder[0]["text"]
    assert "do not repeat the change of loop 1" in coder[0]["text"]


def test_coder_hears_of_the_conflict_when_the_revision_does_not_fix_it(mini_repo, tmp_path):
    bad = revision_reply(("tests/test_factory_mul.py", "def test_mul(:\n"))  # rejected: does not collect
    llm = make_llm([], writer=writer_reply(CONFLICTING) + [bad])
    off_by_one = write("calc.py", "def add(a, b): return a + b + 1\ndef mul(a, b): return a * b\n")
    out, fc = run(mini_repo, tmp_path, llm, FakeCoder([off_by_one, add_mul, off_by_one, noop, noop]))
    assert "tests_revision_rejected" in kinds(fc)
    coder = [e for e in events(fc) if e["kind"] == "feedback" and e["to"] == "coder"]
    assert coder[1]["gates"] == ["tests", "conflict"]  # loop 2 kept old tests green; test_add_one still fails
    assert "Loop 1 ended with this same problem" in coder[2]["text"]  # loop 3 went back to loop 1's change
    assert out.status == "partial"
    assert out.summary.startswith("kept loop 2: 1 of 2 target test(s) pass, tests that passed before still pass")


def test_no_revision_when_coder_changed_nothing(mini_repo, tmp_path):
    out, fc = run(mini_repo, tmp_path, make_llm([], writer=writer_reply(WRONG_EXPECTATION)), FakeCoder([noop] * 5))
    assert "tests_revised" not in kinds(fc)
    assert "tests_revision_rejected" not in kinds(fc)
    assert out.status == "failed"


def test_no_revision_when_old_suite_is_broken(mini_repo, tmp_path):
    breaks_old = write("calc.py", "def add(a, b): return 0\n" + "def mul(a, b): return a * b\n")
    out, fc = run(mini_repo, tmp_path, make_llm([], writer=writer_reply(WRONG_EXPECTATION)),
                  FakeCoder([breaks_old] * 5))
    assert "tests_revised" not in kinds(fc)
    assert "tests_revision_rejected" not in kinds(fc)


TWO_WRONG = (
    "import calc\n\n\n"
    "def test_mul():\n    assert calc.mul(2, 3) == 7\n\n\n"
    "def test_mul_zero():\n    assert calc.mul(0, 3) == 1\n"
)


def test_revision_with_fewer_tests_is_rejected(mini_repo, tmp_path):
    revised = revision_reply(("tests/test_factory_mul.py", MUL_TEST))
    llm = make_llm([], writer=writer_reply(TWO_WRONG) + [revised])
    out, fc = run(mini_repo, tmp_path, llm, FakeCoder([add_mul] + [noop] * 4))
    [rejected] = [e for e in events(fc) if e["kind"] == "tests_revision_rejected"]
    assert "fewer new tests" in rejected["reason"]
    assert "tests_revised" not in kinds(fc)
    assert out.new_total == 2
    assert "== 7" in _before_drop(fc.repo, "tests/test_factory_mul.py")


def test_revision_adding_skip_marker_is_rejected(mini_repo, tmp_path):
    skipping = (
        "import calc\nimport pytest\n\n\n"
        "def test_mul():\n    assert calc.mul(2, 3) == 6\n\n\n"
        "def test_mul_zero():\n    assert calc.mul(0, 3) == 0\n\n\n"
        "@pytest.mark.skip(reason='later')\ndef test_mul_neg():\n    assert calc.mul(-1, 3) == 1\n"
    )
    revised = revision_reply(("tests/test_factory_mul.py", skipping))
    llm = make_llm([], writer=writer_reply(TWO_WRONG) + [revised])
    out, fc = run(mini_repo, tmp_path, llm, FakeCoder([add_mul] + [noop] * 4))
    [rejected] = [e for e in events(fc) if e["kind"] == "tests_revision_rejected"]
    assert "skip/xfail" in rejected["reason"]
    assert "tests_revised" not in kinds(fc)
    assert "pytest.mark.skip" not in _before_drop(fc.repo, "tests/test_factory_mul.py")


def test_revision_llm_outage_is_rejected_not_fatal(mini_repo, tmp_path):
    llm = FailingAgentLLM({"planner": [json.dumps(PLAN)], "test_writer": writer_reply(WRONG_EXPECTATION)},
                          failing_agent="NONE")
    real = llm.complete

    def complete(alias, messages, agent):
        if agent == "test_writer" and not llm.replies["test_writer"]:
            raise ConnectionError("provider down")
        return real(alias, messages, agent)

    llm.complete = complete
    out, fc = run(mini_repo, tmp_path, llm, FakeCoder([add_mul] + [noop] * 4))
    rejected = [e for e in events(fc) if e["kind"] == "tests_revision_rejected"]
    assert len(rejected) == 1 and "provider down" in rejected[0]["reason"]
    assert out.status == "partial"
    assert "tests_revised" not in kinds(fc)


# --- never leave a half-applied tree -----------------------------------------------------


class RaisingCoder(FakeCoder):
    """Applies the scripted edit, then raises (a coder crashing mid-task)."""

    def run(self, task, plan, repo, feedback):
        super().run(task, plan, repo, feedback)
        raise RuntimeError("coder blew up")


def test_exception_in_fix_loop_resets_to_checkpoint(mini_repo, tmp_path):
    fc = make_fc(mini_repo, tmp_path, make_llm([APPROVED]), RaisingCoder([add_mul]))
    try:
        feature(fc)
    except RuntimeError:
        pass
    else:
        raise AssertionError("expected run_feature to re-raise")
    assert git_out(fc.repo, "status", "--porcelain") == ""
    assert "def mul" not in (fc.repo / "calc.py").read_text(encoding="utf-8")
    assert subjects(fc.repo)[0] == "factory: f1/1 tests: Add mul"


def test_unexpected_error_reraises_and_leaves_tree_clean(mini_repo, tmp_path):
    llm = FakeLLM({"planner": [json.dumps(PLAN)]})  # the Test Writer has no reply: AssertionError
    fc = make_fc(mini_repo, tmp_path, llm, FakeCoder([]))
    try:
        feature(fc)
    except AssertionError as exc:
        assert "test_writer" in str(exc)
    else:
        raise AssertionError("expected run_feature to re-raise")
    assert git_out(fc.repo, "status", "--porcelain") == ""
    assert head(fc.repo) == git_out(mini_repo, "rev-parse", "HEAD").strip()


def test_failing_reset_does_not_mask_original_error(mini_repo, tmp_path, monkeypatch):
    from factory import orchestrator

    real_reset = orchestrator.reset_hard
    state = {"armed": False}

    class ArmingCoder(RaisingCoder):
        def run(self, task, plan, repo, feedback):
            state["armed"] = True  # from here on every reset fails
            return super().run(task, plan, repo, feedback)

    def failing_reset(repo, sha):
        if state["armed"]:
            raise RuntimeError("reset exploded")
        real_reset(repo, sha)

    monkeypatch.setattr(orchestrator, "reset_hard", failing_reset)
    fc = make_fc(mini_repo, tmp_path, make_llm([APPROVED]), ArmingCoder([add_mul]))
    try:
        feature(fc)
    except RuntimeError as exc:
        assert str(exc) == "coder blew up"
    else:
        raise AssertionError("expected run_feature to re-raise")
    assert "reset_failed" in kinds(fc)


# --- budgets -----------------------------------------------------------------------------


def test_budget_stops_between_loops(mini_repo, tmp_path, monkeypatch):
    now = _clock(monkeypatch)

    def slow_noop(repo):
        now[0] += 150  # one coder call eats the whole budget

    coder = FakeCoder([slow_noop, noop, noop])
    settings = settings_for(mini_repo, tmp_path, feature_budget_s=100)
    out, fc = run(mini_repo, tmp_path, make_llm([]), coder, settings=settings)
    assert len(coder.feedbacks) == 1
    assert out.loops == 1
    assert out.status == "failed"
    [ev] = [e for e in events(fc) if e["kind"] == "budget_exceeded"]
    assert ev["where"] == "before_loop" and ev["budget_s"] == 100 and ev["reason"] == "feature_budget"


def test_budget_stops_between_tasks_and_discards_partial_work(mini_repo, tmp_path, monkeypatch):
    now = _clock(monkeypatch)
    two_tasks = {**PLAN, "tasks": [
        {"id": "t1", "description": "add mul", "files": ["calc.py"]},
        {"id": "t2", "description": "polish", "files": ["calc.py"]},
    ]}
    llm = make_llm([])
    llm.replies["planner"] = [json.dumps(two_tasks)]

    def slow_add_mul(repo):
        add_mul(repo)
        now[0] += 150

    coder = FakeCoder([slow_add_mul, noop])
    settings = settings_for(mini_repo, tmp_path, feature_budget_s=100)
    out, fc = run(mini_repo, tmp_path, llm, coder, settings=settings)
    assert len(coder.feedbacks) == 1
    assert [e["where"] for e in events(fc) if e["kind"] == "budget_exceeded"] == ["between_tasks"]
    assert out.status == "failed"
    assert "def mul" not in (fc.repo / "calc.py").read_text(encoding="utf-8")
    assert git_out(fc.repo, "status", "--porcelain") == ""


def test_default_feature_budget_is_forty_minutes():
    assert Settings().feature_budget_s == 2400


def test_every_test_run_uses_test_timeout_not_coder_timeout(mini_repo, tmp_path, monkeypatch):
    from factory import orchestrator

    seen: list[int] = []
    real = orchestrator.run_tests

    def spy(repo, profile, junit, timeout_s=900):
        seen.append(timeout_s)
        return real(repo, profile, junit, timeout_s)

    monkeypatch.setattr(orchestrator, "run_tests", spy)
    settings = settings_for(mini_repo, tmp_path, test_timeout_s=123, coder_timeout_s=7)
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED], writer=writer_reply(MUL_TEST, holdout=HOLDOUT)),
                  FakeCoder([add_mul]), settings=settings)
    assert out.status == "done"
    assert len(seen) >= 4 and set(seen) == {123}  # baseline, tests (with and without hold-out), loop, hold-out


def test_start_reporter_passes_status_settings(mini_repo, tmp_path, monkeypatch):
    from factory import orchestrator

    seen = []
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, *a, **kw: seen.append(cmd))
    settings = settings_for(mini_repo, tmp_path).model_copy(
        update={"status_interval_s": 42, "team_name": "agent-grid", "status_export_path": tmp_path / "x.md"})
    orchestrator._start_reporter(settings, tmp_path / "run")
    cmd = seen[0]
    assert cmd[:3] == [sys.executable, "-m", "factory.reporter"]
    assert cmd[cmd.index("--interval") + 1] == "42"
    assert cmd[cmd.index("--team") + 1] == "agent-grid"
    assert cmd[cmd.index("--export") + 1] == str(tmp_path / "x.md")
    plain = settings_for(mini_repo, tmp_path).model_copy(update={"status_export_path": None})
    orchestrator._start_reporter(plain, tmp_path / "run")
    assert "--export" not in seen[1]


# --- Task 10: hold-out tests -------------------------------------------------------------


def test_holdout_absent_while_coder_runs(mini_repo, tmp_path):
    seen: list[bool] = []

    def check_then(edit):
        def run_edit(repo):
            seen.append((repo / HOLDOUT_REL).exists())
            edit(repo)

        return run_edit

    coder = FakeCoder([check_then(abs_mul), check_then(add_mul)])
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED], writer=writer_reply(MUL_TEST, holdout=HOLDOUT)), coder)
    assert out.status == "done"
    assert seen == [False, False]
    stashed = fc.run_dir / "holdout" / "f1" / HOLDOUT_REL
    assert stashed.read_text(encoding="utf-8") == HOLDOUT
    [ev] = [e for e in events(fc) if e["kind"] == "holdout_stashed"]
    assert ev["files"] == [HOLDOUT_REL]
    tests_commit = git_out(fc.repo, "log", "--format=%H", "--grep=^factory: f1/1 tests: ").split()[0]
    assert HOLDOUT_REL not in git_out(fc.repo, "ls-tree", "-r", "--name-only", tests_commit)


def test_holdout_failure_feeds_names_not_code(mini_repo, tmp_path):
    coder = FakeCoder([abs_mul, add_mul])
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED], writer=writer_reply(MUL_TEST, holdout=HOLDOUT)), coder)
    assert out.status == "done"
    assert out.loops == 2
    feedback = coder.feedbacks[1] or ""
    assert feedback.startswith("## Hidden checks: 1 hidden checks fail: test_mul_negative\n")
    for line in HOLDOUT.splitlines():
        assert line.strip() not in feedback
    checks = [e for e in events(fc) if e["kind"] == "holdout_check"]
    assert [c["loop"] for c in checks] == [1, 2]
    assert checks[0]["failed_names"] == ["test_mul_negative"] and checks[1]["failed_names"] == []
    # the visible checkpoint stayed: loop 1's code was green for the visible tests
    assert "factory: f1/1 green after loop 1" in subjects(fc.repo)
    assert "revert" not in kinds(fc)
    # review happens only once the hold-out is green
    assert [e["loop"] for e in events(fc) if e["kind"] == "review"] == [2]


def test_holdout_green_then_committed(mini_repo, tmp_path):
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED], writer=writer_reply(MUL_TEST, holdout=HOLDOUT)),
                  FakeCoder([add_mul]))
    assert out.status == "done"
    assert (out.holdout_passed, out.holdout_total) == (1, 1)
    assert subjects(fc.repo)[:2] == ["factory: f1/1 done: Add mul", "factory: f1/1 hold-out tests"]
    assert (fc.repo / HOLDOUT_REL).read_text(encoding="utf-8") == HOLDOUT
    assert git_out(fc.repo, "status", "--porcelain") == ""
    assert "holdout_committed" in kinds(fc)


def test_holdout_red_at_cap_not_committed(mini_repo, tmp_path):
    coder = FakeCoder([abs_mul] * 5)
    out, fc = run(mini_repo, tmp_path, make_llm([], writer=writer_reply(MUL_TEST, holdout=HOLDOUT)), coder,
                  settings=settings_for(mini_repo, tmp_path, stuck_after=0))
    assert out.status == "partial"
    assert out.loops == 5
    assert (out.holdout_passed, out.holdout_total) == (0, 1)
    assert not (fc.repo / HOLDOUT_REL).exists()
    assert "test_factory_holdout_mul" not in git_out(fc.repo, "log", "--all", "--name-only")
    [ev] = [e for e in events(fc) if e["kind"] == "holdout_not_committed"]
    assert ev["reason"] == "cap"
    assert "review" not in kinds(fc)
    assert "hidden checks fail" in out.summary


def test_no_holdout_proceeds(mini_repo, tmp_path):
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED]), FakeCoder([add_mul]))
    assert out.status == "done"
    assert (out.holdout_passed, out.holdout_total) == (0, 0)
    assert "holdout_check" not in kinds(fc)
    assert "no_holdout" in kinds(fc)
    assert "factory: f1/1 hold-out tests" not in subjects(fc.repo)


HOLDOUT_SQUARE = (
    "import calc\n\n"
    "if not hasattr(calc, 'square'):\n"
    "    raise ImportError(\"Cannot find name 'square'\")\n\n\n"
    "def test_square():\n    assert calc.square(3) == 9\n"
)
add_mul_square = write("calc.py", ADD_MUL + "def square(a): return a * a\n")


def test_holdout_compile_crash_feedback_lists_symbols(mini_repo, tmp_path):
    coder = FakeCoder([add_mul, add_mul_square])
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED], writer=writer_reply(MUL_TEST, holdout=HOLDOUT_SQUARE)),
                  coder, profile=compiled_profile())
    assert out.status == "done"
    assert (coder.feedbacks[1] or "").startswith("## Hidden checks: hidden checks do not compile: missing square\n")
    assert (out.holdout_passed, out.holdout_total) == (1, 1)
    assert (out.new_passed, out.new_total) == (1, 1)


def test_holdout_wrong_reason_is_repaired(mini_repo, tmp_path):
    broken_holdout = "def test_mul_negative():\n    factor = int('x')\n"
    writer = writer_reply(MUL_TEST, holdout=broken_holdout) + writer_reply(MUL_TEST, holdout=HOLDOUT)
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED], writer=writer), FakeCoder([add_mul]))
    assert out.status == "done"
    wrong = [e for e in events(fc) if e["kind"] == "tests_wrong_reason"]
    assert len(wrong) == 1 and any("holdout" in t for t in wrong[0]["tests"])
    assert (out.holdout_passed, out.holdout_total) == (1, 1)


# --- review fix round 1 ------------------------------------------------------------------


def test_reverted_manifest_change_reinstalls_at_reset_sha(mini_repo, tmp_path, monkeypatch):
    from factory import orchestrator

    calls: list[tuple[str, bool]] = []

    def fake_install(repo, profile, timeout_s):
        calls.append((head(repo), (repo / "requirements.txt").exists()))
        return True, "installed"

    monkeypatch.setattr(orchestrator, "install", fake_install)

    def dep_and_regression(repo):  # declares a dependency, then breaks an old test: reverted
        write("calc.py", "def add(a, b): return 0\ndef mul(a, b): return a * b\n")(repo)
        (repo / "requirements.txt").write_text("tinydb\n", encoding="utf-8")

    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED]), FakeCoder([dep_and_regression, add_mul]))
    assert out.status == "done"
    tests_sha = git_out(fc.repo, "log", "--format=%H", "--grep=^factory: f1/1 tests: ").split()[0]
    # loop 1 installs with the manifest, the revert installs again for the checkpoint without it
    assert calls == [(tests_sha, True), (tests_sha, False)]
    [ev] = [e for e in events(fc) if e["kind"] == "reinstall_after_revert"]
    assert ev["to_sha"] == tests_sha and ev["reason"] == "regression" and ev["ok"] is True


def test_dependency_kept_at_checkpoint_needs_no_reinstall(mini_repo, tmp_path, monkeypatch):
    from factory import orchestrator

    calls: list[bool] = []

    def fake_install(repo, profile, timeout_s):
        calls.append((repo / "requirements.txt").exists())
        return True, "installed"

    monkeypatch.setattr(orchestrator, "install", fake_install)

    def dep_only(repo):  # old tests pass, no new test passes yet: a checkpoint that keeps the dependency
        (repo / "requirements.txt").write_text("tinydb\n", encoding="utf-8")

    two = "import calc\n\n\ndef test_mul():\n    assert calc.mul(2, 3) == 6\n"
    out, fc = run(mini_repo, tmp_path, make_llm([], writer=writer_reply(two)), FakeCoder([dep_only] + [noop] * 4))
    assert out.status == "partial"  # the dependency commit is a checkpoint
    assert calls == [True]  # kept at the checkpoint: no reinstall needed
    assert "reinstall_after_revert" not in kinds(fc)


def test_zero_test_repo_without_valid_tests_never_done(mini_repo, tmp_path):
    _git(mini_repo, "rm", "-q", "tests/test_calc.py")
    _git(mini_repo, "commit", "--no-verify", "-m", "no tests")
    bad = "def test_mul(:\n"
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED], writer=writer_reply(bad, bad, bad)),
                  FakeCoder([add_mul] * 5))
    [baseline] = [e for e in events(fc) if e["kind"] == "baseline"]
    assert baseline["empty"] is True
    assert "no_valid_tests" in kinds(fc)
    assert out.status != "done"
    assert "review" not in kinds(fc)


TRACE = "factory_holdout_trace.txt"
HOLDOUT_TRACING = (
    "from pathlib import Path\n\n"
    f"(Path(__file__).resolve().parent.parent / '{TRACE}').write_text('x')\n\n\n"
    "def test_mul_negative():\n    from calc import mul\n    assert mul(-2, 3) == -6\n"
)


def test_holdout_byproducts_never_stay_in_repo(mini_repo, tmp_path):
    seen: list[list[str]] = []

    def look_then(edit):
        def run_edit(repo):
            seen.append(sorted(p.name for p in repo.rglob("*holdout*") if ".git" not in p.parts))
            edit(repo)

        return run_edit

    coder = FakeCoder([look_then(abs_mul)] * 5)
    out, fc = run(mini_repo, tmp_path, make_llm([], writer=writer_reply(MUL_TEST, holdout=HOLDOUT_TRACING)), coder,
                  settings=settings_for(mini_repo, tmp_path, stuck_after=0))
    assert out.status == "partial"
    assert seen == [[]] * 5  # no hold-out file, trace file or cached bytecode while the Coder runs
    assert not (fc.repo / TRACE).exists()
    assert not [p for p in fc.repo.rglob("*holdout*") if ".git" not in p.parts]
    assert "holdout" not in git_out(fc.repo, "log", "--all", "--name-only")
    assert git_out(fc.repo, "status", "--porcelain") == ""


def _files(repo: Path) -> set[str]:
    return {p.relative_to(repo).as_posix() for p in repo.rglob("*") if p.is_file() and ".git" not in p.parts}


def _write(repo: Path, rel: str, text: str = "x\n") -> None:
    (repo / rel).parent.mkdir(parents=True, exist_ok=True)
    (repo / rel).write_text(text, encoding="utf-8", newline="\n")


def test_holdout_stem_keeps_the_marker():
    from factory.orchestrator import _holdout_stem
    assert _holdout_stem("date.factory.holdout.test.js") == "date.factory.holdout"
    assert _holdout_stem("cart.factory.holdout.spec.ts") == "cart.factory.holdout"
    assert _holdout_stem("test_calc_factory_holdout.py") == "test_calc_factory_holdout"
    assert _holdout_stem("CalcFactoryHoldoutTest.java") == "calcfactoryholdout"
    assert _holdout_stem("date.factory.test.js") is None


def test_js_holdout_byproducts_spare_the_source_and_tests_it_shares_a_name_with(mini_repo):
    """Kalamio, 11 Dec: `date.factory.holdout.test.js` once removed date.jsx, date.test.js and the visible tests."""
    from factory.orchestrator import _remove_holdout_byproducts
    common = "frontend/src/common"
    for rel in (f"{common}/date.jsx", f"{common}/date.test.js", f"{common}/dates-helper.js"):
        _write(mini_repo, rel)
    _git(mini_repo, "add", "-A")
    _git(mini_repo, "commit", "--no-verify", "-m", "js source")
    _write(mini_repo, f"{common}/date.factory.test.js")  # visible factory tests, not committed yet
    _write(mini_repo, f"{common}/date.factory.holdout.test.js")
    _write(mini_repo, f"{common}/__snapshots__/date.factory.holdout.test.js.snap")
    _write(mini_repo, "frontend/node_modules/x/date.factory.holdout.test.js")  # pruned folder: never walked
    before = _files(mini_repo)

    _remove_holdout_byproducts(mini_repo, [f"{common}/date.factory.holdout.test.js"])

    gone = before - _files(mini_repo)
    assert gone == {f"{common}/date.factory.holdout.test.js", f"{common}/__snapshots__/date.factory.holdout.test.js.snap"}


def test_python_holdout_byproducts_are_still_removed(mini_repo):
    from factory.orchestrator import _remove_holdout_byproducts
    _write(mini_repo, "tests/__pycache__/test_calc_factory_holdout.cpython-312-pytest-8.3.4.pyc")
    _write(mini_repo, "tests/__pycache__/test_calc.cpython-312-pytest-8.3.4.pyc")
    _remove_holdout_byproducts(mini_repo, ["tests/test_calc_factory_holdout.py"])
    files = _files(mini_repo)
    assert "tests/__pycache__/test_calc_factory_holdout.cpython-312-pytest-8.3.4.pyc" not in files
    assert "tests/__pycache__/test_calc.cpython-312-pytest-8.3.4.pyc" in files
    assert {"calc.py", "tests/test_calc.py"} <= files


def test_holdout_byproduct_cleanup_never_deletes_a_tracked_file(mini_repo):
    from factory.orchestrator import _remove_holdout_byproducts
    _write(mini_repo, "docs/calc.factory.holdout.md")  # odd, but committed: not a by-product
    _git(mini_repo, "add", "-A")
    _git(mini_repo, "commit", "--no-verify", "-m", "doc")
    _write(mini_repo, "build/calc.factory.holdout.class")
    _remove_holdout_byproducts(mini_repo, ["tests/calc.factory.holdout_test.py", "tests/no_marker_test.py"])
    files = _files(mini_repo)
    assert "docs/calc.factory.holdout.md" in files and "build/calc.factory.holdout.class" not in files


def test_holdout_without_marker_deletes_nothing(mini_repo):
    from factory.orchestrator import _remove_holdout_byproducts
    _write(mini_repo, "calc_extra.py")
    before = _files(mini_repo)
    _remove_holdout_byproducts(mini_repo, ["tests/calc_test.py"])
    assert _files(mini_repo) == before


def test_holdout_without_own_ids_is_dropped(mini_repo, tmp_path):
    no_tests = "import calc\n"  # collects, but adds no test id the visible run lacks
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED], writer=writer_reply(MUL_TEST, holdout=no_tests)),
                  FakeCoder([add_mul]))
    assert out.status == "done"
    [ev] = [e for e in events(fc) if e["kind"] == "holdout_dropped"]
    assert ev["files"] == [HOLDOUT_REL] and ev["reason"]
    assert "holdout_check" not in kinds(fc)
    assert (out.holdout_passed, out.holdout_total) == (0, 0)
    assert not (fc.repo / HOLDOUT_REL).exists()
    assert not (fc.run_dir / "holdout" / "f1").exists()


def test_holdout_compile_crash_without_symbols_has_fallback_text(mini_repo, tmp_path):
    vague = (
        "import calc\n\n"
        "if not hasattr(calc, 'square'):\n"
        "    raise ImportError('not there yet')\n\n\n"
        "def test_square():\n    assert calc.square(3) == 9\n"
    )
    coder = FakeCoder([add_mul, add_mul_square])
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED], writer=writer_reply(MUL_TEST, holdout=vague)),
                  coder, profile=compiled_profile())
    assert out.status == "done"
    assert (coder.feedbacks[1] or "").startswith("## Hidden checks: hidden checks do not compile\n")


def _before_drop(repo, rel):
    """A factory test file as it was before a partial feature dropped it (or as it is now)."""
    import subprocess
    msg = subprocess.run(["git", "-C", str(repo), "log", "-1", "--format=%s"], capture_output=True, text=True).stdout
    rev = "HEAD~1" if "drop unfinished tests" in msg else "HEAD"
    return subprocess.run(["git", "-C", str(repo), "show", f"{rev}:{rel}"], capture_output=True, text=True,
                          check=True).stdout


# --- Fixed contract, the Coder's read-only tests, the Reviewer's test status --------------------


CONTRACT_REQUEST = REQUEST + "\n## Acceptance criteria\n- mul\n\n## Fixed contract (use these names exactly)\n" \
    "- calc.mul(a, b) -> number\n- file: calc.py\n\n## Overall problem\nmath\n"


def test_contract_comes_from_the_feature_not_the_planner(mini_repo, tmp_path):
    plan = dict(PLAN, contract=["multiply(x, y)"])  # a model that "improves" the contract is ignored
    llm = FakeLLM({"planner": [json.dumps(plan)], "test_writer": writer_reply(MUL_TEST), "reviewer": [APPROVED]})
    coder = FakeCoder([add_mul])
    fc = make_fc(mini_repo, tmp_path, llm, coder)
    out = feature(fc, request=CONTRACT_REQUEST)
    assert out.status == "done"
    contract = ["calc.mul(a, b) -> number", "file: calc.py"]
    saved = json.loads((fc.run_dir / "plans" / "f1.json").read_text(encoding="utf-8"))
    assert saved["contract"] == contract
    assert coder.plans[0].contract == contract
    heading = "Fixed contract (use these names exactly):\n- calc.mul(a, b) -> number\n- file: calc.py"
    for agent in ("test_writer", "reviewer"):
        [prompt] = [text for a, text in llm.prompts if a == agent]
        assert heading in prompt, agent
        assert "multiply(x, y)" not in prompt


def test_no_contract_renders_none(mini_repo, tmp_path):
    llm = make_llm([APPROVED])
    coder = FakeCoder([add_mul])
    run(mini_repo, tmp_path, llm, coder)
    assert coder.plans[0].contract == []
    [prompt] = [text for a, text in llm.prompts if a == "test_writer"]
    assert "Fixed contract (use these names exactly):\n(none)" in prompt


def test_coder_reads_the_visible_tests_never_the_holdout(mini_repo, tmp_path):
    seen: list[bool] = []

    def check_then(edit):
        def run_edit(repo):
            seen.append((repo / HOLDOUT_REL).exists())
            edit(repo)

        return run_edit

    coder = FakeCoder([check_then(abs_mul), check_then(add_mul)])
    coder.read_files = [tmp_path / "RULES.md"]
    coder.test_files = [tmp_path / "stale_from_an_earlier_feature.py"]
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED], writer=writer_reply(MUL_TEST, holdout=HOLDOUT)), coder)
    assert out.status == "done" and out.loops == 2
    assert seen == [False, False]
    assert len(coder.test_files_seen) == 2
    for files in coder.test_files_seen:
        assert [p.relative_to(fc.repo).as_posix() for p in files] == ["tests/test_factory_mul.py"]
    assert coder.read_files == [tmp_path / "RULES.md"]  # the rules files are untouched


def test_coder_tests_helper_drops_holdout_names(tmp_path):
    from factory.orchestrator import _coder_tests

    visible = tmp_path / "tests" / "test_factory_a.py"
    odd = tmp_path / "tests" / "test_factory_holdout_b.py"  # named like a hold-out: never shown
    listed = tmp_path / "tests" / "test_factory_c.py"
    gone = tmp_path / "tests" / "test_factory_gone.py"
    for p in (visible, odd, listed):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x\n", encoding="utf-8")
    assert _coder_tests(tmp_path, [visible, odd, listed, gone], ["tests/test_factory_c.py"]) == [visible]


def test_no_valid_tests_gives_the_coder_no_test_files(mini_repo, tmp_path):
    bad = "def test_mul(:\n"
    coder = FakeCoder([add_mul])
    coder.test_files = [tmp_path / "stale.py"]
    run(mini_repo, tmp_path, make_llm([APPROVED], writer=writer_reply(bad, bad, bad)), coder)
    assert coder.test_files_seen == [[]]


def test_reviewer_hears_the_test_status(mini_repo, tmp_path):
    llm = make_llm([APPROVED], writer=writer_reply(MUL_TEST, holdout=HOLDOUT))
    out, fc = run(mini_repo, tmp_path, llm, FakeCoder([add_mul]))
    assert out.status == "done"
    [prompt] = [text for a, text in llm.prompts if a == "reviewer"]
    assert "All new tests for this feature pass (1 visible, 1 hidden), and the existing test suite is green." in prompt


# --- plans never hand test files to the Coder ----------------------------------


def _plan(*task_files: list[str]):
    from factory.schemas import Plan
    return Plan(summary="s", acceptance_criteria=["a"], test_plan=[], assumptions=[],
                tasks=[{"id": f"t{i}", "description": "d", "files": files} for i, files in enumerate(task_files, 1)])


def test_drop_test_files_removes_test_only_tasks_and_test_paths():
    from factory.orchestrator import drop_test_files
    plan = _plan(["calc.py"], ["tests/test_mul.py"], ["util.py", "tests/test_util.py", "conftest.py"])
    assert drop_test_files(plan, PY) == ["tests/test_mul.py", "tests/test_util.py", "conftest.py"]
    assert [(t.id, t.files) for t in plan.tasks] == [("t1", ["calc.py"]), ("t3", ["util.py"])]


def test_drop_test_files_leaves_a_plan_without_test_files_alone():
    from factory.orchestrator import drop_test_files
    plan = _plan(["calc.py"], ["util.py"])
    assert drop_test_files(plan, PY) == []
    assert [(t.id, t.files) for t in plan.tasks] == [("t1", ["calc.py"]), ("t2", ["util.py"])]


def test_drop_test_files_keeps_the_tasks_when_all_are_about_tests():
    from factory.orchestrator import drop_test_files
    plan = _plan(["tests/test_mul.py"])
    assert drop_test_files(plan, PY) == ["tests/test_mul.py"]
    assert [(t.id, t.files) for t in plan.tasks] == [("t1", [])]


def test_a_planned_test_task_never_reaches_the_coder(mini_repo, tmp_path):
    # Run 20261211-202901: the planner added "create a test file" as task t2, the Coder wrote it,
    # and the protected-file check reverted every loop, the correct change included.
    plan = {**PLAN, "tasks": [*PLAN["tasks"],
                              {"id": "t2", "description": "add a test for mul", "files": ["tests/test_mul_extra.py"]}]}
    llm = FakeLLM({"planner": [json.dumps(plan)], "test_writer": writer_reply(MUL_TEST), "reviewer": [APPROVED]})
    coder = FakeCoder([add_mul])  # one edit: a second Coder call would raise
    out, fc = run(mini_repo, tmp_path, llm, coder)
    assert out.status == "done"
    assert out.loops == 1
    [dropped] = [e for e in events(fc) if e["kind"] == "plan_test_files_dropped"]
    assert dropped["files"] == ["tests/test_mul_extra.py"]
    assert dropped["tasks"] == ["t1"]
    saved = json.loads((fc.run_dir / "plans" / "f1.json").read_text(encoding="utf-8"))
    assert [t["id"] for t in saved["tasks"]] == ["t1"]


def test_the_test_writer_sees_the_files_the_plan_changes(mini_repo, tmp_path):
    llm = make_llm([APPROVED])
    out, _fc = run(mini_repo, tmp_path, llm, FakeCoder([add_mul]))
    assert out.status == "done"
    [prompt] = [text for a, text in llm.prompts if a == "test_writer"]
    calc = (mini_repo / "calc.py").read_text(encoding="utf-8")
    assert f"File: calc.py\n```\n{calc}\n```" in prompt


# --- the fix loop's check of old tests that only the change breaks ----------------------

ABS_PROBLEM = "add should return the absolute value of the sum.\n\nadd(-1, -2) must now return 3.\n"
ABS_REQUEST = "# Feature f1: Absolute sum\n\nadd returns the absolute value of the sum\n"
ABS_TEST = "from calc import add\n\n\ndef test_add_abs():\n    assert add(-1, -2) == 3\n"
add_abs = write("calc.py", "def add(a, b): return abs(a + b)\n")
add_broken = write("calc.py", "def add(a, b): return abs(a + b) + (a > 0)\n")  # new test passes; test_add breaks
OLD_NEGATIVE = "tests.test_calc::test_add_negative"


def reassess_reply(tests=(OLD_NEGATIVE,), kind="modifies", evidence="add(-1, -2) must now return 3") -> str:
    return json.dumps({"kind": kind, "reason": "test_add_negative asserts the old signed sum",
                       "superseded_tests": list(tests), "evidence": evidence if kind == "modifies" else ""})


def abs_run(mini_repo, tmp_path, coder, impact_replies, **settings_kw):
    llm = make_llm([APPROVED], writer=writer_reply(ABS_TEST))
    llm.replies["change_impact"] = list(impact_replies)
    settings = settings_for(mini_repo, tmp_path, **settings_kw)
    fc = make_fc(mini_repo, tmp_path, llm, coder, settings=settings)
    (fc.run_dir / "problem.md").write_text(ABS_PROBLEM, encoding="utf-8")
    return feature(fc, request=ABS_REQUEST), fc, llm


def test_an_old_test_the_change_replaces_is_retired_in_the_loop(mini_repo, tmp_path):
    # run 20261211-215348: every new test passed, only an old test of the old behaviour failed, 10 loops reverted
    out, fc, llm = abs_run(mini_repo, tmp_path, FakeCoder([add_abs]), [reassess_reply()])
    assert out.status == "done" and out.loops == 1
    text = (fc.repo / "tests" / "test_calc.py").read_text(encoding="utf-8")
    assert "test_add_negative" not in text and "def test_add():" in text
    assert "factory: f1 retire tests the change replaces" in subjects(fc.repo)
    retired = [e for e in events(fc) if e["kind"] == "tests_superseded"]
    assert retired and retired[0]["tests"] == [OLD_NEGATIVE] and retired[0]["stage"] == "fix_loop"
    prompt = next(p for a, p in llm.prompts if a == "change_impact")
    assert "assert add(-1, -2) == -3" in prompt  # the test's code, not only its name
    assert "add(-1, -2) must now return 3" in prompt  # the problem statement, from the run folder
    assert "revert" not in kinds(fc)


def test_the_model_keeping_the_test_reverts_as_before_and_is_asked_once(mini_repo, tmp_path):
    out, fc, llm = abs_run(mini_repo, tmp_path, FakeCoder([add_abs, add_abs]), [reassess_reply(kind="additive")],
                           fix_loop_cap=2)
    assert out.status == "failed"
    assert [a for _, a in llm.calls].count("change_impact") == 1
    assert "test_add_negative" in (fc.repo / "tests" / "test_calc.py").read_text(encoding="utf-8")
    assert [e["reason"] for e in events(fc) if e["kind"] == "revert"] == ["regression", "regression"]


def test_no_quote_of_the_change_retires_nothing(mini_repo, tmp_path):
    out, fc, _ = abs_run(mini_repo, tmp_path, FakeCoder([add_abs]), [reassess_reply(evidence="add is now abs")],
                         fix_loop_cap=1)
    assert out.status == "failed" and "tests_superseded" not in kinds(fc)
    assert [e["verdict"] for e in events(fc) if e["kind"] == "tests_reassessed"] == ["kept"]


def test_a_retired_test_does_not_hide_another_broken_one(mini_repo, tmp_path):
    # the model may only retire what it was shown and named: test_add still fails, so the change is reverted
    out, fc, _ = abs_run(mini_repo, tmp_path, FakeCoder([add_broken]), [reassess_reply()], fix_loop_cap=1)
    assert out.status == "failed"
    assert [e["reason"] for e in events(fc) if e["kind"] == "revert"] == ["regression"]
    asked = next(e["asked"] for e in events(fc) if e["kind"] == "tests_reassessed")
    assert sorted(asked) == ["tests.test_calc::test_add", OLD_NEGATIVE]


def test_the_in_loop_check_can_be_turned_off(mini_repo, tmp_path):
    out, _, llm = abs_run(mini_repo, tmp_path, FakeCoder([add_abs]), [], fix_loop_cap=1, supersede_in_loop=False)
    assert out.status == "failed" and ("planner", "change_impact") not in llm.calls


# --- a green loop must also build -----------------------------------------------------------

BUILD_OK = [sys.executable, "-c", "import sys; sys.exit('BROKEN' in open('calc.py').read())"]
add_mul_broken_build = write("calc.py", ADD_MUL + "# BROKEN\n")  # the tests pass; the build does not


def test_a_green_loop_whose_build_fails_is_reverted_with_the_build_output(mini_repo, tmp_path):
    # run 20261211-222201: the code imported packages that were not installed; the tests (reading files as text)
    # passed and only the end-of-run build failed
    coder = FakeCoder([add_mul_broken_build, add_mul])
    profile = PY.model_copy(update={"build_cmds": [BUILD_OK]})
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED]), coder, profile=profile)
    assert out.status == "done" and out.loops == 2
    reverts = [e for e in events(fc) if e["kind"] == "revert"]
    assert [e["reason"] for e in reverts] == ["build"]
    assert "excerpt" in reverts[0]  # the error the Coder saw is in the log (run 20261212-001927 kept only a trace)
    assert "## Build: the build fails" in (coder.feedbacks[1] or "")
    assert "BROKEN" not in (fc.repo / "calc.py").read_text(encoding="utf-8")


def test_the_loop_build_can_be_turned_off(mini_repo, tmp_path):
    coder = FakeCoder([add_mul_broken_build])
    profile = PY.model_copy(update={"build_cmds": [BUILD_OK]})
    settings = settings_for(mini_repo, tmp_path, build_in_loop=False)
    out, fc = run(mini_repo, tmp_path, make_llm([APPROVED]), coder, profile=profile, settings=settings)
    assert out.status == "done" and "revert" not in kinds(fc)


# --- structured feedback (factory/feedback.py) ----------------------------------------------

wrong_mul_broken_build = write("calc.py", ADD + "def mul(a, b): return a + b\n# BROKEN\n")


def test_a_build_failure_also_reports_the_tests_that_still_fail(mini_repo, tmp_path):
    # run 20261212-001927: the build failed and 4 new tests failed; the Coder heard only of the build
    coder = FakeCoder([wrong_mul_broken_build, add_mul])
    profile = PY.model_copy(update={"build_cmds": [BUILD_OK]})
    out, _ = run(mini_repo, tmp_path, make_llm([APPROVED]), coder, profile=profile)
    assert out.status == "done" and out.loops == 2
    fb = coder.feedbacks[1] or ""
    assert "## Build: the build fails" in fb
    assert "## Tests: 1 of the 1 target test(s) fail" in fb and "test_mul" in fb and "assert 5 == 6" in fb


def test_the_same_problem_twice_in_a_row_gets_a_repeat_note(mini_repo, tmp_path):
    coder = FakeCoder([add_mul_broken_build, add_mul_broken_build, add_mul])
    profile = PY.model_copy(update={"build_cmds": [BUILD_OK]})
    out, _ = run(mini_repo, tmp_path, make_llm([APPROVED]), coder, profile=profile)
    assert out.status == "done" and out.loops == 3
    assert not (coder.feedbacks[1] or "").startswith("This is loop")
    assert (coder.feedbacks[2] or "").startswith("This is loop 2 in a row that ends with the same problem (build)")


def test_the_feedback_sent_to_the_coder_is_logged(mini_repo, tmp_path):
    coder = FakeCoder([add_mul_broken_build, add_mul])
    profile = PY.model_copy(update={"build_cmds": [BUILD_OK]})
    _, fc = run(mini_repo, tmp_path, make_llm([APPROVED]), coder, profile=profile)
    [sent] = [e for e in events(fc) if e["kind"] == "feedback"]
    assert sent["to"] == "coder" and sent["loop"] == 2 and sent["gates"] == ["build"] and sent["repeat"] == 1
    assert sent["text"] == coder.feedbacks[1]


def test_not_collected_tests_are_told_which_files_did_not_run_and_the_command():
    # run 20261212-001927: the Test Writer was told only "All tests passed" when its files never ran
    from factory.orchestrator import _not_collected_feedback
    from factory.verifier import TestResult
    profile = PY.model_copy(update={"test_cmd": ["node", "--test", "server/test", "client/test/a.test.js"],
                                    "test_dirs": ["server/test"], "test_globs": ["*.test.js"]})
    text = _not_collected_feedback(TestResult(passed={"old"}, failed=set(), crashed=False, output="ok"),
                                   ["client/test/factory_pie.test.js"], profile)
    assert text.startswith("## Tests not run: the test command ran none of your new tests")
    assert "- client/test/factory_pie.test.js" in text
    assert "`node --test server/test client/test/a.test.js`" in text and "server/test, *.test.js" in text


def test_wrong_reason_feedback_names_the_rule_that_judged_each_test():
    from factory.orchestrator import _wrong_reason_feedback
    profile = PY.model_copy(update={"wrong_reason": ["SyntaxError"], "right_reason": ["AssertionError"]})
    text = _wrong_reason_feedback({"t1": "SyntaxError: bad", "t2": "TypeError: x is null"}, profile)
    assert "t1: SyntaxError: bad (judged broken because it matches the broken-test pattern 'SyntaxError')" in text
    assert "t2: TypeError: x is null (judged broken because it matches none of the expected failures" in text
