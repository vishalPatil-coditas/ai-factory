"""Change requests that land mid-run: queued as files, planned by the Manager between features, built as extra features."""

import json

import pytest

from factory import runner
from factory.changes import (
    change_problem, list_changes, next_number, pending_changes, planned_changes, renumber, submit_change,
)
from factory.schemas import ManagerPlan
from factory.state import load_state
from tests.fakes import FakeCoder, FakeLLM
from tests.test_run_problem import (  # noqa: F401  (fixtures)
    ScriptedFeatures, done, events_of, failed, make_hooks, manager_json, problem, raising, settings,
)


def change_json(titles: list[str]) -> str:
    """The Manager's plan for a change; it numbers from f1 like any plan, the run renumbers it."""
    return json.dumps({
        "summary": "Add the change",
        "features": [{"id": f"f{i}", "title": t, "description": f"do {t}", "acceptance_criteria": [f"{t} works"],
                      "depends_on": ["f1"] if i == 2 else []} for i, t in enumerate(titles, 1)],
        "questions": [{"id": "q1", "question": "Round?", "default_assumption": "half up", "blocking": True}],
        "assumptions": [],
    })


def run(problem, source, settings, feats, replies, run_id="r1"):
    llm = FakeLLM({"manager": replies})
    out = runner.run_problem(problem, str(source), settings, llm=llm, coder=FakeCoder([]), run_id=run_id,
                             start_reporter=False, hooks=make_hooks(feats))
    return out, llm


def submit_then(behave, text="Add a 10% discount code."):
    def wrapped(fc, request, feedback):
        submit_change(fc.run_dir, text)
        return behave(fc, request, feedback)
    return wrapped


# ---- the queue ----

def test_submit_queues_a_file_and_rejects_empty(tmp_path):
    a = submit_change(tmp_path, "  Add discounts.\nDetails here.  ")
    b = submit_change(tmp_path, "Second change")
    assert a != b and (tmp_path / "changes" / f"{a}.md").read_text(encoding="utf-8") == "Add discounts.\nDetails here.\n"
    assert [p.stem for p in pending_changes(tmp_path)] == [a, b]
    assert [c["state"] for c in list_changes(tmp_path)] == ["waiting", "waiting"]
    assert list_changes(tmp_path)[0]["first_line"] == "Add discounts."
    with pytest.raises(ValueError, match="empty"):
        submit_change(tmp_path, "   ")


def test_renumber_follows_the_existing_ids_and_keeps_known_dependencies():
    plan = ManagerPlan.model_validate_json(change_json(["Discount", "Coupon list"]))
    out = renumber(plan, next_number(["f1", "f2", "f3"]), ["f1", "f2", "f3"])
    assert [f.id for f in out.features] == ["f4", "f5"]
    # the change's own f1 became f4; an id that names nothing is dropped
    assert out.features[1].depends_on == ["f4"]
    text = change_problem("Build a shop.", "Add discounts.", [("f1", "Cart", "done")])
    assert "- f1: Cart (done)" in text and text.rstrip().endswith("Add discounts.")


# ---- in the run ----

def test_change_during_a_feature_is_built_after_the_planned_ones(mini_repo, settings, problem):
    feats = ScriptedFeatures({"f1": [submit_then(done())], "f2": [done()], "f3": [done()], "f4": [done()]})
    out, llm = run(problem, mini_repo, settings, feats, [manager_json(2), change_json(["Discount", "Coupon list"])])

    assert [c["id"] for c in feats.calls] == ["f1", "f2", "f3", "f4"]
    assert out.verdict == "full_green" and [f.id for f in out.features] == ["f1", "f2", "f3", "f4"]
    assert feats.calls[2]["total"] == 4
    # the Manager saw the original problem, what is planned, and the change
    prompt = llm.prompts[1][1]
    assert "Build a small shop" in prompt and "f1: Feature 1 (done)" in prompt and "Add a 10% discount code." in prompt
    # the change's own plan feeds its features' requests; its question is assumed, never asked
    assert "# Feature f3: Discount" in feats.calls[2]["request"] and "Add the change" in feats.calls[2]["request"]
    assert "A (assumed): half up" in feats.calls[2]["request"]
    planned = events_of(out, "change_request_planned")
    assert [f["id"] for f in planned[0]["features"]] == ["f3", "f4"]
    assert [c["state"] for c in list_changes(out.paths.run_dir)] == ["planned"]
    report = out.paths.report.read_text(encoding="utf-8")
    assert "## Change requests" in report and "added f3 Discount, f4 Coupon list" in report


def test_change_during_the_last_feature_is_still_built(mini_repo, settings, problem):
    feats = ScriptedFeatures({"f1": [submit_then(done())], "f2": [done()]})
    out, _ = run(problem, mini_repo, settings, feats, [manager_json(1), change_json(["Discount"])])
    assert [c["id"] for c in feats.calls] == ["f1", "f2"] and out.verdict == "full_green"


def test_manager_failure_marks_the_change_failed_and_the_run_goes_on(mini_repo, settings, problem):
    feats = ScriptedFeatures({"f1": [submit_then(done())], "f2": [done()]})
    out, _ = run(problem, mini_repo, settings, feats, [manager_json(2), "not json", "not json", "not json"])
    assert [c["id"] for c in feats.calls] == ["f1", "f2"] and out.verdict == "full_green"
    assert [c["state"] for c in list_changes(out.paths.run_dir)] == ["failed"]
    assert events_of(out, "change_request_failed")
    assert "FAILED to plan" in out.paths.report.read_text(encoding="utf-8")


def test_no_change_no_section(mini_repo, settings, problem):
    out, _ = run(problem, mini_repo, settings, ScriptedFeatures({"f1": [done()], "f2": [done()]}), [manager_json(2)])
    assert "## Change requests" not in out.paths.report.read_text(encoding="utf-8")


def test_resume_keeps_planned_changes_and_plans_new_ones(mini_repo, settings, problem):
    settings.retry_failed_features = False
    first = ScriptedFeatures({"f1": [submit_then(done())], "f2": [done()],
                              "f3": [raising(KeyboardInterrupt(), checkpoint=False)]})
    with pytest.raises(KeyboardInterrupt):
        run(problem, mini_repo, settings, first, [manager_json(2), change_json(["Discount"])])
    run_dir = settings.runs_root / "r1"
    assert [f.status for f in load_state(run_dir).features] == ["done", "done", "running"]
    submit_change(run_dir, "Also export orders as CSV.")  # sent while the run was stopped

    second = ScriptedFeatures({"f3": [done()], "f4": [done()]})
    out = runner.resume_run("r1", settings, llm=FakeLLM({"manager": [change_json(["CSV export"])]}),
                            coder=FakeCoder([]), start_reporter=False, hooks=make_hooks(second))
    assert [c["id"] for c in second.calls] == ["f3", "f4"]
    assert "# Feature f3: Discount" in second.calls[0]["request"]  # rebuilt from the saved change plan
    assert "# Feature f4: CSV export" in second.calls[1]["request"]
    assert out.verdict == "full_green" and len(planned_changes(run_dir)) == 2


def test_failed_change_feature_gets_the_retry_pass(mini_repo, settings, problem):
    feats = ScriptedFeatures({"f1": [submit_then(done())], "f2": [failed("edge"), done()]})
    out, _ = run(problem, mini_repo, settings, feats, [manager_json(1), change_json(["Discount"])])
    assert [c["id"] for c in feats.calls] == ["f1", "f2", "f2"] and out.verdict == "full_green"


# ---- stop_at: the run winds up at a clock time ----

def test_stop_at_sooner_than_the_budget_sets_the_deadline(mini_repo, settings, problem, monkeypatch):
    monkeypatch.setattr(runner, "seconds_until_stop", lambda stop_at: 300.0)
    settings.stop_at = "16:25"
    feats = ScriptedFeatures({"f1": [done()]})
    out, _ = run(problem, mini_repo, settings, feats, [manager_json(1)])
    assert 0 < feats.calls[0]["deadline"] - runner._now() <= 300  # not the 1000 s run_budget_s
    budget = events_of(out, "budget")[0]
    assert budget["seconds"] == 300 and budget["stop_at"] == "16:25" and budget["deadline_ts"] > 0


def test_budget_wins_when_stop_at_is_later(mini_repo, settings, problem, monkeypatch):
    monkeypatch.setattr(runner, "seconds_until_stop", lambda stop_at: 99999.0)
    settings.stop_at = "23:59"
    out, _ = run(problem, mini_repo, settings, ScriptedFeatures({"f1": [done()]}), [manager_json(1)])
    assert events_of(out, "budget")[0]["seconds"] == 1000


def test_stop_at_passed_refuses_to_start(mini_repo, settings, problem, monkeypatch):
    from factory.errors import FactoryError

    monkeypatch.setattr(runner, "seconds_until_stop", lambda stop_at: -60.0)
    settings.stop_at = "16:25"
    with pytest.raises(FactoryError, match="stop_at 16:25"):
        run(problem, mini_repo, settings, ScriptedFeatures({}), [manager_json(1)])
    assert not (settings.runs_root / "r1").exists()


def test_resume_takes_the_time_left_before_stop_at(mini_repo, settings, problem, monkeypatch):
    settings.retry_failed_features = False
    run(problem, mini_repo, settings, ScriptedFeatures({"f1": [done()], "f2": [failed("edge")]}), [manager_json(2)])
    monkeypatch.setattr(runner, "seconds_until_stop", lambda stop_at: 200.0)
    settings.stop_at = "16:25"
    second = ScriptedFeatures({"f2": [done()]})
    out = runner.resume_run("r1", settings, llm=FakeLLM({}), coder=FakeCoder([]), start_reporter=False,
                            hooks=make_hooks(second))
    assert second.calls[0]["deadline"] - runner._now() <= 200
    assert events_of(out, "budget")[-1]["seconds"] == 200
