"""Codebase analyst: tree + symbol index, plus one cheap summary call, cached by HEAD sha and stack.

Also collects the rules files a repo (and the factory's own rules/ folder) hands to the agents, and
picks one existing test file as a style example for the Test Writer.
"""

import ast
import re
import subprocess
from pathlib import Path, PurePosixPath

from factory import prompts
from factory.llm import LLMClient
from factory.standards import find_sunset_package
from factory.stacks import (
    SPEC_SUFFIX,
    StackProfile,
    count_test_decls,
    is_dependency_file,
    is_test_path,
)
from factory.workspace import head

MAX_INDEX_LINES = 300
MAX_SOURCE_BYTES = 500_000  # larger files are skipped by the symbol index
MAX_SYMBOL_CHARS = 160  # one index line; a whole-line match can be a long one-liner
RULES_CAP_CHARS = 12_000
RULES_PATTERNS = [
    "AGENTS.md",
    "CLAUDE.md",
    ".cursorrules",
    ".cursor/rules/**",
    ".github/copilot-instructions.md",
    "CONTRIBUTING.md",
    "**/SKILL.md",
    "skills/**",
    "docs/**/*standard*",
    "docs/**/*guideline*",
]
_RULES_TRUNCATED = "[rules truncated]"
_SKIP_DIRS = {".git", "node_modules", "target", "build", "dist", "__pycache__", ".venv", "venv", ".gradle", "bin", "obj"}


def _git_files(repo: Path) -> list[str]:
    out = subprocess.run(
        ["git", "-c", "core.quotepath=off", "ls-files", "-z"],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    ).stdout
    return sorted(f for f in out.split("\0") if f)


def _walk_files(repo: Path) -> list[str]:
    """Fallback for a directory that is not a git repo: every file, minus build and vendor folders."""
    found: list[str] = []
    for path in repo.rglob("*"):
        rel = path.relative_to(repo)
        if path.is_file() and not _SKIP_DIRS.intersection(rel.parts[:-1]):
            found.append(rel.as_posix())
    return sorted(found)


def _repo_files(repo: Path) -> list[str]:
    try:
        return _git_files(repo)
    except (subprocess.CalledProcessError, OSError):
        return _walk_files(repo) if repo.is_dir() else []


def _signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    returns = f" -> {ast.unparse(node.returns)}" if node.returns else ""
    return f"{prefix} {node.name}({ast.unparse(node.args)}){returns}"


def _is_public(name: str) -> bool:
    return not name.startswith("_")


def _file_symbols(tree: ast.Module) -> list[str]:
    lines: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and _is_public(node.name):
            bases = f"({', '.join(ast.unparse(b) for b in node.bases)})" if node.bases else ""
            lines.append(f"  class {node.name}{bases}")
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
                    _is_public(sub.name) or sub.name == "__init__"
                ):
                    lines.append(f"    {_signature(sub)}")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and _is_public(node.name):
            lines.append(f"  {_signature(node)}")
    return lines


def _regex_symbols(source: str, patterns: list[re.Pattern[str]]) -> list[str]:
    """Lines of `source` that a symbol pattern matches (group 1, whitespace-collapsed); first pattern wins.

    A pattern without a group (a guessed setup may have one) gives the whole line, cut to MAX_SYMBOL_CHARS."""
    lines: list[str] = []
    for line in source.splitlines():
        for pattern in patterns:
            match = pattern.search(line)
            if match:
                text = match.group(1) if pattern.groups else line
                lines.append("  " + " ".join((text or "").split())[:MAX_SYMBOL_CHARS])
                break
    return lines


def _compiled(patterns: list[str]) -> list[re.Pattern[str]]:
    """The patterns that compile; a bad one in a guessed setup loses its symbols, not the run."""
    out: list[re.Pattern[str]] = []
    for pattern in patterns:
        try:
            out.append(re.compile(pattern))
        except re.error:
            continue
    return out


def _symbol_index(repo: Path, files: list[str], profile: StackProfile) -> tuple[list[str], list[str]]:
    index: list[str] = []
    skipped: list[str] = []
    use_ast = profile.source_exts == [".py"]
    patterns = [] if use_ast else _compiled(profile.symbol_patterns)
    if not use_ast and not patterns:
        return index, skipped
    exts = tuple(profile.source_exts)
    for rel in files:
        if not rel.endswith(exts) or is_test_path(profile, rel):
            continue
        try:
            if (repo / rel).stat().st_size > MAX_SOURCE_BYTES:
                continue
            source = (repo / rel).read_text(encoding="utf-8", errors="replace")
            symbols = _file_symbols(ast.parse(source)) if use_ast else _regex_symbols(source, patterns)
        except (SyntaxError, ValueError, OSError):
            skipped.append(rel)
            continue
        if symbols:
            index.append(f"{rel}:")
            index.extend(symbols)
    if len(index) > MAX_INDEX_LINES:
        index = [*index[:MAX_INDEX_LINES], "... (index truncated)"]
    return index, skipped


def _glob_regex(pattern: str) -> re.Pattern[str]:
    """Glob to regex: `**/` is any directories (or none), `**` anything, `*` and `?` stay inside a segment."""
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out) + r"\Z", re.IGNORECASE)


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None


# A rule file that starts with this line applies only to a repo whose dependency files name NAME (run 20261211-222201:
# the Sunset UI rules sent a repo without Sunset to a private package registry and broke its build).
_SUNSET_PACKAGE_PLACEHOLDER = "{{SUNSET_PACKAGE}}"  # in a rules file: the Sunset UI package name the repo uses
_ONLY_IF_USES = re.compile(r"^\s*<!--\s*factory:\s*only-if-repo-uses\s+(\S+)\s*-->", re.IGNORECASE)


def _repo_uses(repo: Path, files: list[str], name: str) -> bool:
    """True when a dependency file of the repo (package.json, pom.xml, ...) mentions `name`."""
    for rel in files:
        if is_dependency_file(PurePosixPath(rel).name):
            text = _read_text(repo / rel)
            if text and name in text:
                return True
    return False


def collect_rules(repo: Path, rules_dir: Path | None) -> str:
    """Rules text for the agents: the factory's rules_dir files first (except its top-level README.md), then the repo's rules files."""
    blocks: list[tuple[str, str]] = []
    if rules_dir is not None and Path(rules_dir).is_dir():
        for path in sorted(Path(rules_dir).rglob("*")):
            if path.parent == Path(rules_dir) and path.name.lower() == "readme.md":
                continue  # the folder's own how-to, not a rule
            text = _read_text(path) if path.is_file() else None
            if text:
                blocks.append((f"{Path(rules_dir).name}/{path.relative_to(rules_dir).as_posix()}", text))
    files = _repo_files(Path(repo))
    kept = []
    for rel, text in blocks:
        condition = _ONLY_IF_USES.match(text)
        if condition and not _repo_uses(Path(repo), files, condition.group(1)):
            continue  # the rule is about a library this repo does not use
        kept.append((rel, text))
    package = find_sunset_package(Path(repo)) or "sunset-ui"
    blocks = [(rel, text.replace(_SUNSET_PACKAGE_PLACEHOLDER, package)) for rel, text in kept]
    seen: set[str] = set()
    for pattern in RULES_PATTERNS:
        regex = _glob_regex(pattern)
        for rel in files:
            if rel in seen or not regex.match(rel) or rel.endswith(SPEC_SUFFIX):  # an old plan is not a rule
                continue
            seen.add(rel)
            text = _read_text(Path(repo) / rel)
            if text:
                blocks.append((rel, text))
    out = ""
    for rel, text in blocks:
        block = f"### {rel}\n{text}\n\n"
        if len(out) + len(block) > RULES_CAP_CHARS:
            room = max(RULES_CAP_CHARS - len(out), 0)
            return (out + block[:room]).rstrip() + f"\n{_RULES_TRUNCATED}\n"
        out += block
    return out.rstrip()


def _shared_folders(a: str, b: str) -> int:
    """How many leading folders two repo paths have in common."""
    count = 0
    for x, y in zip(a.split("/")[:-1], b.split("/")[:-1]):
        if x != y:
            break
        count += 1
    return count


def example_test(repo: Path, profile: StackProfile, max_lines: int = 60, near: list[str] | None = None) -> str:
    """Path and first lines of the smallest existing test file that declares tests; "" if there is none.

    With `near` (the files a feature changes), a test file sharing more leading folders with one of them
    comes first, so the example is from the same package: in a repo with a CommonJS server/ and an
    ES-module client/, a client feature gets a client test to copy.
    """
    exts = tuple(profile.source_exts)
    candidates: list[tuple[int, str, str]] = []
    for rel in _repo_files(Path(repo)):
        if not rel.endswith(exts) or not is_test_path(profile, rel):
            continue
        try:
            size = (Path(repo) / rel).stat().st_size
        except OSError:
            continue
        text = _read_text(Path(repo) / rel) if size <= MAX_SOURCE_BYTES else None
        if text:
            candidates.append((size, rel, text))
    if not candidates:
        return ""
    declaring = [c for c in candidates if count_test_decls(profile, c[2]) > 0]
    pool = declaring or candidates
    if near:
        def closeness(c: tuple[int, str, str]) -> int:
            return max(_shared_folders(c[1], f) for f in near)
        best = max(closeness(c) for c in pool)
        pool = [c for c in pool if closeness(c) == best]
    _, rel, text = min(pool)
    return rel + "\n" + "\n".join(text.splitlines()[:max_lines])


MAX_RELATED_TESTS = 3  # existing test files shown to the Test Writer beside the example
MAX_RELATED_CHARS = 6000  # one of them
_IDENT = re.compile(r"[A-Za-z_$][\w$]*")


def _terms(files: list[str], contract: list[str]) -> dict[str, int]:
    """Words that name what a feature touches, with a weight: file stems and code-like identifiers (camelCase,
    snake_case) are specific (2); a plain word such as "Tasks" also names UI text, so it counts less (1)."""
    terms: dict[str, int] = {}
    for rel in files:
        stem = PurePosixPath(rel).stem.split(".")[0]
        if len(stem) >= 4 and stem.lower() not in {"index", "main", "utils", "types", "style", "styles"}:
            terms[stem] = 2
    for entry in contract:
        if "/" in entry or entry.count(".") == 1 and " " not in entry:
            continue  # a path: its stem came in through `files` or names nothing a test would import
        for word in _IDENT.findall(entry):
            if len(word) < 4:
                continue
            specific = "_" in word or any(c.isupper() for c in word[1:])
            terms.setdefault(word, 2 if specific else 1)
    return terms


def related_tests(repo: Path, profile: StackProfile, files: list[str], contract: list[str],
                  skip: str = "") -> str:
    """The existing test files that check what a feature touches, for the Test Writer: they record behaviour the
    feature must keep. Run 20261212-005002: a new test expected a link order that 12 existing tests forbid, and
    the Test Writer never saw them. A file needs a specific term (a file stem or identifier) or two plain words."""
    terms = _terms(files + [c for c in contract if "/" in c], contract)
    if not terms:
        return ""
    exts = tuple(profile.source_exts)
    scored: list[tuple[int, str, str]] = []
    for rel in _repo_files(Path(repo)):
        if rel == skip or not rel.endswith(exts) or not is_test_path(profile, rel):
            continue
        try:
            if (Path(repo) / rel).stat().st_size > MAX_SOURCE_BYTES:
                continue
        except OSError:
            continue
        text = _read_text(Path(repo) / rel)
        if not text or count_test_decls(profile, text) == 0:
            continue
        score = sum(w for t, w in terms.items() if re.search(rf"(?<![\w$]){re.escape(t)}(?![\w$])", text))
        if score >= 2:
            scored.append((score, rel, text))
    scored.sort(key=lambda c: (-c[0], c[1]))
    parts = []
    for _, rel, text in scored[:MAX_RELATED_TESTS]:
        if len(text) > MAX_RELATED_CHARS:
            text = text[:MAX_RELATED_CHARS] + "\n[file cut here]"
        parts.append(f"File: {rel}\n```\n{text}\n```")
    return "\n\n".join(parts)


def build_context(repo: Path, llm: LLMClient, cache_dir: Path, profile: StackProfile) -> str:
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", profile.name)  # an LLM-proposed name may hold "/" or ":"
    cache_file = cache_dir / f"{head(repo)}-{safe_name}.md"
    if cache_file.is_file():
        return cache_file.read_text(encoding="utf-8")

    files = _git_files(repo)
    index, skipped = _symbol_index(repo, files, profile)
    example = example_test(repo, profile)
    parts = ["## Files", *files, "", "## Symbols (public, non-test)", *index]
    if skipped:
        parts += ["", "## Could not parse (skipped)", *skipped]
    parts += ["", "## Stack", f"{profile.name}; test command: {' '.join(profile.test_cmd)}"]
    if example:
        parts += ["", "## Example test file", example]
    deterministic = "\n".join(parts)

    summary = llm.complete(
        "cheap",
        [{"role": "user", "content": prompts.load("analyst", deterministic=deterministic)}],
        agent="analyst",
    )
    result = f"{deterministic}\n\n## Conventions and test command\n{summary.strip()}\n"

    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(result, encoding="utf-8", newline="\n")
    return result
