"""Source excerpts for the Manager: the code a problem statement is about, so the plan builds on what exists.

CONTEXT.md lists files and public symbols, not what the code does. Without the code, a Manager asked to "change the
default view mode" cannot see that the default is one value in a store, and plans a database column, an API and an
onboarding flow instead (run 20261212-125359). This module finds the files the problem names and returns short
excerpts around the lines that matter:

1. Identifiers the problem implies: each pair of adjacent words joined ("view mode" -> `viewMode`, `ViewMode`,
   `view_mode`), and anything the problem writes in backticks. Found with `git grep` in tracked, non-test source
   files; a file that defines one (`viewMode: ...`, `viewMode = ...`) comes before a file that only uses it.
2. Paths the problem writes out, and file stems that are words of the problem (`relevant_sources`), after them.

Deterministic, no model call. At most MAX_FILES files and MAX_CHARS characters.
"""

import re
import subprocess
from pathlib import Path

from factory.stacks import StackProfile, is_test_path
from factory.supersede import relevant_sources

MAX_FILES = 4
MAX_CHARS = 8_000
WINDOW = 6  # lines kept before and after each matching line
MIN_WORD = 3  # shorter words ("a", "to", "of") never form an identifier
MAX_IDENTIFIERS = 60
HEADING = "## Source the problem names (excerpts)"

_STOP = {
    "the", "and", "for", "from", "with", "that", "this", "when", "then", "than", "into", "onto", "page", "after",
    "before", "should", "would", "could", "will", "shall", "must", "can", "not", "are", "was", "were", "has", "have",
    "its", "their", "them", "they", "you", "your", "our", "any", "all", "each", "every", "default", "existing",
    "first", "time", "keep", "show", "make", "change", "changes", "instead", "also", "only", "same", "new", "user",
    "users",
}
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9]*")
_BACKTICK = re.compile(r"`([A-Za-z_$][\w$.]*)`")


def problem_identifiers(text: str) -> list[str]:
    """Identifier spellings the problem implies, most specific first: backticked names, then joined word pairs."""
    named = [m.group(1).split(".")[-1] for m in _BACKTICK.finditer(text)]
    words = [w.lower() for w in _WORD.findall(text)]
    pairs = []
    for a, b in zip(words, words[1:]):
        if len(a) < MIN_WORD or len(b) < MIN_WORD or a in _STOP or b in _STOP or a == b:
            continue
        pairs += [a + b[0].upper() + b[1:], f"{a}_{b}"]
    out: list[str] = []
    for ident in [*named, *pairs]:
        if ident and ident not in out:
            out.append(ident)
    return out[:MAX_IDENTIFIERS]


def _tracked_sources(repo: Path, profile: StackProfile) -> set[str]:
    exts = tuple(profile.source_exts) or (".js", ".jsx", ".ts", ".tsx")
    try:
        listed = subprocess.run(["git", "ls-files", "-z"], cwd=repo, capture_output=True, text=True,
                                encoding="utf-8", errors="replace", check=False).stdout
    except OSError:
        return set()
    return {p for p in listed.split("\0") if p.endswith(exts) and not is_test_path(profile, p)
            and not any(p.startswith(x) for x in profile.excludes)}


def _grep(repo: Path, identifiers: list[str]) -> dict[str, list[tuple[int, str]]]:
    """{path: [(line number, line)]} of tracked files where an identifier appears as a whole word, any case."""
    if not identifiers:
        return {}
    cmd = ["git", "grep", "-n", "-i", "-w", "-I", "-F"]
    for ident in identifiers:
        cmd += ["-e", ident]
    try:
        out = subprocess.run(cmd, cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace",
                             check=False).stdout
    except OSError:
        return {}
    hits: dict[str, list[tuple[int, str]]] = {}
    for line in out.splitlines():
        path, _, rest = line.partition(":")
        number, _, body = rest.partition(":")
        if number.isdigit():
            hits.setdefault(path, []).append((int(number), body))
    return hits


def _defines(lines: list[tuple[int, str]], identifiers: list[str]) -> bool:
    """True when a matching line assigns or declares the identifier (`x: ...`, `x = ...`), not only reads it."""
    pattern = re.compile(r"\b(?:" + "|".join(re.escape(i) for i in identifiers) + r")\b\s*(?::|=(?!=))", re.I)
    return any(pattern.search(body) for _, body in lines)


def find_sources(repo: Path, text: str, profile: StackProfile) -> dict[str, list[int]]:
    """{path: matching line numbers} for at most MAX_FILES files, most relevant first. Line list empty = whole file."""
    repo = Path(repo)
    sources = _tracked_sources(repo, profile)
    identifiers = problem_identifiers(text)
    hits = {p: lines for p, lines in _grep(repo, identifiers).items() if p in sources}
    low = text.lower()
    named = [p for p in sorted(sources) if p.lower() in low]  # a path written out in the problem
    ranked = sorted(hits, key=lambda p: (not _defines(hits[p], identifiers), -len(hits[p]), p))
    chosen: dict[str, list[int]] = {}
    for path in [*named, *ranked]:
        if len(chosen) < MAX_FILES and path not in chosen:
            chosen[path] = [n for n, _ in hits.get(path, [])]
    if len(chosen) < MAX_FILES:  # nothing better: files whose name is a word of the problem
        for path in relevant_sources(repo, text, profile):
            if len(chosen) < MAX_FILES and path not in chosen:
                chosen[path] = []
    return chosen


def _excerpt(body: str, numbers: list[int]) -> str:
    lines = body.splitlines()
    if not numbers:
        return body
    keep: set[int] = set()
    for n in numbers:
        keep.update(range(max(1, n - WINDOW), min(len(lines), n + WINDOW) + 1))
    out, last = [], 0
    for n in sorted(keep):
        if n != last + 1:  # lines left out, the file's first lines included
            out.append("...")
        out.append(f"{n}: {lines[n - 1]}")
        last = n
    if last < len(lines):
        out.append("...")
    return "\n".join(out)


def render(repo: Path, chosen: dict[str, list[int]]) -> str:
    """The excerpts as one markdown section, at most MAX_CHARS characters; "" when nothing was found."""
    parts, left = [], MAX_CHARS
    for rel, numbers in chosen.items():
        if left <= 0:
            break
        try:
            body = (Path(repo) / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        block = f"--- {rel}\n{_excerpt(body, numbers)}"[:left]
        left -= len(block)
        parts.append(block)
    return f"{HEADING}\n\n" + "\n\n".join(parts) if parts else ""


def source_excerpts(repo: Path, text: str, profile: StackProfile | None) -> str:
    """The section to append to the Manager's repository context; "" when nothing is found or anything fails."""
    if profile is None:
        return ""
    try:
        return render(repo, find_sources(repo, text, profile))
    except Exception:  # an aid to planning: never the reason a run stops
        return ""
