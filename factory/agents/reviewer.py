"""Standards Reviewer agent: diff + checklist + plan + test status -> ReviewResult."""

import json

from factory import prompts
from factory.llm import LLMClient
from factory.schemas import Plan, ReviewResult

MAX_DIFF_CHARS = 20_000


def status_line(visible: int, hidden: int, known_failing: int = 0) -> str:
    """What the Verifier proved before the review (the review only runs once all of it is green)."""
    if visible:
        line = (f"All new tests for this feature pass ({visible} visible, {hidden} hidden), "
                "and the existing test suite is green")
    else:
        line = "No new tests were written for this feature; the existing test suite is green"
    if known_failing:
        line += f" (except {known_failing} test(s) that already failed before this feature)"
    return line + "."


def review(diff: str, checklist: str, plan: Plan, llm: LLMClient, retries: int, tests: str = "") -> ReviewResult:
    """Review the diff against the checklist, the plan's acceptance criteria and its contract.

    `tests` is the test status line (see `status_line`); behaviour is proven by those tests.
    """
    if len(diff) > MAX_DIFF_CHARS:
        diff = diff[:MAX_DIFF_CHARS] + f"\n[diff truncated: {len(diff) - MAX_DIFF_CHARS} more characters not shown]"
    prompt = prompts.load(
        "reviewer",
        checklist=checklist,
        summary=plan.summary,
        criteria=prompts.bullets(plan.acceptance_criteria),
        contract=prompts.bullets(plan.contract),
        tests=tests.strip() or "(not reported)",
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
