"""The approval gate in the run loop: nothing is built until a person approves the plan (settings.approval)."""

import json

import pytest

from factory import approval, runner, supersede
from factory.changes import list_changes, submit_change
from factory.errors import FactoryError
from factory.state import load_state
from factory.workspace import head
from tests.fakes import FakeCoder, FakeLLM
from tests.test_run_problem import (  # noqa: F401  (fixtures)
    ScriptedFeatures,
    baseline,
    done,
    events_of,
    failed,
    git,
    make_hooks,
    manager_json,
    problem,
    raising,
    settings,
)
from tests.test_supersede import change_json, impact_json


@pytest.fixture
def gated(settings):  # noqa: F811
    settings.approval, settings.approval_timeout_s = "required", 0
    return settings


class Person:
    """Stands in for the wait: gives one scripted decision per plan shown, and keeps what was shown."""

    def __init__(self, *decisions, look=None):
        self.decisions, self.look = list(decisions), look
        self.specs: list[str] = []

    def __call__(self, run_dir, digest, timeout_s, log):
        self.specs.append((run_dir / "spec.md").read_text(encoding="utf-8"))
        if self.look:
            self.look(run_dir)
        action, note = self.decisions.pop(0) if self.decisions else ("none", "")
        if action != "none":
            approval.save_decision(run_dir, digest, action, note=note, by="Asha")
        return approval.wait_for_decision(run_dir, digest, 0, log)


APPROVE = ("approve", "")


def run(problem, source, settings, feats, *, manager=None, person=None, llm=None, **hooks):  # noqa: F811
    llm = llm or FakeLLM({"manager": manager or [manager_json(2)]})
    if person is not None:
        hooks["wait_for_decision"] = person
    return runner.run_problem(problem, str(source), settings, llm=llm, coder=FakeCoder([]), run_id="r1",
                              start_reporter=False, hooks=make_hooks(feats, **hooks))


def resume(settings, feats, replies=None, person=None, **hooks):  # noqa: F811
    if person is not None:
        hooks["wait_for_decision"] = person
    return runner.resume_run("r1", settings, llm=FakeLLM(replies or {}), coder=FakeCoder([]), start_reporter=False,
                             hooks=make_hooks(feats, **hooks))


def report(out) -> str:
    return out.paths.report.read_text(encoding="utf-8")


def two_done():
    return ScriptedFeatures({"f1": [done()], "f2": [done()]})


def test_gate_off_runs_as_today(mini_repo, settings, problem):  # noqa: F811
    person = Person(APPROVE)
    out = run(problem, mini_repo, settings, two_done(), person=person)
    assert out.verdict == "full_green" and person.specs == []
    assert not [e for e in events_of(out) if e["kind"].startswith("approval")]
    assert not (out.paths.run_dir / "approval.json").exists()
    assert "Plan: not approved by a person (the approval step was off)" in report(out)


def test_no_feature_starts_before_approval(mini_repo, gated, problem):  # noqa: F811
    feats = two_done()
    person = Person(APPROVE, look=lambda run_dir: seen.append((len(feats.calls), head(run_dir / "repo"))))
    seen = []
    out = run(problem, mini_repo, gated, feats, person=person)
    assert out.verdict == "full_green"
    assert seen == [(0, load_state(out.paths.run_dir).start_sha)]  # nothing built, nothing committed
    assert "### f1: Feature 1" in person.specs[0] and "thing 2 works" in person.specs[0]
    kinds = [e["kind"] for e in events_of(out)]
    assert kinds.index("approval_done") < kinds.index("feature_start")


def test_the_report_and_the_page_name_who_approved(mini_repo, gated, problem):  # noqa: F811
    out = run(problem, mini_repo, gated, two_done(), person=Person(APPROVE))
    [record] = load_state(out.paths.run_dir).approvals
    assert (record["name"], record["action"], record["by"], record["round"]) == ("problem", "approve", "Asha", 1)
    assert "Plan: approved by Asha (a typed name, not checked) at " in report(out) and "after 1 round" in report(out)
    page = (out.paths.run_dir / "spec.md").read_text(encoding="utf-8")
    assert "Approved by Asha" in page.split("## Approval")[1]
    assert approval.read_request(out.paths.run_dir)["state"] == "approve"


def test_timeout_stops_and_resume_finishes(mini_repo, gated, problem):  # noqa: F811
    feats = two_done()
    out = run(problem, mini_repo, gated, feats)  # the real wait, with nobody there
    assert out.verdict == "needs_input" and feats.calls == []
    assert [f.status for f in out.features] == ["pending", "pending"]
    assert out.delivery_branch == "" and git(mini_repo, "branch", "--list", "factory/*") == ""
    assert "Plan: waiting for approval" in report(out)

    digest = approval.read_request(out.paths.run_dir)["digest"]
    approval.save_decision(out.paths.run_dir, digest, "approve", by="Asha")
    out = resume(gated, feats)
    assert out.verdict == "full_green" and [c["id"] for c in feats.calls] == ["f1", "f2"]


def test_a_resumed_run_that_nobody_approved_still_builds_nothing(mini_repo, gated, problem):  # noqa: F811
    feats = two_done()
    run(problem, mini_repo, gated, feats)
    out = resume(gated, feats)
    assert out.verdict == "needs_input" and feats.calls == []


def test_an_approved_run_is_not_asked_again_on_resume(mini_repo, gated, problem):  # noqa: F811
    feats = ScriptedFeatures({"f1": [done()], "f2": [raising(KeyboardInterrupt(), checkpoint=False), done()]})
    with pytest.raises(KeyboardInterrupt):
        run(problem, mini_repo, gated, feats, person=Person(APPROVE))
    person = Person()
    out = resume(gated, feats, person=person)
    assert out.verdict == "full_green" and person.specs == []


def test_request_changes_replans_from_start(mini_repo, gated, problem):  # noqa: F811
    feats, heads = ScriptedFeatures({"f1": [done()]}), []
    llm = FakeLLM({"manager": [manager_json(2), manager_json(1)]})
    from factory.agents import manager

    def make_features(*args):
        heads.append(head(gated.runs_root / "r1" / "repo"))
        return manager.make_features(*args)

    person = Person(("change", "Leave checkout out."), APPROVE)
    out = run(problem, mini_repo, gated, feats, person=person, llm=llm, make_features=make_features)
    start = load_state(out.paths.run_dir).start_sha
    assert out.verdict == "full_green" and heads == [start, start]
    assert [f.id for f in out.features] == ["f1"]
    second = llm.prompts[1][1]
    assert "Leave checkout out." in second and "Feature 2" in second  # the note, and the plan it is about
    assert "Leave checkout out." not in llm.prompts[0][1]
    assert "### f2" in person.specs[0] and "### f2" not in person.specs[1]
    assert [(r["action"], r["round"]) for r in load_state(out.paths.run_dir).approvals] == [("change", 1), ("approve", 2)]
    assert "after 2 rounds" in report(out)


def test_replanning_puts_removed_tests_back_first(mini_repo, gated, problem):  # noqa: F811
    """The impact check commits its test removals before the gate; a new plan starts from the original code."""
    gated.supersede_initial = True
    both = baseline(passed=("tests.test_calc::test_add", "tests.test_calc::test_add_negative"))
    additive = impact_json(kind="additive", tests=(), criteria=(), feature="")
    llm = FakeLLM({"manager": [manager_json(1), manager_json(1)], "change_impact": [
        impact_json(tests=["tests.test_calc::test_add_negative"], criteria=(), feature="f1",
                    evidence="a cart and checkout"), additive]})
    seen = []
    person = Person(("change", "Keep the old tests."), APPROVE, look=lambda d: seen.append(
        "test_add_negative" in (d / "repo" / "tests" / "test_calc.py").read_text(encoding="utf-8")))
    out = run(problem, mini_repo, gated, ScriptedFeatures({"f1": [done()]}), person=person, llm=llm, base=both,
              assess_change=supersede.assess)
    assert out.verdict == "full_green" and seen == [False, True]
    assert "test_add_negative" in person.specs[0].split("## Units of work")[0]
    state = load_state(out.paths.run_dir)
    assert state.superseded == []
    changed = git(out.paths.repo, "diff", "--name-only", state.start_sha, out.features[0].start_sha)
    assert changed.split() == ["docs/specs/r1.spec.md"]  # the saved plan, and no removed test


def test_answers_to_the_first_plan_do_not_answer_the_second(mini_repo, gated, problem):  # noqa: F811
    """Question ids repeat (q1, q2, ...): an old answer must reach the Manager as text, never as a new question's."""
    first = manager_json(1, [{"id": "q1", "question": "Which currency?", "default_assumption": "USD"}])
    second = manager_json(1, [{"id": "q1", "question": "Which country?", "default_assumption": "US"}])
    llm = FakeLLM({"manager": [first, second]})

    def look(run_dir):
        (run_dir / "answers.json").write_text(json.dumps({"q1": "INR"}), encoding="utf-8")

    def answered(run_dir, questions, timeout_s, log):
        if questions[0].question == "Which currency?":
            look(run_dir)
        from factory.questions import wait_for_answers
        return wait_for_answers(run_dir, questions, 0, log)

    feats = ScriptedFeatures({"f1": [done()]})
    run(problem, mini_repo, gated, feats, llm=llm, wait=answered, person=Person(("change", "Add tax."), APPROVE))
    assert "Which currency? INR" in llm.prompts[1][1]
    assert "Q: Which country? A (assumed): US" in feats.calls[0]["request"]


def test_too_many_rounds_stop_the_run_and_resume_uses_the_last_note(mini_repo, gated, problem):  # noqa: F811
    gated.approval_max_rounds = 2
    llm = FakeLLM({"manager": [manager_json(1)] * 2})
    feats = ScriptedFeatures({"f1": [done()]})
    out = run(problem, mini_repo, gated, feats, llm=llm, person=Person(("change", "one"), ("change", "two")))
    assert out.verdict == "needs_input" and feats.calls == []
    again = FakeLLM({"manager": [manager_json(1)]})
    out = runner.resume_run("r1", gated, llm=again, coder=FakeCoder([]), start_reporter=False,
                            hooks=make_hooks(feats, wait_for_decision=Person(APPROVE)))
    assert out.verdict == "full_green" and "two" in again.prompts[0][1]


def test_a_note_survives_a_manager_failure(mini_repo, gated, problem):  # noqa: F811
    feats = ScriptedFeatures({"f1": [done()]})
    with pytest.raises((FactoryError, AssertionError)):  # the fake has no second reply: the Manager call fails
        run(problem, mini_repo, gated, feats, manager=[manager_json(1)], person=Person(("change", "smaller")))
    llm = FakeLLM({"manager": [manager_json(1)]})
    out = runner.resume_run("r1", gated, llm=llm, coder=FakeCoder([]), start_reporter=False,
                            hooks=make_hooks(feats, wait_for_decision=Person(APPROVE)))
    assert out.verdict == "full_green" and "smaller" in llm.prompts[0][1]


def test_waiting_does_not_spend_the_run_budget(mini_repo, gated, problem, monkeypatch):  # noqa: F811
    clock = {"t": 100.0}
    monkeypatch.setattr(runner, "_now", lambda: clock["t"])
    feats = two_done()
    person = Person(APPROVE, look=lambda run_dir: clock.update(t=clock["t"] + 5000))  # five times the budget
    out = run(problem, mini_repo, gated, feats, person=person)
    assert out.verdict == "full_green"
    assert feats.calls[0]["deadline"] == 100 + 1000 + 5000
    first, second = events_of(out, "budget")
    assert second["seconds"] == 1000 and second["deadline_ts"] >= first["deadline_ts"]


def test_a_run_that_already_built_something_without_the_gate_is_not_asked(mini_repo, settings, problem):  # noqa: F811
    """factory.toml switched to approval = "required" between a run and its resume: a new plan would drop the work."""
    feats = ScriptedFeatures({"f1": [done()], "f2": [raising(KeyboardInterrupt(), checkpoint=False), done()]})
    with pytest.raises(KeyboardInterrupt):
        run(problem, mini_repo, settings, feats)
    settings.approval, person = "required", Person()
    out = resume(settings, feats, person=person)
    assert out.verdict == "full_green" and person.specs == []
    assert events_of(out, "approval_skipped") and "Plan: not approved by a person" in report(out)


def test_the_setting_is_kept_for_resume(mini_repo, settings, problem):  # noqa: F811
    assert "approval" in runner.OVERRIDE_KEYS
    runner.apply_overrides(settings, {"approval": "required"})
    assert settings.approval == "required"


# ---- change requests that arrive while the run is going ----

def sends(text):
    def behave(fc, request, feedback):
        submit_change(fc.run_dir, text)
        return done()(fc, request, feedback)
    return behave


def test_mid_run_change_needs_approval(mini_repo, gated, problem):  # noqa: F811
    feats = ScriptedFeatures({"f1": [sends("Add coupons.")], "f2": [done()]})
    out = run(problem, mini_repo, gated, feats, manager=[manager_json(2), change_json("Coupons")],
              person=Person(APPROVE, ("none", "")))
    assert out.verdict == "full_green" and [c["id"] for c in feats.calls] == ["f1", "f2"]  # the run went on
    [change] = list_changes(out.paths.run_dir)
    assert change["state"] == "failed"
    assert "nobody approved" in events_of(out, "change_request_failed")[0]["error"]
    assert approval.read_request(out.paths.run_dir)["state"] == "expired"


def test_an_approved_mid_run_change_is_built(mini_repo, gated, problem):  # noqa: F811
    feats = ScriptedFeatures({"f1": [sends("Add coupons.")], "f2": [done()]})
    person = Person(APPROVE, ("change", "Percent coupons only."), APPROVE)
    llm = FakeLLM({"manager": [manager_json(1), change_json("Coupons"), change_json("Percent coupons")]})
    out = run(problem, mini_repo, gated, feats, llm=llm, person=person)
    assert out.verdict == "full_green" and [(f.id, f.title) for f in out.features][1] == ("f2", "Percent coupons")
    assert "### f2: Coupons" in person.specs[1] and "### f2: Percent coupons" in person.specs[2]
    assert "Percent coupons only." in llm.prompts[2][1] and "Add coupons." in llm.prompts[2][1]
    assert [r["name"].startswith("cr-") for r in load_state(out.paths.run_dir).approvals] == [False, True, True]


def test_an_unapproved_change_puts_its_removed_tests_back(mini_repo, gated, problem):  # noqa: F811
    from tests.test_supersede import writes_discount_tests
    gated.supersede_initial = False
    feats = ScriptedFeatures({"f1": [writes_discount_tests()]})
    llm = FakeLLM({"manager": [manager_json(1), change_json()], "change_impact": [impact_json()]})
    out = run(problem, mini_repo, gated, feats, llm=llm, person=Person(APPROVE), assess_change=supersede.assess)
    kept = (out.paths.repo / "tests" / "test_factory_discount.py").read_text(encoding="utf-8")
    state = load_state(out.paths.run_dir)
    assert events_of(out, "tests_superseded") and "test_discount_is_ten_percent" in kept
    assert state.superseded == [] and state.last_green_sha == out.features[0].end_sha == head(out.paths.repo)


def test_change_requests_run_as_today_with_the_gate_off(mini_repo, settings, problem):  # noqa: F811
    feats = ScriptedFeatures({"f1": [sends("Add coupons.")], "f2": [done()]})
    person = Person()
    out = run(problem, mini_repo, settings, feats, manager=[manager_json(1), change_json("Coupons")], person=person)
    assert out.verdict == "full_green" and person.specs == [] and len(out.features) == 2


# ---- the approved plan in the repo ----

def test_the_committed_spec_names_who_approved(mini_repo, gated, problem):  # noqa: F811
    out = run(problem, mini_repo, gated, two_done(), person=Person(("change", "Smaller."), APPROVE),
              manager=[manager_json(2), manager_json(2)])
    text = (out.paths.repo / "docs/specs/r1.spec.md").read_text(encoding="utf-8")
    assert "Approved by Asha (a typed name, not checked)" in text and "after 2 rounds" in text


def test_a_run_that_stops_at_the_gate_leaves_no_spec(mini_repo, gated, problem):  # noqa: F811
    out = run(problem, mini_repo, gated, two_done())
    assert head(out.paths.repo) == load_state(out.paths.run_dir).start_sha
    assert not (out.paths.repo / "docs").exists() and not (mini_repo / "docs").exists()


def test_the_final_spec_shows_work_that_a_change_request_added(mini_repo, gated, problem):  # noqa: F811
    gated.trail = True
    feats = ScriptedFeatures({"f1": [sends("Add coupons.")], "f2": [done()]})
    out = run(problem, mini_repo, gated, feats, manager=[manager_json(1), change_json("Coupons")],
              person=Person(APPROVE, APPROVE))
    text = (out.paths.repo / "docs/specs/r1.spec.md").read_text(encoding="utf-8")
    added = text.split("## Added while the run was going\n", 1)[1]
    assert "### f2: Coupons" in added and "> Add coupons." in added and "Approved by Asha" in added
    assert "- f1 Feature 1: done" in added.split("## Result\n", 1)[1]
