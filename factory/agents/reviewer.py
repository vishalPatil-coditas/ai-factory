"""Standards Reviewer agent: diff + checklist + plan + test status -> ReviewResult."""

import json
import re

from factory import prompts
from factory.llm import LLMClient
from factory.schemas import Plan, ReviewResult

MAX_DIFF_CHARS = 20_000

# A required change must open with the reason the prompt allows: (a) a checklist item or rule,
# (b) security, (c) a criterion or contract name. Models spell the label loosely ("a)", "[b]",
# "C:", "Security:", "Checklist item ..."), so any of those counts; anything else is a preference.
_CITED = re.compile(
    r"""^[\s\-*>`'"]*(?:reason\s*)?(?:"""
    r"""[(\[]\s*[abc]\s*[)\]]"""  # (a)  [b]
    r"""|[abc]\s*[).:]"""  # a)  b.  c:
    r"""|(?:repository\s+|repo\s+|coditas\s+)?(?:checklist|rules?)\b"""
    r"""|security\b"""
    r"""|(?:acceptance\s+)?criteri(?:on|a)\b"""
    r"""|(?:fixed\s+)?contract\b)""",
    re.IGNORECASE,
)


def cites_a_reason(change: str) -> bool:
    """True when a required change starts with an allowed reason: (a), (b), (c) or its words."""
    return bool(_CITED.match(change))


def cited_only(result: ReviewResult) -> tuple[ReviewResult, list[str]]:
    """Enforce the prompt's narrow reject rule in code.

    Drops the required changes that cite no allowed reason; a rejection left with none is an approval.
    Returns the enforced result and the dropped changes.
    """
    if result.approved:
        return result, []
    kept = [c for c in result.required_changes if cites_a_reason(c)]
    dropped = [c for c in result.required_changes if not cites_a_reason(c)]
    return ReviewResult(approved=not kept, required_changes=kept), dropped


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
