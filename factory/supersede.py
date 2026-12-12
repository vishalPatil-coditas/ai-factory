"""Change requests that modify behaviour earlier tests check: classify, retire the old tests, plan replacements.

Without this a change such as "the discount is now 15%, not 10%" can never go green: the earlier feature's tests are in
every later baseline, the Coder may not edit tests, and the Test Writer only rewrites its own feature's tests.

The flow (deterministic except for one `planner` call):

1. `classify` asks the model (prompts/change_impact.md) whether the change is additive or modifies existing behaviour,
   and for a modification which earlier acceptance criteria and which existing test ids (from the last test run) encode
   the old behaviour. Only ids from that list are accepted; anything else is logged as ignored.
2. `retire_tests` removes exactly those tests from the run copy: a whole file when every test in it is retired, else
   the single test declaration (Python by `ast`; brace languages by bracket matching; anything it cannot locate
   unambiguously is left alone and logged). At most `supersede_max_tests` are retired; the rest are logged.
3. The suite is run once: it must not crash and no other test may disappear, else the retirement is undone.
4. The retirement is committed as `factory: retire superseded tests ...` with the ids in the message, logged as
   `tests_superseded`, and saved (`<marker>.impact.json` plus `state.superseded`) so a resume never repeats it.
5. The feature that builds the new behaviour gets the superseded criteria in its request, so its Planner and Test
   Writer write replacement tests for the new behaviour.

Because the retirement commit lands before the next feature's baseline run, the retired tests are not in that baseline
and cannot count as regressions. Everything here is best effort: a failure is logged and the change goes on additive.
"""

import ast
import json
import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from pydantic import BaseModel

from factory import prompts
from factory.fsutil import write_atomic
from factory.schemas import Feature, ManagerPlan
from factory.stacks import StackProfile, count_test_decls, is_test_path
from factory.verifier import parse_junit_files, run_tests
from factory.workspace import _git, commit_all, commit_paths, head, reset_hard

AGENT = "change_impact"
INITIAL = "problem"  # the name the initial problem statement is assessed under
MAX_IDS_IN_PROMPT = 400
MAX_CHANGE_CHARS = 12_000
MAX_TEST_CODE_CHARS = 3_000  # one old test's declaration shown to the in-loop check
MAX_FAILURE_CHARS = 800  # its failure message


class RepoEvidence(BaseModel):
    path: str = ""  # a source file of the repository, relative to its root
    snippet: str = ""  # text copied from that file


class ChangeImpact(BaseModel):
    kind: Literal["additive", "modifies", "already_satisfied", "stale_premise"]
    reason: str = ""
    superseded_criteria: list[str] = []
    superseded_tests: list[str] = []
    replacement_feature: str = ""
    evidence: str = ""  # the sentence of the change that replaces old behaviour, copied word for word
    # already_satisfied / stale_premise (the initial problem only): the problem's words about the code as it is now,
    # and the source text that shows what the code really does (runs 20261212-005002, -021214, -095008)
    problem_quote: str = ""
    repo_evidence: list[RepoEvidence] = []


@dataclass
class Retirement:
    retired: list[str] = field(default_factory=list)  # test ids removed from the tree
    files_removed: list[str] = field(default_factory=list)
    files_edited: list[str] = field(default_factory=list)
    skipped: dict[str, str] = field(default_factory=dict)  # test id -> why it was not retired


@dataclass
class ImpactInput:
    """What `assess` needs. `marker` is the `.impact.json` file that records the decision (resume reads it)."""

    name: str  # the change request's name, or "problem" for the initial problem statement
    text: str
    plan: ManagerPlan  # the features planned for this change (already renumbered)
    settings: Any
    llm: Any
    log: Any  # RunLog
    repo: Path
    run_dir: Path
    profile: StackProfile
    earlier: list[tuple[str, str, list[str]]]  # (feature id, title, acceptance criteria) of the built features
    marker: Path
    test_ids: set[str] | None = None  # None: read the last JUnit report in the run folder
    files_by_feature: dict[str, list[str]] = field(default_factory=dict)


@dataclass
class ImpactOutcome:
    plan: ManagerPlan
    sha: str = ""  # the retirement commit, "" when nothing was retired
    retired: list[str] = field(default_factory=list)
    feature: str = ""  # the feature that builds the new behaviour
    impact: ChangeImpact | None = None  # the (verified) classification, None when none was made


# ---- the classification ----

def _lines(items: list[str], empty: str = "(none)") -> str:
    return "\n".join(f"- {i}" for i in items) if items else empty


MIN_EVIDENCE_CHARS = 10


def _norm(text: str) -> str:
    return " ".join(text.replace("`", "").replace("\u201c", '"').replace("\u201d", '"').split()).lower()


# A model quoting two places of the change joins them with ";" or elides between them with "..." / "…".
_QUOTE_JOINS = re.compile(r";|\.\.\.|…")


def quoted_in(evidence: str, text: str) -> bool:
    """True when `evidence` (surrounding quotes and end punctuation ignored) appears word for word in `text`.

    Evidence that joins parts of the change with ";" or an ellipsis counts when every part appears word for word
    on its own; an invented part still fails. Together the parts must be long enough to be evidence.
    """
    norm_text = _norm(text)
    parts = [p.strip(" \"'.,;:") for p in _QUOTE_JOINS.split(_norm(evidence))]
    parts = [p for p in parts if p]
    return (bool(parts) and sum(len(p) for p in parts) >= MIN_EVIDENCE_CHARS
            and all(p in norm_text for p in parts))


PREMISE_KINDS = ("already_satisfied", "stale_premise")
MAX_SOURCE_FILES = 4
MAX_SOURCE_CHARS = 8_000
MIN_STEM_CHARS = 5  # shorter file stems ("index", "App") match too many words of a problem


def relevant_sources(repo: Path, text: str, profile: StackProfile) -> list[str]:
    """Tracked source files the text names: by path, or by a file stem that is a word of the text ("the left
    sidebar" names `Sidebar.jsx`). Test files are left out; at most MAX_SOURCE_FILES."""
    exts = tuple(profile.source_exts) or (".js", ".jsx", ".ts", ".tsx")
    files = [p for p in _git(repo, "ls-files", "-z").split("\0")
             if p.endswith(exts) and not is_test_path(profile, p) and not any(p.startswith(x) for x in profile.excludes)]
    low = text.lower()
    seq = re.findall(r"[a-z][a-z0-9]+", low)
    words = set(seq) | {a + b for a, b in zip(seq, seq[1:])}  # "focus timer" also names FocusTimer.jsx
    named = [p for p in files if p.lower() in low]
    stems = [p for p in files if p not in named and len(PurePosixPath(p).stem) >= MIN_STEM_CHARS
             and PurePosixPath(p).stem.lower() in words]
    return [*named, *sorted(stems, key=len)][:MAX_SOURCE_FILES]


def render_sources(repo: Path, paths: list[str]) -> str:
    out, left = [], MAX_SOURCE_CHARS
    for rel in paths:
        if left <= 0:
            break
        try:
            body = (repo / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        body = body[:left]
        left -= len(body)
        out.append(f"--- {rel}\n{body}")
    return "\n\n".join(out)


def evidence_found(repo: Path, evidence: list[RepoEvidence]) -> bool:
    """True when at least one snippet appears (whitespace and case ignored) in the tracked file it names."""
    tracked = set(_git(repo, "ls-files", "-z").split("\0"))
    for e in evidence:
        rel = e.path.strip()
        rel = rel[2:] if rel.startswith("./") else rel
        if not rel or rel not in tracked or len(_norm(e.snippet)) < MIN_EVIDENCE_CHARS:
            continue
        try:
            body = (repo / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if _norm(e.snippet) in _norm(body):
            return True
    return False


def check_premise(impact: ChangeImpact, text: str, repo: Path, initial: bool) -> tuple[ChangeImpact, str]:
    """An `already_satisfied` / `stale_premise` answer stands only with proof: source text found in the file it
    names, and for `stale_premise` also the problem's own words. Anything else is a guess: the change is additive."""
    if impact.kind not in PREMISE_KINDS:
        return impact, ""
    why = ""
    if not initial:
        why = "only the problem statement is checked against the code"
    elif not evidence_found(repo, impact.repo_evidence):
        why = "no quoted source text was found in the file it names"
    elif impact.kind == "stale_premise" and not quoted_in(impact.problem_quote, text):
        why = "the quote was not found in the problem"
    if not why:
        return impact, ""
    return ChangeImpact(kind="additive", reason=f"downgraded from {impact.kind}, {why}: {impact.reason}"), why


def classify(change: str, planned: list[Feature], earlier: list[tuple[str, str, list[str]]],
             tests_by_group: dict[str, list[str]], llm, retries: int, sources: str = "") -> ChangeImpact:
    if len(change) > MAX_CHANGE_CHARS:
        change = change[:MAX_CHANGE_CHARS] + "\n[... truncated ...]"
    planned_text = "\n".join(f"- {f.id}: {f.title}: {' '.join(f.description.split())[:300]}" for f in planned)
    criteria = "\n".join(f"{fid}: {title}\n{_lines(crit)}" for fid, title, crit in earlier) or "(none)"
    shown, groups = 0, []
    for group, ids in tests_by_group.items():
        take = ids[:max(0, MAX_IDS_IN_PROMPT - shown)]
        shown += len(take)
        more = f"\n- ... {len(ids) - len(take)} more not shown" if len(take) < len(ids) else ""
        groups.append(f"{group}:\n{_lines(take)}{more}")
    prompt = prompts.load("change_impact", change=change.strip(), planned=planned_text or "(none)", criteria=criteria,
                          tests="\n".join(groups) or "(none)", sources=sources.strip() or "(none)", schema=json.dumps(ChangeImpact.model_json_schema()))
    return llm.complete_json("planner", [{"role": "user", "content": prompt}], ChangeImpact, agent=AGENT,
                             retries=retries)


# ---- test ids and the files that hold them ----

def tracked_test_files(repo: Path, profile: StackProfile) -> list[str]:
    out = _git(repo, "ls-files", "-z")
    return sorted(p for p in out.split("\0") if p and is_test_path(profile, p))


def owning_files(test_id: str, files: list[str]) -> set[str]:
    from factory.orchestrator import _owning_files  # one definition of "which file holds this test id"

    return _owning_files(test_id, files)


def last_test_ids(run_dir: Path) -> set[str] | None:
    """Test ids of the newest JUnit report in the run folder (any feature's or the stack baseline's); None if none."""
    reports = [p for p in [*Path(run_dir).glob("junit/**/*.xml"), *Path(run_dir).glob("baseline-junit/*.xml")]
               if p.is_file() and p.stat().st_size > 0]
    for path in sorted(reports, key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            passed, failed, _ = parse_junit_files([path])
        except Exception:
            continue
        if passed or failed:
            return passed | failed
    return None


def current_test_ids(inp: ImpactInput) -> set[str]:
    """The known ids that a tracked test file still holds (stale ids of removed files are dropped)."""
    ids = inp.test_ids if inp.test_ids is not None else last_test_ids(inp.run_dir)
    if ids is None:
        result = run_tests(inp.repo, inp.profile, inp.run_dir / "junit" / "_impact" / f"{inp.name}-ids.xml",
                           inp.settings.test_timeout_s)
        ids = set() if result.crashed else result.ids
    files = tracked_test_files(inp.repo, inp.profile)
    return {i for i in ids if owning_files(i, files)}


def group_ids(ids: set[str], files_by_feature: dict[str, list[str]], files: list[str]) -> dict[str, list[str]]:
    """Ids grouped by the feature whose test files hold them; the rest are the repository's own tests."""
    owner_of = {rel: fid for fid, rels in files_by_feature.items() for rel in rels}
    groups: dict[str, list[str]] = {}
    for test_id in sorted(ids):
        fids = {owner_of[rel] for rel in owning_files(test_id, files) if rel in owner_of}
        key = f"tests written for {sorted(fids)[0]}" if len(fids) == 1 else "the repository's own tests"
        groups.setdefault(key, []).append(test_id)
    return dict(sorted(groups.items(), key=lambda kv: kv[0] == "the repository's own tests"))


# ---- removing test declarations ----

_PARAMS = re.compile(r"[\[(].*$")


def _base_name(test_id: str) -> str:
    """The declared name a test id comes from: `test_x[1]` -> `test_x`, `addsItem()` -> `addsItem`, `m::t` -> `t`."""
    name = test_id.split("::", 1)[-1]
    name = name.rsplit("::", 1)[-1]
    name = _PARAMS.sub("", name).strip()
    if " " not in name and "." in name:  # dotted C# / Java display names
        name = name.rsplit(".", 1)[-1]
    return name


def _python_classes(test_id: str, rel: str) -> list[str]:
    owner = test_id.split("::", 1)[0].replace("\\", "/")
    if owner.endswith(".py") or "/" in owner:  # a file-path classname: classes follow as extra :: parts
        parts = test_id.split("::")[1:-1]
        return [p for p in parts if p]
    parts = owner.split(".")
    stem = PurePosixPath(rel).stem
    idx = max((i for i, p in enumerate(parts) if p == stem), default=-1)
    return parts[idx + 1:] if idx >= 0 else []


def _remove_python(text: str, classes: list[str], func: str) -> str | None:
    """The source without `func` (inside `classes`), decorators included; None when it is not found exactly once."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None
    body: list[ast.stmt] = tree.body
    holder: ast.ClassDef | None = None
    for cls in classes:
        found = [n for n in body if isinstance(n, ast.ClassDef) and n.name == cls]
        if len(found) != 1:
            return None
        holder, body = found[0], found[0].body
    nodes = [n for n in body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == func]
    if len(nodes) != 1:
        return None
    node = nodes[0]
    start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
    end = node.end_lineno or node.lineno
    lines = text.splitlines(keepends=True)
    filler = [" " * node.col_offset + "pass\n"] if holder is not None and len(body) == 1 else []
    new = "".join(lines[:start - 1] + filler + lines[end:])
    try:
        ast.parse(new)
    except SyntaxError:
        return None
    return new


def _skip_literal(text: str, i: int) -> int:
    """Index just past the string literal or comment starting at `i`, or `i` when there is none."""
    two = text[i:i + 2]
    if two == "//":
        end = text.find("\n", i)
        return len(text) if end < 0 else end
    if two == "/*":
        end = text.find("*/", i + 2)
        return len(text) if end < 0 else end + 2
    ch = text[i]
    if ch in "'\"`":
        j = i + 1
        while j < len(text):
            if text[j] == "\\":
                j += 2
                continue
            if text[j] == ch:
                return j + 1
            if text[j] == "\n" and ch != "`":
                return j
            j += 1
        return len(text)
    return i


def _match_close(text: str, i: int, open_ch: str, close_ch: str) -> int | None:
    """Index of the bracket that closes the one at `i`, skipping strings and comments."""
    depth = 0
    while i < len(text):
        skipped = _skip_literal(text, i)
        if skipped != i:
            i = skipped
            continue
        if text[i] == open_ch:
            depth += 1
        elif text[i] == close_ch:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return None


def _cut(text: str, start: int, end: int) -> str:
    """Remove [start, end) widened to whole lines, plus an optional `;` and the newline after it."""
    line_start = text.rfind("\n", 0, start) + 1
    rest = end
    while rest < len(text) and text[rest] in " \t;,":
        rest += 1
    if rest < len(text) and text[rest] == "\n":
        rest += 1
    return text[:line_start] + text[rest:]


_JS_CALL = re.compile(r"""(?<![\w.$])(?:it|test)(?:\.\w+)?\s*\(\s*(['"`])((?:\\.|(?!\1).)*)\1""")


def _remove_js(text: str, name: str) -> str | None:
    """Remove the `it(...)` / `test(...)` call whose title the test id ends with (the longest such title, once)."""
    hits = [(m, m.group(2)) for m in _JS_CALL.finditer(text)
            if name == m.group(2) or name.endswith(" " + m.group(2)) or name.endswith(" > " + m.group(2))]
    if not hits:
        return None
    longest = max(len(title) for _, title in hits)
    hits = [h for h in hits if len(h[1]) == longest]
    if len(hits) != 1:
        return None
    match = hits[0][0]
    paren = text.index("(", match.start())
    close = _match_close(text, paren, "(", ")")
    return None if close is None else _cut(text, match.start(), close + 1)


_ANNOTATION = re.compile(r"^\s*(?:@|#\[|\[)")


def _remove_braced(text: str, name: str) -> str | None:
    """Remove the method / function declared as `name(...) {...}` with its annotations (Java, Kotlin, C#, Go, Rust)."""
    decl = re.compile(r"(?m)^[ \t]*(?:[\w<>\[\],.?:*&' ]+\s)?" + re.escape(name) + r"\s*\(")
    found = []
    for m in decl.finditer(text):
        brace = text.find("{", m.end())
        semi = text.find(";", m.end())
        if brace >= 0 and (semi < 0 or brace < semi):
            found.append((m, brace))
    if len(found) != 1:
        return None
    match, brace = found[0]
    close = _match_close(text, brace, "{", "}")
    if close is None:
        return None
    start = match.start()
    lines_before = text[:start].splitlines(keepends=True)
    while lines_before and _ANNOTATION.match(lines_before[-1]):
        start -= len(lines_before.pop())
    return _cut(text, start, close + 1)


def remove_declaration(rel: str, text: str, test_id: str) -> str | None:
    suffix = PurePosixPath(rel).suffix
    if suffix == ".py":
        return _remove_python(text, _python_classes(test_id, rel), _base_name(test_id))
    if suffix in (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"):
        return _remove_js(text, test_id.split("::", 1)[-1].strip())
    if suffix in (".java", ".kt", ".cs", ".go", ".rs", ".scala", ".swift"):
        return _remove_braced(text, _base_name(test_id))
    return None


def _holders(repo: Path, test_id: str, files: list[str], texts: dict[str, str]) -> set[str]:
    """The files that hold a test id. When its owner part fits several files (node --test reports every test under
    the class name "test"), the one file whose text declares the test, if exactly one does."""
    owners = owning_files(test_id, files)
    if len(owners) < 2:
        return owners
    declaring = set()
    for rel in owners:
        if rel not in texts:
            try:
                texts[rel] = (repo / rel).read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                texts[rel] = ""
        if remove_declaration(rel, texts[rel], test_id) is not None:
            declaring.add(rel)
    return declaring if len(declaring) == 1 else owners


def retire_tests(repo: Path, profile: StackProfile, ids: list[str], known: set[str]) -> Retirement:
    """Remove the named tests from the working tree (no commit). A file whose every known test is named is deleted; a
    parametrised test is removed only when all its cases are named."""
    out = Retirement()
    files = tracked_test_files(repo, profile)
    texts: dict[str, str] = {}
    by_file: dict[str, list[str]] = {}
    for test_id in ids:
        owners = _holders(repo, test_id, files, texts)
        if len(owners) != 1:
            out.skipped[test_id] = "no test file holds it" if not owners else "more than one file could hold it"
            continue
        by_file.setdefault(owners.pop(), []).append(test_id)
    for rel, named in sorted(by_file.items()):
        in_file = {i for i in known if rel in _holders(repo, i, files, texts)} | set(named)
        path = repo / rel
        if in_file <= set(named):
            path.unlink(missing_ok=True)
            out.files_removed.append(rel)
            out.retired += sorted(named)
            continue
        text = path.read_text(encoding="utf-8")
        done: list[str] = []
        for test_id in sorted(named):
            if test_id in done:
                continue
            siblings = {i for i in in_file if _base_name(i) == _base_name(test_id)
                        and _python_classes(i, rel) == _python_classes(test_id, rel)}
            if not siblings <= set(named):  # e.g. one case of a parametrised test: removing it would take the rest
                out.skipped[test_id] = "other cases of the same test were not named"
                continue
            new = remove_declaration(rel, text, test_id)
            if new is None:
                out.skipped[test_id] = "its declaration could not be located exactly once"
                continue
            text = new
            done += sorted(siblings & set(named))
        if not done:
            continue
        if count_test_decls(profile, text) == 0:
            path.unlink(missing_ok=True)
            out.files_removed.append(rel)
        else:
            path.write_text(text, encoding="utf-8", newline="\n")
            out.files_edited.append(rel)
        out.retired += done
    return out


# ---- the whole step ----

def augment(plan: ManagerPlan, impact: ChangeImpact, retired: list[str]) -> tuple[ManagerPlan, str]:
    """Give the feature that builds the new behaviour the superseded criteria, so it writes replacement tests."""
    ids = [f.id for f in plan.features]
    target = impact.replacement_feature if impact.replacement_feature in ids else ids[0]
    old = impact.superseded_criteria
    note = ["", "## Replaces earlier behaviour",
            f"This changes behaviour that was built earlier: {impact.reason.strip() or 'see the criteria below'}"]
    if old:
        note += ["No longer valid (do not keep or test the old behaviour):", *(f"- {c}" for c in old)]
    if retired:
        note += ["The tests of the old behaviour were removed by the factory: " + ", ".join(retired[:20])
                 + (f" and {len(retired) - 20} more" if len(retired) > 20 else ""),
                 "Write replacement tests that check the NEW behaviour."]
    criterion = ("Replacement tests check the new behaviour that replaces: " + "; ".join(old))[:500] if old else \
        "Replacement tests check the new behaviour this change asks for"
    features = []
    for f in plan.features:
        if f.id == target:
            f = f.model_copy(update={"description": f.description.rstrip() + "\n" + "\n".join(note),
                                     "acceptance_criteria": [*f.acceptance_criteria, criterion]})
        features.append(f)
    return plan.model_copy(update={"features": features}), target


def _commit_message(name: str, retired: list[str], reason: str) -> str:
    head_line = f"factory: retire {len(retired)} superseded test(s) for {name}"
    body = [f"Reason: {' '.join(reason.split())[:300] or 'the change modifies tested behaviour'}", "",
            "Retired tests:", *(f"- {i}" for i in retired)]
    return head_line + "\n\n" + "\n".join(body)


def assess(inp: ImpactInput) -> ImpactOutcome:
    """Classify the change; for a modification retire the named tests (capped, verified, committed) and point the
    replacement feature at the superseded criteria. Raises only on a model or git failure (the caller logs it)."""
    settings, log = inp.settings, inp.log
    if inp.marker.exists():  # decided before a crash or a stop: never classify or retire twice
        saved = json.loads(inp.marker.read_text(encoding="utf-8"))
        impact = ChangeImpact.model_validate(saved["impact"])
        if impact.kind != "modifies":
            return ImpactOutcome(inp.plan, impact=impact)
        plan, target = augment(inp.plan, impact, saved.get("retired") or [])
        return ImpactOutcome(plan, saved.get("sha", ""), saved.get("retired") or [], target, impact)

    known = current_test_ids(inp)
    if not known:
        log.log(AGENT, "change_impact", name=inp.name, impact="additive", reason="no existing tests", llm=False)
        write_atomic(inp.marker, json.dumps({"impact": ChangeImpact(kind="additive").model_dump()}, indent=2))
        return ImpactOutcome(inp.plan)
    files = tracked_test_files(inp.repo, inp.profile)
    named_text = inp.text + "\n" + "\n".join(f"{f.title} {f.description}" for f in inp.plan.features)
    sources = render_sources(inp.repo, relevant_sources(inp.repo, named_text, inp.profile)) if inp.name == INITIAL else ""
    impact = classify(inp.text, inp.plan.features, inp.earlier, group_ids(known, inp.files_by_feature, files),
                      inp.llm, settings.json_retries, sources)
    impact, premise_downgrade = check_premise(impact, inp.text, inp.repo, inp.name == INITIAL)
    downgraded = ""
    if impact.kind == "modifies" and not quoted_in(impact.evidence, inp.text):
        # a "modifies" must point at the words that replace old behaviour; without them it is a guess that would
        # delete valid tests, so the change is treated as additive
        downgraded = impact.evidence[:300] or "(none given)"
        impact = ChangeImpact(kind="additive", reason=f"downgraded, quote not found in the change: {impact.reason}")
    named = list(dict.fromkeys(impact.superseded_tests))
    valid = [i for i in named if i in known]
    ignored = [i for i in named if i not in known]
    log.log(AGENT, "change_impact", name=inp.name, impact=impact.kind, reason=impact.reason[:300],
            superseded_criteria=impact.superseded_criteria[:20], superseded_tests=valid[:50], ignored=ignored[:50],
            replacement_feature=impact.replacement_feature, **({"downgraded_evidence": downgraded} if downgraded else {}),
            **({"premise_downgraded": premise_downgrade} if premise_downgrade else {}),
            **({"problem_quote": impact.problem_quote[:300],
                "repo_evidence": [e.model_dump() for e in impact.repo_evidence[:3]]}
               if impact.kind in PREMISE_KINDS else {}))
    record: dict[str, Any] = {"impact": impact.model_dump(), "retired": [], "sha": ""}
    if impact.kind != "modifies":
        write_atomic(inp.marker, json.dumps(record, indent=2))
        return ImpactOutcome(inp.plan, impact=impact)

    # the original problem retires the repository's own tests, written by its maintainers: a tighter cap
    cap = max(0, settings.supersede_initial_max_tests if inp.name == INITIAL else settings.supersede_max_tests)
    over = valid[cap:]
    if over:
        log.log(AGENT, "tests_supersede_capped", name=inp.name, cap=cap, not_retired=over[:100])
    start = head(inp.repo)
    retirement = retire_tests(inp.repo, inp.profile, valid[:cap], known) if valid[:cap] else Retirement()
    if retirement.skipped:
        log.log(AGENT, "tests_supersede_failed", name=inp.name, tests=dict(list(retirement.skipped.items())[:50]),
                reason="not retired")
    sha = ""
    if retirement.retired:
        check = run_tests(inp.repo, inp.profile, inp.run_dir / "junit" / "_impact" / f"{inp.name}.xml",
                          settings.test_timeout_s)
        gone = known - set(retirement.retired) - check.ids
        if check.crashed or gone:
            reset_hard(inp.repo, start)
            why = "the suite crashed after the retirement" if check.crashed else \
                "other tests disappeared: " + ", ".join(sorted(gone)[:20])
            log.log(AGENT, "tests_supersede_failed", name=inp.name, tests=retirement.retired[:50], reason=why)
            retirement = Retirement(skipped={i: why for i in retirement.retired})
        else:
            sha = commit_all(inp.repo, _commit_message(inp.name, retirement.retired, impact.reason))
            reset_hard(inp.repo, sha)  # run by-products out of the tree
            log.log(AGENT, "tests_superseded", name=inp.name, tests=retirement.retired, reason=impact.reason[:300],
                    criteria=impact.superseded_criteria[:20], files_removed=retirement.files_removed,
                    files_edited=retirement.files_edited, sha=sha)
    plan, target = augment(inp.plan, impact, retirement.retired)
    record.update(retired=retirement.retired, sha=sha, feature=target)
    write_atomic(inp.marker, json.dumps(record, indent=2))
    return ImpactOutcome(plan, sha, retirement.retired, target, impact)


# ---- in the fix loop: old tests that only the change breaks ----
#
# The check before the features sees test NAMES only. A test whose name does not say what it asserts (run
# 20261211-215348: "AC2: each navItem has correct navigation path" also pinned the old order) is then kept, fails as
# soon as the Coder makes the change, and every loop is reverted. When a loop's new tests all pass and only tests that
# passed before fail, the factory shows the model those tests' code once per feature. A test it says the change
# replaces (backed by a word-for-word quote of the problem or a change request) is retired in its own commit.

def request_texts(run_dir: Path) -> str:
    """The problem statement and every change request of the run: what an evidence quote must come from."""
    parts = []
    for path in [run_dir / "problem.md", *sorted((run_dir / "changes").glob("cr-*.md"))]:
        try:
            parts.append(path.read_text(encoding="utf-8"))
        except OSError:
            continue
    return "\n\n".join(parts)


def _declaration(rel: str, text: str, test_id: str) -> str | None:
    """The source of the test `test_id` declares in `text`: the span `remove_declaration` would cut."""
    rest = remove_declaration(rel, text, test_id)
    if rest is None:
        return None
    start = 0
    while start < len(rest) and text[start] == rest[start]:
        start += 1
    end = 0
    while end < len(rest) - start and text[-1 - end] == rest[-1 - end]:
        end += 1
    return text[start:len(text) - end].strip()


@dataclass
class Reassessment:
    retirement: Retirement
    sha: str = ""  # the commit that retired them; "" when nothing was retired
    asked: list[str] = field(default_factory=list)
    reason: str = ""


def reassess_regressions(repo: Path, profile: StackProfile, run_dir: Path, feature_id: str, request: str,
                         failures: dict[str, str], known: set[str], llm, settings, log) -> Reassessment:
    """Ask whether the change replaces what these failing old tests check; retire those it does, in one commit of
    the test files only (the Coder's change stays uncommitted). Nothing is retired without a quote of the change."""
    files = tracked_test_files(repo, profile)
    texts: dict[str, str] = {}
    shown: list[str] = []
    blocks: list[str] = []
    for test_id, detail in sorted(failures.items()):
        owners = _holders(repo, test_id, files, texts)
        if len(owners) != 1:
            continue
        rel = next(iter(owners))
        code = _declaration(rel, texts.get(rel) or (repo / rel).read_text(encoding="utf-8"), test_id)
        if not code:
            continue
        shown.append(test_id)
        blocks.append(f"Test id: {test_id}\nFile: {rel}\n```\n{code[:MAX_TEST_CODE_CHARS]}\n```\n"
                      f"Failure after the change:\n{detail[:MAX_FAILURE_CHARS]}")
    if not shown:
        log.log(AGENT, "tests_reassessed", feature=feature_id, asked=sorted(failures)[:30], superseded=[],
                reason="the code of the failing tests could not be located")
        return Reassessment(Retirement(), asked=[], reason="not located")
    change = request_texts(run_dir) or request
    if len(change) > MAX_CHANGE_CHARS:
        change = change[:MAX_CHANGE_CHARS] + "\n[... truncated ...]"
    prompt = prompts.load("reassess_tests", change=change.strip(), feature=request.strip(),
                          tests="\n\n".join(blocks), schema=json.dumps(ChangeImpact.model_json_schema()))
    impact = llm.complete_json("planner", [{"role": "user", "content": prompt}], ChangeImpact, agent=AGENT,
                               retries=settings.json_retries)
    named = [i for i in dict.fromkeys(impact.superseded_tests) if i in shown]
    quoted = quoted_in(impact.evidence, change)
    verdict = "modifies" if impact.kind == "modifies" and named and quoted else "kept"
    log.log(AGENT, "tests_reassessed", feature=feature_id, asked=shown[:30], impact=impact.kind, verdict=verdict,
            superseded=named[:30], quoted=quoted, evidence=impact.evidence[:300], reason=impact.reason[:300])
    if verdict != "modifies":
        return Reassessment(Retirement(), asked=shown, reason=impact.reason)
    cap = max(0, settings.supersede_max_tests)
    retirement = retire_tests(repo, profile, named[:cap], known)
    if retirement.skipped:
        log.log(AGENT, "tests_supersede_failed", name=feature_id, tests=dict(list(retirement.skipped.items())[:50]),
                reason="not retired")
    touched = [*retirement.files_removed, *retirement.files_edited]
    sha = ""
    if retirement.retired and touched:
        sha = commit_paths(repo, touched, f"factory: {feature_id} retire tests the change replaces")
        log.log(AGENT, "tests_superseded", name=feature_id, tests=retirement.retired, reason=impact.reason[:300],
                criteria=[], files_removed=retirement.files_removed, files_edited=retirement.files_edited, sha=sha,
                stage="fix_loop")
    return Reassessment(retirement, sha, shown, impact.reason)
