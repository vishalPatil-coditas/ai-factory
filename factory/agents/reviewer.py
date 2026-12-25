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
    r"""|(?:repository\s+|repo\s+|house\s+)?(?:checklist|rules?)\b"""
    r"""|security\b"""
    r"""|(?:acceptance\s+)?criteri(?:on|a)\b"""
    r"""|(?:fixed\s+)?contract\b)""",
    re.IGNORECASE,
)


_QUOTED = re.compile(r'"[^"]*"|“[^”]*”')
_FILE = re.compile(r"[\w@./-]+\.(?:tsx?|jsx?|mjs|cjs|mts|cts|py|java|kt|go|rs|cs|rb)\b")
_TEST_FILE = re.compile(r"(?:^|/)(?:factory_|test_)[^/]*$|\.(?:test|spec)\.\w+$|_test\.\w+$|Tests?\.\w+$"
                        r"|(?:^|/)(?:tests?|__tests__)/")
_SECURITY = re.compile(r"^[\s\-*>`'\"]*(?:[(\[]\s*b\s*[)\]]|b\s*[).:]|security\b)", re.IGNORECASE)


_LOCK_FILES = {"package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "bun.lock", "bun.lockb",
               "uv.lock", "poetry.lock", "Pipfile.lock", "Cargo.lock", "composer.lock", "Gemfile.lock", "go.sum",
               "gradle.lockfile", "packages.lock.json"}


def _section_path(section: str) -> str:
    """The file one `diff --git` section is about (the old name of a deleted file)."""
    head = section.split("\n@@", 1)[0].splitlines()
    for mark in ("+++ ", "--- "):
        name = next((line[4:].strip().strip('"') for line in head if line.startswith(mark)), "/dev/null")
        if name != "/dev/null":
            return name[2:]
    # a renamed, binary or mode-only file has no ---/+++ lines
    return head[0].rsplit(" b/", 1)[-1].strip('"') if head and head[0].startswith("diff --git ") else "(unnamed)"


def shown_diff(diff: str) -> tuple[str, list[str]]:
    """What the Reviewer reads of a diff, and the files it does not see whole.

    Source comes first and tests after it, so a long change loses tests before code; lock files are named, not shown.
    """
    lock, source, tests = [], [], []
    for section in filter(None, re.split(r"^(?=diff --git )", diff, flags=re.MULTILINE)):
        path = _section_path(section)
        group = lock if path.rsplit("/", 1)[-1] in _LOCK_FILES else tests if is_test_file(path) else source
        group.append((path, section))
    text, cut, end = "", [], 0
    for path, section in [*source, *tests]:
        end += len(section)
        text += section
        if end > MAX_DIFF_CHARS:
            cut.append(path)
    if cut:
        text = (text[:MAX_DIFF_CHARS] + f"\n[diff truncated: {end - MAX_DIFF_CHARS} more characters not shown]"
                + f"\n[files cut or not shown: {', '.join(cut)}]")
    if lock:
        text += f"\n[lock files that changed, not shown: {', '.join(path for path, _ in lock)}]"
    return text, cut


def about_test_files_only(change: str) -> bool:
    """A change that only asks to move, merge, rename or remove test files (run 20261212-114318: the Reviewer
    rejected twice because the tests were in the factory's own files, not the repo's Header.test.tsx). The factory
    owns its test files, so such a change is never a reason to reject; a security point is still kept."""
    if _SECURITY.match(change):
        return False
    files = _FILE.findall(_QUOTED.sub("", change))  # a quoted criterion may name source files: not the request
    return bool(files) and all(_TEST_FILE.search(f) for f in files)


def is_test_file(path: str) -> bool:
    return bool(_TEST_FILE.search(path.strip()))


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
    kept = [c for c in result.required_changes if cites_a_reason(c) and not about_test_files_only(c)]
    dropped = [c for c in result.required_changes if c not in kept]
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
    prompt = prompts.load(
        "reviewer",
        checklist=checklist,
        summary=plan.summary,
        criteria=prompts.bullets(plan.acceptance_criteria),
        contract=prompts.bullets([c for c in plan.contract if not is_test_file(c)]),
        tests=tests.strip() or "(not reported)",
        diff=shown_diff(diff)[0],
        schema=json.dumps(ReviewResult.model_json_schema()),
    )
    return llm.complete_json(
        "reviewer",
        [{"role": "user", "content": prompt}],
        ReviewResult,
        agent="reviewer",
        retries=retries,
    )
