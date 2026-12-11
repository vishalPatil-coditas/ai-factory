"""Traceability ledger (criterion -> tests -> commit -> gates) and the PR description built on it."""

import json

from factory import runner
from factory.schemas import Feature
from factory.ledger import (
    FALLBACK_LABEL, MODEL_LABEL, ac_tag, build_ledger, criteria_for, match_tests, pr_body, render_gates, render_ledger,
)
from factory.state import FeatureState, RunState
from factory.workspace import commit_all, head
from tests.fakes import FakeLLM
from tests.test_run_problem import (  # noqa: F401  (fixtures)
    ScriptedFeatures, done, events_of, go, make_hooks, problem, settings,
)

SUMMARY = "This adds multiplication to the calculator. Both visible tests pass and the reviewer approved it."


def junit(*cases) -> str:
    body = "".join(f'<testcase classname="{c}" name="{n}">' + ("" if ok else '<failure message="x"/>') + "</testcase>"
                   for c, n, ok in cases)
    return f'<?xml version="1.0"?><testsuites><testsuite name="pytest">{body}</testsuite></testsuites>'


def make_run(tmp_path, mini_repo):
    run_dir = tmp_path / "run"
    (run_dir / "plans").mkdir(parents=True)
    (run_dir / "junit" / "f1").mkdir(parents=True)
    import shutil
    shutil.copytree(mini_repo, run_dir / "repo")
    repo = run_dir / "repo"
    start = head(repo)
    (repo / "calc.py").write_text("def add(a, b): return a + b\ndef mul(a, b): return a * b\n", encoding="utf-8")
    commit_all(repo, "factory: f1/1 tests: Multiply")
    end = commit_all(repo, "factory: f1/1 done: Multiply")
    (run_dir / "features.json").write_text(json.dumps({
        "summary": "calc", "questions": [], "assumptions": [],
        "features": [{"id": "f1", "title": "Multiply", "description": "Add mul(a, b) to calc.py",
                      "acceptance_criteria": ["mul returns the product of two numbers",
                                              "mul of a negative number is negative"]}]}), encoding="utf-8")
    (run_dir / "plans" / "f1.json").write_text(json.dumps({
        "summary": "Add a mul function", "acceptance_criteria": [
            "`mul` returns the product of two numbers.", "mul of a negative number is negative",
            "mul is importable from calc"], "tasks": [],
        "test_plan": [], "assumptions": []}), encoding="utf-8")
    (run_dir / "junit" / "f1" / "baseline.xml").write_text(junit(("tests.test_calc", "test_add", True)))
    (run_dir / "junit" / "f1" / "holdout-1.xml").write_text(junit(
        ("tests.test_calc", "test_add", True), ("tests.test_factory_mul", "test_mul_product", True),
        ("tests.test_factory_holdout_mul", "test_negative_mul", False), ("tests.test_factory_mul", "test_zz", True)))
    state = RunState(run_id="r1", problem_path="p", repo_source="s", pristine="x", url=None, ref=None,
                     features=[FeatureState(id="f1", title="Multiply", status="done", start_sha=start, end_sha=end,
                                            holdout_passed=0, holdout_total=1, reviewer_approved=True)],
                     superseded=[{"name": "cr-1", "tests": ["tests.test_calc::test_old"], "sha": "abc", "feature": "f1"}])
    events = [
        {"kind": "tests_written", "feature": "f1", "attempt": 2, "collected": True, "files": [], "holdout": []},
        {"kind": "standards_found", "feature": "f1", "hits": ["a.py:1 (x)"]},
        {"kind": "security_skipped", "feature": "f1", "tool": "semgrep", "reason": "semgrep is not installed"},
        {"kind": "review", "feature": "f1", "approved": True},
        {"kind": "build_check", "status": "passed", "cmd": ["python", "-m", "compileall"]},
    ]
    return run_dir, state, events, end


def test_tests_go_to_the_criterion_sharing_most_words():
    rows, unmatched = match_tests(["mul returns the product", "negative numbers stay negative"],
                                  [("t::test_mul_product", True), ("t::test_negative_numbers", False), ("t::test_zz", True)])
    assert rows[0].tests == [("t::test_mul_product", True)] and rows[1].tests == [("t::test_negative_numbers", False)]
    assert unmatched == [("t::test_zz", True)]


def test_ledger_maps_requirement_criteria_tests_commit_and_gates(tmp_path, mini_repo):
    run_dir, state, events, end = make_run(tmp_path, mini_repo)
    [f] = build_ledger(run_dir, state, events)
    assert f.requirement == "Add mul(a, b) to calc.py" and f.end_sha == end and len(f.commits) == 2
    # the plan's criteria in its order (the AC numbers); the Manager's reworded copy is not listed twice
    assert [r.criterion for r in f.rows] == ["`mul` returns the product of two numbers.",
                                             "mul of a negative number is negative", "mul is importable from calc"]
    assert f.rows[0].tests == [("tests.test_factory_mul::test_mul_product", True)]
    assert f.rows[1].tests == [("tests.test_factory_holdout_mul::test_negative_mul", False)]
    assert f.unmatched == [("tests.test_factory_mul::test_zz", True)]
    assert f.gates == {"right-reason": "pass (after 1 repair(s))", "hold-out": "0/1", "secrets": "clean",
                       "standards": "1 fixed", "security": "skipped: semgrep", "reviewer": "approved"}
    text = render_ledger([f])
    assert "### f1: Multiply (done)" in text and f"Commit: {end[:10]}" in text
    assert "| AC1. `mul` returns the product of two numbers. | `tests.test_factory_mul::test_mul_product` (pass) |" in text
    assert "(FAIL)" in text and "`tests.test_calc::test_old`" in text
    gates = render_gates([f], events)
    assert "| f1 | done | pass (after 1 repair(s)) | 0/1 | clean | 1 fixed | skipped: semgrep | approved |" in gates
    assert "Build: passed (python -m compileall)" in gates


def test_pr_body_has_the_model_summary_ledger_and_gates(tmp_path, mini_repo):
    run_dir, state, events, _ = make_run(tmp_path, mini_repo)
    llm = FakeLLM({"pr_summary": [SUMMARY]})
    body = pr_body(run_dir, state, events, "# Run report: r1\n\nVerdict: full_green\n", "full_green", llm)
    assert body.startswith("## What changed and why\n\n" + MODEL_LABEL + "\n\n" + SUMMARY)
    assert body.index("## Traceability ledger") < body.index("## Gate results") < body.index("# Run report: r1")
    assert "| f1 | done |" in body and llm.calls == [("cheap", "pr_summary")]
    prompt = llm.prompts[0][1]
    assert "Add a mul function" in prompt and "## Traceability ledger" in prompt and "Do not invent" in prompt


def test_pr_body_falls_back_when_the_model_fails_or_says_nothing(tmp_path, mini_repo):
    run_dir, state, events, _ = make_run(tmp_path, mini_repo)
    for llm in (FakeLLM({}), FakeLLM({"pr_summary": ["   "]}), None):
        body = pr_body(run_dir, state, events, "# Run report: r1\n", "full_green", llm)
        assert body.startswith("## What changed and why\n\n" + FALLBACK_LABEL)
        assert "built 1 of 1 feature(s): Multiply (done)" in body and "It added 3 test(s), 2 of them passing" in body
        assert "1 earlier test(s) were retired" in body and "## Traceability ledger" in body and "## Gate results" in body


def test_pr_body_stays_under_the_limit_and_says_what_it_cut(tmp_path, mini_repo):
    run_dir, state, events, _ = make_run(tmp_path, mini_repo)
    many = [FeatureState(id=f"f{i}", title=f"Feature {i} " + "x" * 40, status="done") for i in range(2, 400)]
    state.features += many
    body = pr_body(run_dir, state, events, "R" * 100_000, "partial", None, limit=20_000)
    assert len(body) <= 20_000
    assert "(ledger truncated:" in body and "(report truncated" in body and "## Gate results" in body


def test_report_has_the_ledger_and_the_pr_gets_summary_ledger_gates(mini_repo, settings, problem, monkeypatch):
    captured = {}
    settings.push = True
    monkeypatch.setattr(runner, "_ship_skip_reason", lambda s: None)
    hooks = make_hooks(ScriptedFeatures({"f1": [done()]}), ship=lambda inp: captured.setdefault("body", inp.body))
    from factory.ledger import FALLBACK_LABEL as fallback
    out = go(problem, mini_repo, settings, hooks, n=1)  # the FakeLLM has no pr_summary reply: the fallback is used
    report = out.paths.report.read_text(encoding="utf-8")
    assert "## Traceability ledger" in report and "## Gate results" in report and "## What changed" not in report
    body = captured["body"]
    assert body.startswith("## What changed and why\n\n" + fallback)
    assert "## Traceability ledger" in body and "## Gate results" in body and "# Run report: r1" in body
    assert events_of(out, "pr_summary")[-1]["source"] == "fallback"


def test_ac_tags_are_read_from_every_naming_style():
    assert ac_tag("tests/factory_ship.test.ts ship::ship AC2: free from 5000") == 2
    assert ac_tag("tests.test_factory_ship::test_ac3_express_costs_more[4999]") == 3
    assert ac_tag("com.shop.FactoryShipTest::ac12FreeShipping") == 12
    assert ac_tag("shop::TestAC4FreeShipping") == 4
    assert ac_tag("shop::TestAc5_free") == 5
    assert ac_tag("tests.test_calc::test_tac2_backup") is None  # "ac" inside a word is not a tag
    assert ac_tag("tests.test_calc::test_add") is None


def test_tagged_tests_go_to_their_criterion_whatever_their_words():
    rows, unmatched = match_tests(
        ["`ship(2000)` returns `499`", "`ship(0)` returns `0`", "a negative subtotal throws"],
        [("t::AC2: free for zero subtotal", True), ("t::test_ac1_standard_price", True),
         ("t::AC9: no such criterion throws", False), ("t::negative subtotal throws", True), ("t::zz", True)])
    assert rows[0].tests == [("t::test_ac1_standard_price", True)]
    assert rows[1].tests == [("t::AC2: free for zero subtotal", True)]
    # an out-of-range tag and an untagged test fall back to shared words
    assert rows[2].tests == [("t::AC9: no such criterion throws", False), ("t::negative subtotal throws", True)]
    assert unmatched == [("t::zz", True)]


def test_a_criterion_the_plan_dropped_is_listed_and_marked():
    spec = Feature(id="f1", title="t", description="d", acceptance_criteria=["`a` works.", "b is checked"])
    assert criteria_for(spec, {"acceptance_criteria": ["a works", "c holds"]}) == [
        "a works", "c holds", "b is checked (not in the plan)"]
    assert criteria_for(spec, {}) == ["`a` works.", "b is checked"]


def test_tests_the_fix_loop_retired_are_listed_under_their_feature(tmp_path, mini_repo):
    # run 20261211-221218: AC2 was retired in the fix loop but the PR listed only AC1
    run_dir, state, events, _ = make_run(tmp_path, mini_repo)
    events = [*events, {"kind": "tests_superseded", "feature": "f1", "name": "f1", "stage": "fix_loop",
                        "tests": ["test::AC2: each navItem has correct navigation path"]}]
    [f] = build_ledger(run_dir, state, events)
    assert "test::AC2: each navItem has correct navigation path" in f.retired
