"""Structured feedback for the models that write the code and the tests.

Every check that rejects a loop (tests, lint, build, install, secrets, standards, security, hold-out, review, ...)
adds a `Finding`; `render` turns the findings of one loop into one message with a fixed heading per check. Run
20261212-001927 showed what a single free-text string loses:

- only the last check's text reached the Coder: the build failed and 4 new tests failed, and it heard only of the
  build;
- the text was cut from the end, and a Vite failure's end is all stack frames, so it never saw the error itself;
- the same failure three loops in a row got the same words three times.

So: findings from every check of the loop, error-first excerpts (`error_excerpt`), each failing test with its own
error, the rule the factory applied, and a note when the same problem comes back (`RepeatCounter`).
"""

import re
from dataclasses import dataclass, field

MAX_FEEDBACK_CHARS = 6000  # the whole message
MAX_LISTED = 15  # entries of one finding's `where`
MAX_WHERE_CHARS = 400  # one entry
REPEAT_NOTE_FROM = 2  # the second loop in a row with the same problem gets the note

_TITLES = {
    "earlier_attempt": "An earlier attempt at this feature",
    "destructive": "Blocked operation",
    "protected": "Protected files",
    "ignored": "Files git ignores",
    "install": "Installing dependencies",
    "tests": "Tests",
    "regression": "Tests that passed before",
    "lint": "Lint",
    "build": "Build",
    "secrets": "Secrets",
    "standards": "Coding standards",
    "security": "Security",
    "holdout": "Hidden checks",
    "review": "Reviewer",
    "collect": "Tests not run",
    "wrong_reason": "Tests failing for the wrong reason",
    "crash": "Test run crashed",
    "conflict": "Target tests that contradict tests that passed before",
}


@dataclass
class Finding:
    """One problem one check found: which check (`gate`), what it found (`summary`), where (test ids, files,
    commands), the evidence (an error-first excerpt) and the rule the factory applied."""

    gate: str
    summary: str
    where: list[str] = field(default_factory=list)
    evidence: str = ""
    rule: str = ""

    def key(self) -> str:
        """What makes two findings "the same problem" for the repeat note: the check and its first error line,
        without numbers (line numbers, counts and timings change between loops)."""
        first = next((line for line in self.evidence.splitlines() if _ERROR_LINE.search(line)), "")
        return re.sub(r"\d+", "#", f"{self.gate}|{self.summary}|{first.strip()}")


# Lines of a stack trace: JavaScript and Java "    at f (file:1:2)", Python '  File "x.py", line 3'.
_STACK_FRAME = re.compile(r"^\s+(?:at\s|File \")")
_ERROR_LINE = re.compile(
    r"(?i)\berror\b|\bfailed\b|\bfailure\b|cannot|could not|unexpected|not found|unresolved|not exported|"
    r"\bexception\b|✗|✘")
_ELLIPSIS = "\n...\n"


def error_excerpt(text: str, limit: int) -> str:
    """At most `limit` characters of a tool's output that keep its error: stack frames dropped, then the first
    error lines and the end of the output. Tools print the error first and the trace after, so the plain end of
    a long output often holds no error at all."""
    lines = [line for line in text.splitlines() if not _STACK_FRAME.match(line)]
    kept = "\n".join(lines)
    tail = kept[-limit:]
    first = next((i for i, line in enumerate(lines) if _ERROR_LINE.search(line)), None)
    if first is None or len("\n".join(lines[first:])) <= limit:
        return tail  # no error line, or the end already starts at or before it
    head_room = (limit * 3) // 5
    head = "\n".join(lines[first:])[:head_room]
    return f"{head}{_ELLIPSIS}{kept[-(limit - len(head) - len(_ELLIPSIS)):]}"


def _section(finding: Finding, budget: int) -> str:
    out = [f"## {_TITLES.get(finding.gate, finding.gate)}: {finding.summary}"]
    if finding.rule:
        out.append(f"Checked: {finding.rule}")
    shown = finding.where[:MAX_LISTED]
    out += [f"- {w[:MAX_WHERE_CHARS]}" for w in shown]
    if len(finding.where) > len(shown):
        out.append(f"- ... and {len(finding.where) - len(shown)} more")
    text = "\n".join(out)
    if finding.evidence:
        room = budget - len(text) - 20
        if room > 200:
            evidence = finding.evidence if len(finding.evidence) <= room else error_excerpt(finding.evidence, room)
            text += f"\nOutput:\n```\n{evidence}\n```"
    return text[:budget]


def render(findings: list[Finding], repeat: int = 1, earlier: list[int] | None = None) -> str:
    """One message for the model: a note when the same problem came back (in a row, or after other loops in
    between: `earlier` lists those loops), then one section per finding."""
    if not findings:
        return ""
    parts = []
    gates = ", ".join(dict.fromkeys(_TITLES.get(f.gate, f.gate).lower() for f in findings))
    if repeat >= REPEAT_NOTE_FROM:
        parts.append(f"This is loop {repeat} in a row that ends with the same problem ({gates}): what you tried "
                     "did not fix it. Read the output below again and try a different approach; check imports, "
                     "file paths and exact names.")
    elif earlier:
        named = ", ".join(map(str, earlier))
        parts.append(f"Loop {named} ended with this same problem ({gates}) too: you went back to an approach that "
                     "already failed. Do not undo what the loops since then fixed; change only what the findings "
                     "below ask.")
    budget = (MAX_FEEDBACK_CHARS - sum(len(p) for p in parts)) // len(findings)
    parts += [_section(f, budget) for f in findings]
    return "\n\n".join(parts)


class RepeatCounter:
    """How many renders in a row had the same set of problems, and which earlier loops (not just the one before)
    ended with it: run 20261212-005002 went A, B, A, B, A and every message said "first time"."""

    def __init__(self) -> None:
        self._last: tuple[str, ...] | None = None
        self._seen: dict[tuple[str, ...], list[int]] = {}
        self.count = 0
        self.earlier: list[int] = []  # loops before the current run of repeats that ended with the same problem

    def note(self, findings: list[Finding], loop: int | None = None) -> int:
        """Record that loop `loop` (the one that produced `findings`) ended this way; return the count in a row."""
        key = tuple(sorted(f.key() for f in findings))
        self.count = self.count + 1 if key == self._last else 1
        self._last = key
        loops = self._seen.setdefault(key, [])
        self.earlier = loops[:len(loops) - (self.count - 1)] if self.count > 1 else list(loops)
        if loop is not None:
            loops.append(loop)
        return self.count


def findings_of_tests(result, new_ids: set[str], old_ids: set[str], known_failing: set[str] | None = None,
                  evidence_chars: int = 1500) -> list[Finding]:
    """The findings of one test run, each failing test with its own error: old tests that no longer pass
    (`old_ids` that failed), then new tests that fail, then any other failure. `result` is a verifier.TestResult."""
    from factory.verifier import compact_output  # the verifier imports this module

    output = compact_output(result.output or "")
    if result.crashed:
        return [Finding("crash", "the test run crashed: no usable test report",
                        evidence=error_excerpt(output, evidence_chars))]
    if result.empty:
        return [Finding("tests", "the test runner found no tests", evidence=error_excerpt(output, evidence_chars))]
    known = known_failing or set()
    failed = result.failed - known

    def listed(ids: set[str]) -> list[str]:
        return [f"{i}: {result.failures[i]}" if result.failures.get(i) else i for i in sorted(ids)]

    findings = []
    old = failed & old_ids
    if old:
        findings.append(Finding("regression", f"{len(old)} test(s) that passed before your change now fail",
                                where=listed(old), rule="every test that passed before must still pass"))
    new = failed & new_ids
    if new:
        findings.append(Finding("tests", f"{len(new)} of the {len(new_ids)} target test(s) fail", where=listed(new)))
    other = failed - old - new
    if other:
        findings.append(Finding("tests", f"{len(other)} other test(s) fail", where=listed(other)))
    missing = new_ids - result.passed - result.failed
    if missing:
        findings.append(Finding("tests", f"{len(missing)} target test(s) did not run", where=sorted(missing)))
    if findings and not any(result.failures.get(i) for i in failed):
        findings[-1].evidence = error_excerpt(output, evidence_chars)  # no per-test details: show the output
    return findings
