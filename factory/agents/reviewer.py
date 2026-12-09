"""Standards Reviewer agent: diff + checklist + plan -> ReviewResult."""

import json

from factory import prompts
from factory.llm import LLMClient
from factory.schemas import Plan, ReviewResult

MAX_DIFF_CHARS = 20_000


def review(diff: str, checklist: str, plan: Plan, llm: LLMClient, retries: int) -> ReviewResult:
    """Review the diff against the checklist and the plan's acceptance criteria."""
    if len(diff) > MAX_DIFF_CHARS:
        diff = diff[:MAX_DIFF_CHARS] + f"\n[diff truncated: {len(diff) - MAX_DIFF_CHARS} more characters not shown]"
    prompt = prompts.load(
        "reviewer",
        checklist=checklist,
        summary=plan.summary,
        criteria="\n".join(f"- {c}" for c in plan.acceptance_criteria),
        diff=diff,
        schema=json.dumps(ReviewResult.model_json_schema()),
    )
    return llm.complete_json(
        "reviewer",
        [{"role": "user", "content": prompt}],
        ReviewResult,
        agent="reviewer",
        retries=retries,
    )
