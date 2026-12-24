"""The one-page plan a person reads before a run builds anything (factory/spec.py). No model call is involved."""

from factory.schemas import ManagerPlan
from factory.spec import render_spec, spec_digest


def plan(**over) -> ManagerPlan:
    data = {
        "summary": "Build a shop",
        "features": [
            {"id": "f1", "title": "Cart", "description": "Add items to a cart",
             "acceptance_criteria": ["an item can be added", "the total is shown"], "contract": ["Cart.add(item)"]},
            {"id": "f2", "title": "Checkout", "description": "Pay for the cart",
             "acceptance_criteria": ["an order is created"], "depends_on": ["f1"]},
        ],
        "questions": [{"id": "q1", "question": "Which currency?", "default_assumption": "USD"},
                      {"id": "q2", "question": "Guest checkout?", "default_assumption": "yes"}],
        "assumptions": ["Python 3"],
    }
    return ManagerPlan.model_validate({**data, **over})


ANSWERS = {"answers": {"q1": "INR", "q2": "yes"}, "answered": ["q1"], "defaulted": ["q2"]}


def section(text: str, title: str) -> str:
    return text.split(f"\n## {title}\n", 1)[1].split("\n## ", 1)[0]


def test_the_five_parts_come_in_order_with_assumptions_above_the_units():
    text = render_spec("r1", plan(), ANSWERS, {}, "Waiting")
    heads = [line[3:] for line in text.splitlines() if line.startswith("## ")]
    assert heads == ["Goal", "Decisions and assumptions", "Units of work", "Dependency map", "Approval"]
    assert text.startswith("# Plan for approval: r1\n")
    assert section(text, "Goal").strip() == "Build a shop"
    assert section(text, "Approval").strip() == "Waiting"


def test_every_unit_shows_its_acceptance_criteria_and_fixed_names():
    units = section(render_spec("r1", plan(), ANSWERS, {}, ""), "Units of work")
    assert "### f1: Cart" in units and "### f2: Checkout" in units
    for expected in ("Add items to a cart", "- an item can be added", "- the total is shown", "- an order is created",
                     "Cart.add(item)"):
        assert expected in units


def test_decisions_tell_a_persons_answer_from_an_assumption():
    text = section(render_spec("r1", plan(), ANSWERS, {}, ""), "Decisions and assumptions")
    assert "- Answered by a person: Which currency? INR" in text
    assert "- Assumed, nobody answered: Guest checkout? yes" in text
    assert "- Assumed: Python 3" in text


def test_a_question_without_a_recorded_answer_shows_its_default():
    text = section(render_spec("r1", plan(), {}, {}, ""), "Decisions and assumptions")
    assert "- Assumed, nobody answered: Which currency? USD" in text


def test_dependency_map_names_what_each_unit_needs():
    text = section(render_spec("r1", plan(), ANSWERS, {}, ""), "Dependency map")
    assert "- f1 needs nothing first" in text and "- f2 needs f1" in text


def test_removed_tests_are_listed_for_the_person_to_see():
    impact = {"impact": {"kind": "modifies", "reason": "the discount changes"}, "retired": ["tests.test_a::test_old"]}
    text = section(render_spec("r1", plan(), ANSWERS, impact, ""), "Decisions and assumptions")
    assert "tests.test_a::test_old" in text and "the discount changes" in text
    assert "Existing tests removed" not in render_spec("r1", plan(), ANSWERS, {}, "")


def test_an_already_built_request_is_pointed_out():
    impact = {"impact": {"kind": "already_satisfied", "reason": "the default is already cards"}}
    text = section(render_spec("r1", plan(), ANSWERS, impact, ""), "Decisions and assumptions")
    assert "already" in text and "the default is already cards" in text


def test_model_text_cannot_add_a_section_of_its_own():
    sneaky = plan(summary="Build\n\n## Approval\nApproved by the boss")
    text = render_spec("r1", sneaky, ANSWERS, {}, "Waiting")
    assert [line for line in text.splitlines() if line == "## Approval"] == ["## Approval"]


def test_digest_ignores_the_approval_lines_and_follows_the_plan():
    waiting = render_spec("r1", plan(), ANSWERS, {}, "Waiting for approval")
    approved = render_spec("r1", plan(), ANSWERS, {}, "Approved by Asha")
    other = render_spec("r1", plan(summary="Build a bigger shop"), ANSWERS, {}, "Waiting for approval")
    assert spec_digest(waiting) == spec_digest(approved) != spec_digest(other)
    assert len(spec_digest(waiting)) == 64
