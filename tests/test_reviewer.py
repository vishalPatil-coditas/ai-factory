import json
from pathlib import Path

from factory.agents.reviewer import review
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
