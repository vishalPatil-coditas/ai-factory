import json
from pathlib import Path

import pytest

from factory.agents.reviewer import cited_only, cites_a_reason, review
from factory.schemas import Plan, ReviewResult
from tests.fakes import FakeLLM

PLAN = Plan(
    summary="Add subtract",
    acceptance_criteria=["subtract(3, 1) == 2"],
    tasks=[{"id": "t1", "description": "add subtract", "files": ["calc.py"]}],
    test_plan=["test subtract"],
    assumptions=[],
)

CHECKLIST = (Path(__file__).resolve().parent.parent / "checklists" / "standards.md").read_text(
    encoding="utf-8"
)

APPROVED = json.dumps({"approved": True, "required_changes": []})


class Spy(FakeLLM):
    def __init__(self, replies):
        super().__init__(replies)
        self.prompts: list[str] = []

    def complete(self, alias, messages, agent):
        self.prompts.append(messages[0]["content"])
        return super().complete(alias, messages, agent)


def test_review_parses():
    llm = FakeLLM(
        {"reviewer": [json.dumps({"approved": False, "required_changes": ["add docstring"]})]}
    )
    result = review("diff --git a/x b/x", CHECKLIST, PLAN, llm, retries=3)
    assert isinstance(result, ReviewResult)
    assert result.approved is False
    assert result.required_changes == ["add docstring"]
    assert llm.calls[0] == ("reviewer", "reviewer")


def test_review_prompt_contents_and_diff_truncation():
    llm = Spy({"reviewer": [APPROVED]})
    diff = "A" * 20_000 + "TAILMARKER"
    review(diff, "CHECKLIST-TEXT", PLAN, llm, retries=3)
    prompt = llm.prompts[0]
    assert "CHECKLIST-TEXT" in prompt
    assert "Add subtract" in prompt
    assert "subtract(3, 1) == 2" in prompt
    assert "A" * 20_000 in prompt
    assert "TAILMARKER" not in prompt
    assert "approved" in prompt and "required_changes" in prompt


def test_review_handles_braces_in_diff():
    llm = Spy({"reviewer": [APPROVED]})
    review("+ d = {'a': 1}\n+ f'{x}'", "c", PLAN, llm, retries=3)
    assert "{'a': 1}" in llm.prompts[0]


def test_checklist_covers_standards():
    text = CHECKLIST.lower()
    for word in ("type hint", "docstring", "print", "test", "style", "potato", "sunset"):
        assert word in text


def test_review_diff_truncation_is_marked():
    from factory.agents.reviewer import MAX_DIFF_CHARS

    assert MAX_DIFF_CHARS == 20_000
    llm = Spy({"reviewer": [APPROVED]})
    review("A" * (MAX_DIFF_CHARS + 123) + "TAILMARKER", "c", PLAN, llm, retries=3)
    prompt = llm.prompts[0]
    assert "[diff truncated: 133 more characters not shown]" in prompt
    assert "TAILMARKER" not in prompt


def test_review_short_diff_has_no_marker():
    llm = Spy({"reviewer": [APPROVED]})
    review("small diff", "c", PLAN, llm, retries=3)
    assert "diff truncated" not in llm.prompts[0]


def test_status_line_variants():
    from factory.agents.reviewer import status_line

    assert status_line(3, 2) == (
        "All new tests for this feature pass (3 visible, 2 hidden), and the existing test suite is green."
    )
    assert status_line(1, 0) == (
        "All new tests for this feature pass (1 visible, 0 hidden), and the existing test suite is green."
    )
    assert status_line(0, 0, 2) == ("No new tests were written for this feature; the existing test suite is green "
                                    "(except 2 test(s) that already failed before this feature).")


def test_review_prompt_has_test_status_contract_and_narrow_reject_rule():
    llm = Spy({"reviewer": [APPROVED]})
    plan = PLAN.model_copy(update={"contract": ["subtract(a, b)"]})
    review("small diff", "c", plan, llm, retries=3, tests="STATUS-MARKER")
    prompt = llm.prompts[0]
    assert "STATUS-MARKER" in prompt
    assert "Fixed contract (use these names exactly):\n- subtract(a, b)" in prompt
    assert "Reject ONLY" in prompt and "is not a reason to reject" in prompt
    assert prompt.index("small diff") < prompt.index("Reject ONLY")  # instructions after the long material


def test_review_without_status_says_so():
    llm = Spy({"reviewer": [APPROVED]})
    review("d", "c", PLAN, llm, retries=3)
    assert "(not reported)" in llm.prompts[0]
    assert "Fixed contract (use these names exactly):\n(none)" in llm.prompts[0]


@pytest.mark.parametrize("change", [
    "(a) checklist: \"No console.log\" - remove it from src/cart.ts",
    "a) rule: use the Result type",
    "[b] security: user input reaches exec",
    "B: security - hard-coded token in config.ts",
    "(c) criterion: \"Total includes tax\" is not implemented",
    "c. contract: `applyDiscount` is missing",
    "Checklist item 3: functions over 40 lines",
    "Repository rule: Sunset UI only",
    "Security: SQL built from user input",
    "Acceptance criterion \"AC2\" is missing",
    "Fixed contract name `CartService` not used",
    "- (a) checklist: list item with a dash",
    "Reason (b): secret in source",
])
def test_cited_changes_are_recognised(change):
    assert cites_a_reason(change)


@pytest.mark.parametrize("change", [
    "add more comments",
    "Consider renaming x to total",
    "abstract this into a helper",
    "Add a docstring to cart.ts",
    "Better error messages",
    "cart.ts: split into smaller functions",
])
def test_uncited_changes_are_not(change):
    assert not cites_a_reason(change)


def test_cited_only_drops_preferences_and_approves_when_none_remain():
    result, dropped = cited_only(ReviewResult(approved=False, required_changes=["add comments", "rename x"]))
    assert result.approved is True and result.required_changes == []
    assert dropped == ["add comments", "rename x"]


def test_cited_only_keeps_a_cited_rejection():
    result, dropped = cited_only(ReviewResult(approved=False, required_changes=["add comments", "(b) security: x"]))
    assert result.approved is False and result.required_changes == ["(b) security: x"]
    assert dropped == ["add comments"]


def test_cited_only_leaves_an_approval_alone():
    approved = ReviewResult(approved=True, required_changes=[])
    assert cited_only(approved) == (approved, [])
