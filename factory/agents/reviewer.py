"""Standards Reviewer agent: diff + checklist + plan -> ReviewResult."""

import json

from factory import prompts
from factory.llm import LLMClient
from factory.schemas import Plan, ReviewResult

MAX_DIFF_CHARS = 30_000


def review(diff: str, checklist: str, plan: Plan, llm: LLMClient, retries: int) -> ReviewResult:
    """Review the diff against the checklist and the plan's acceptance criteria."""
    prompt = prompts.load(
        "reviewer",
        checklist=checklist,
        summary=plan.summary,
        criteria="\n".join(f"- {c}" for c in plan.acceptance_criteria),
        diff=diff[:MAX_DIFF_CHARS],
        schema=json.dumps(ReviewResult.model_json_schema()),
    )
    return llm.complete_json(
        "reviewer",
        [{"role": "user", "content": prompt}],
        ReviewResult,
        agent="reviewer",
        retries=retries,
    )
