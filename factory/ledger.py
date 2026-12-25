"""Traceability ledger and the pull request description.

The ledger is built deterministically from run data only: features.json and the change plans (requirement and
acceptance criteria), plans/<id>.json (the Planner's criteria and summary), the JUnit reports under junit/<id>/ (test
ids and whether they pass), git (the feature's commits), state.json and the run log (gates). It maps
requirement/feature -> acceptance criterion -> test ids -> commit, then the gate results per feature (right-reason,
hold-out, secrets, standards, security, reviewer) and the build. A test is matched to the criterion its AC tag
names, else to the one that shares the most words with its name; the ledger says so, and lists tests no criterion
matched.

`pr_body` puts one short model-written "What changed and why" paragraph (the `cheap` alias, prompts/pr_summary.md,
given only the ledger and the plan summaries) at the top, labelled as model-written, then the ledger, the gate results
and the report. When the call is off, fails or returns nothing, a fixed summary computed from the same data is used.
The body stays under GitHub's 65,536-character limit: the report is cut first, then the ledger, with a note.
"""

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from factory import prompts
from factory.changes import planned_changes
from factory.schemas import Feature, ManagerPlan
from factory.verifier import parse_junit_files
from factory.workspace import _git

BODY_LIMIT = 60_000  # GitHub allows 65,536; factory/ship.py caps at 60,000 too
SUMMARY_INPUT_CHARS = 12_000
SUMMARY_MAX_CHARS = 1_500
TESTS_PER_CELL = 25
MODEL_LABEL = "_Model-written summary (the `cheap` model, given only the ledger and plan summaries below). " \
              "Check it against the ledger._"
FALLBACK_LABEL = "_Fixed summary computed from the run data (the model summary was unavailable)._"
_STOP = frozenset("the a an and or of to in on for with is are be it its by as at from that this when then must should "
                  "can not no all any each new test tests returns return given same value values".split())


@dataclass
class CriterionRow:
    criterion: str
    tests: list[tuple[str, bool]] = field(default_factory=list)  # (test id, passing)


@dataclass
class FeatureLedger:
    id: str
    title: str
    status: str
    requirement: str
    rows: list[CriterionRow]
    unmatched: list[tuple[str, bool]]
    commits: list[str]  # "<short sha> <subject>", oldest first
    end_sha: str
    gates: dict[str, str]
    retired: list[str] = field(default_factory=list)
    plan_summary: str = ""


# ---- reading the run ----

def _feature_specs(run_dir: Path) -> dict[str, Feature]:
    specs: dict[str, Feature] = {}
    try:
        plan = ManagerPlan.model_validate_json((run_dir / "features.json").read_text(encoding="utf-8"))
        specs.update({f.id: f for f in plan.features})
    except (OSError, ValueError):
        pass
    for _name, change in planned_changes(run_dir):
        specs.update({f.id: f for f in change.features})
    return specs


def _plan(run_dir: Path, fid: str) -> dict:
    try:
        data = json.loads((run_dir / "plans" / f"{fid}.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _ids(path: Path) -> tuple[set[str], set[str]]:
    try:
        passed, failed, _ = parse_junit_files([path])
        return passed, failed
    except Exception:
        return set(), set()


def feature_tests(run_dir: Path, fid: str) -> list[tuple[str, bool]]:
    """The feature's own tests: ids in its newest JUnit report that its baseline did not have, with pass/fail."""
    folder = run_dir / "junit" / fid
    reports = [p for p in folder.glob("*.xml") if p.is_file() and p.stat().st_size > 0] if folder.is_dir() else []
    base = folder / "baseline.xml"
    # a retry pass writes pass2-baseline.xml and so on: a baseline is never the feature's latest result
    latest = max((p for p in reports if not p.name.endswith("baseline.xml")), key=lambda p: p.stat().st_mtime,
                 default=None)
    if latest is None:
        return []
    base_passed, base_failed = _ids(base)
    passed, failed = _ids(latest)
    new = (passed | failed) - base_passed - base_failed
    return [(i, i in passed) for i in sorted(new)]


def _commits(repo: Path, start: str | None, end: str | None) -> list[str]:
    if not start or not end or start == end:
        return []
    try:
        out = _git(repo, "log", "--reverse", "--format=%h %s", f"{start}..{end}")
    except Exception:
        return []
    return [line for line in out.splitlines() if line.strip()]


def _words(text: str) -> set[str]:
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    return {w for w in re.split(r"[^a-z0-9]+", text.lower()) if len(w) >= 3 and w not in _STOP}


_AC_TAG = re.compile(r"(?<![a-z0-9])ac[ _-]?(\d+)(?![0-9])")


def ac_tag(test_id: str) -> int | None:
    """The criterion number a test's name is tagged with ("AC2: ...", test_ac2_..., ac2Foo, TestAC2Foo), or None."""
    name = test_id.split("::", 1)[-1]
    name = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", name))
    found = _AC_TAG.search(name.lower())
    return int(found.group(1)) if found else None


def match_tests(criteria: list[str], tests: list[tuple[str, bool]]) -> tuple[list[CriterionRow], list]:
    """Each test goes to the criterion its AC tag names (the Test Writer numbers them AC1.. in the plan's order);
    an untagged test goes to the criterion sharing the most words with its name (first on a tie); else unmatched."""
    rows = [CriterionRow(c) for c in criteria]
    words = [_words(c) for c in criteria]
    unmatched = []
    for test_id, ok in tests:
        tag = ac_tag(test_id)
        if tag is not None and 1 <= tag <= len(rows):
            rows[tag - 1].tests.append((test_id, ok))
            continue
        name = _words(test_id.split("::", 1)[-1])
        scores = [len(name & w) for w in words]
        best = max(scores, default=0)
        if best > 0:
            rows[scores.index(best)].tests.append((test_id, ok))
        else:
            unmatched.append((test_id, ok))
    return rows, unmatched


def _count(events: list[dict], kind: str) -> int:
    return sum(1 for e in events if e.get("kind") == kind)


def feature_gates(fs, events: list[dict]) -> dict[str, str]:
    """The gate results of one feature, from its events and its state."""
    mine = [e for e in events if e.get("feature") == fs.id]
    written = [e for e in mine if e.get("kind") == "tests_written"]
    if any(e.get("kind") == "no_valid_tests" for e in mine):
        right = "FAIL: no valid tests"
    elif any(e.get("collected") for e in written):
        attempt = max(int(e.get("attempt") or 1) for e in written if e.get("collected"))
        right = "pass" + (f" (after {attempt - 1} repair(s))" if attempt > 1 else "")
    else:
        right = "n/a"
    if fs.holdout_total:
        holdout = f"{fs.holdout_passed}/{fs.holdout_total}"
    elif any(e.get("kind") in ("no_holdout", "holdout_dropped") for e in mine):
        holdout = "none"
    else:
        holdout = "n/a"
    secrets = _count(mine, "secrets_found")
    standards, std_waived = _count(mine, "standards_found"), _count(mine, "standards_waived")
    security, sec_waived = _count(mine, "security_found"), _count(mine, "security_waived")
    skipped = sorted({str(e.get("tool")) for e in mine if e.get("kind") == "security_skipped"})
    sec = "WAIVED" if sec_waived else f"{security} fixed" if security else "clean"
    if skipped and not security and not sec_waived:
        sec = "skipped: " + ", ".join(skipped)
    reviewer = {True: "approved", False: "not approved (capped)", None: "n/a"}[fs.reviewer_approved]
    if any(e.get("kind") == "review_unavailable" for e in mine):
        reviewer = "unavailable"
    return {
        "right-reason": right,
        "hold-out": holdout,
        "secrets": f"{secrets} hit(s) reverted" if secrets else "clean",
        "standards": "WAIVED" if std_waived else f"{standards} fixed" if standards else "clean",
        "security": sec,
        "reviewer": reviewer,
    }


def same_text(text: str) -> str:
    return " ".join(re.sub(r"[`'\".,;:]", " ", text).lower().split())


def criteria_for(spec: Feature | None, plan: dict) -> list[str]:
    """The plan's criteria in their order (the AC numbers the tests carry), then any Manager criterion the plan
    dropped, marked as such; the same criterion worded twice (backticks, end punctuation) is listed once."""
    planned = [c for c in plan.get("acceptance_criteria") or [] if isinstance(c, str)]
    seen = {same_text(c) for c in planned}
    dropped = []
    for c in (spec.acceptance_criteria if spec else []):
        if same_text(c) not in seen:
            seen.add(same_text(c))
            dropped.append(c if not planned else f"{c} (not in the plan)")
    return planned + dropped


def event_warnings(feature_id: str, events: list[dict]) -> list[str]:
    """Report lines for what a green feature does not show by itself: a criterion the plan left out, a review that
    did not see the whole change, and tests that failed once and then passed."""
    mine = [e for e in events if e.get("feature") == feature_id]
    lines = []
    missing = next((e.get("missing_criteria") or [] for e in reversed(mine) if e.get("kind") == "plan"), [])
    if missing:
        lines.append(f"WARNING: {feature_id}: the plan left out {len(missing)} acceptance criterion(s) without a "
                     f"reason, so no test may check them: {'; '.join(missing)}")
    cut = next((e.get("files") or [] for e in reversed(mine) if e.get("kind") == "review_partial"), [])
    if cut:
        lines.append(f"WARNING: {feature_id}: the change was too long for the reviewer, who did not see all of: "
                     f"{', '.join(cut)}")
    flaky = sorted({t for e in mine if e.get("kind") == "flaky_tests" for t in e.get("tests") or []})
    if flaky:
        lines.append(f"{feature_id}: failed once and passed when run again (flaky): {', '.join(flaky)}")
    return lines


def build_ledger(run_dir: Path, state, events: list[dict]) -> list[FeatureLedger]:
    run_dir = Path(run_dir)
    specs = _feature_specs(run_dir)
    retired: dict[str, list[str]] = {}
    for item in getattr(state, "superseded", []) or []:
        retired.setdefault(str(item.get("feature", "")), []).extend(item.get("tests") or [])
    for e in events:  # tests the fix loop retired: logged, not in state.superseded
        if e.get("kind") == "tests_superseded" and e.get("stage") == "fix_loop":
            owner = retired.setdefault(str(e.get("feature") or e.get("name", "")), [])
            owner.extend(t for t in e.get("tests") or [] if t not in owner)
    out = []
    for fs in state.features:
        spec = specs.get(fs.id)
        plan = _plan(run_dir, fs.id)
        criteria = criteria_for(spec, plan)
        rows, unmatched = match_tests(criteria, feature_tests(run_dir, fs.id))
        requirement = " ".join((spec.description if spec else fs.title).split())
        out.append(FeatureLedger(
            id=fs.id, title=fs.title, status=fs.status, requirement=requirement[:300], rows=rows, unmatched=unmatched,
            commits=_commits(run_dir / "repo", fs.start_sha, fs.end_sha), end_sha=fs.end_sha or "",
            gates=feature_gates(fs, events), retired=retired.get(fs.id, []),
            plan_summary=" ".join(str(plan.get("summary", "")).split()),
        ))
    return out


def build_result(events: list[dict]) -> str:
    build = next((e for e in reversed(events) if e.get("kind") == "build_check"), None)
    if not build:
        return "not run"
    return f"{build.get('status')} ({' '.join(build.get('cmd') or [])})" if build.get("cmd") else str(
        build.get("status"))


# ---- rendering ----

def _cell(text: object) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def _numbered(i: int, criterion: str) -> str:
    return criterion if criterion.endswith("(not in the plan)") else f"AC{i}. {criterion}"


def _tests_cell(tests: list[tuple[str, bool]]) -> str:
    if not tests:
        return "-"
    shown = [f"`{_cell(t)}` ({'pass' if ok else 'FAIL'})" for t, ok in tests[:TESTS_PER_CELL]]
    more = f" +{len(tests) - TESTS_PER_CELL} more" if len(tests) > TESTS_PER_CELL else ""
    return "<br>".join(shown) + more


def _feature_block(f: FeatureLedger) -> str:
    commit = f.end_sha[:10] if f.end_sha else "none"
    lines = [f"### {f.id}: {_cell(f.title)} ({f.status})", "", f"Requirement: {_cell(f.requirement)}",
             f"Commit: {commit}" + (f" ({len(f.commits)} commit(s): {', '.join(c.split(' ', 1)[0] for c in f.commits)})"
                                    if f.commits else ""), "",
             "| Acceptance criterion | Tests |", "|---|---|"]
    lines += [f"| {_cell(_numbered(i, r.criterion))} | {_tests_cell(r.tests)} |" for i, r in enumerate(f.rows, 1)]
    if f.unmatched:
        lines.append(f"| (no criterion matched by name) | {_tests_cell(f.unmatched)} |")
    if not f.rows and not f.unmatched:
        lines.append("| (none recorded) | - |")
    if f.retired:
        lines += ["", "Tests retired because this feature replaces the behaviour they checked: "
                  + ", ".join(f"`{t}`" for t in f.retired)]
    return "\n".join(lines) + "\n"


LEDGER_INTRO = ("Built from the run data (features, plans, JUnit reports, git, the run log); no model wrote it. "
                "A test sits under the criterion its AC tag names (ACn = the plan's n-th criterion); an untagged test "
                "sits under the criterion that shares the most words with its name.")


def render_ledger(ledger: list[FeatureLedger], max_chars: int | None = None) -> str:
    head = f"## Traceability ledger\n\n{LEDGER_INTRO}\n\n"
    blocks = [_feature_block(f) for f in ledger] or ["No features.\n"]
    text = head
    for i, block in enumerate(blocks):
        note = (f"\n(ledger truncated: {len(blocks) - i} more feature(s) not shown; the full ledger is in report.md "
                f"in the run folder)\n")
        if max_chars is not None and len(text) + len(block) + len(note) + 1 > max_chars:
            return text + note
        text += block + "\n"
    return text


def render_gates(ledger: list[FeatureLedger], events: list[dict], max_chars: int | None = None) -> str:
    names = ["right-reason", "hold-out", "secrets", "standards", "security", "reviewer"]
    lines = ["## Gate results", "", "| feature | status | " + " | ".join(names) + " |",
             "|---|---|" + "---|" * len(names)]
    tail = ["", f"Build: {build_result(events)}"]
    used = sum(len(x) + 1 for x in lines + tail)
    for i, f in enumerate(ledger):
        row = f"| {f.id} | {f.status} | " + " | ".join(_cell(f.gates.get(n, "n/a")) for n in names) + " |"
        if max_chars is not None and used + len(row) + 80 > max_chars:
            tail.insert(0, f"\n(gate results truncated: {len(ledger) - i} more feature(s); see report.md)")
            break
        lines.append(row)
        used += len(row) + 1
    return "\n".join(lines + tail) + "\n"


def ledger_sections(run_dir: Path, state, events: list[dict]) -> list[str]:
    """The ledger and gate results as report.md lines; best effort (a failure becomes one line)."""
    try:
        ledger = build_ledger(run_dir, state, events)
        return [render_ledger(ledger), render_gates(ledger, events)]
    except Exception as exc:
        return [f"## Traceability ledger\n\nNot available: {type(exc).__name__}: {exc}\n"]


# ---- "What changed and why" ----

def fallback_summary(ledger: list[FeatureLedger], verdict: str, events: list[dict]) -> str:
    built = [f for f in ledger if f.status in ("done", "partial")]
    listed = "; ".join(f"{f.title} ({f.status})" for f in ledger[:12])
    if len(ledger) > 12:
        listed += f"; and {len(ledger) - 12} more"
    parts = [f"This run ended {verdict} and built {len(built)} of {len(ledger)} feature(s)"
             + (": " + listed if ledger else "") + "."]
    tests = [t for f in ledger for r in f.rows for t in r.tests] + [t for f in ledger for t in f.unmatched]
    if tests:
        parts.append(f"It added {len(tests)} test(s), {sum(ok for _, ok in tests)} of them passing.")
    retired = [t for f in ledger for t in f.retired]
    if retired:
        parts.append(f"{len(retired)} earlier test(s) were retired because a change replaced the behaviour they "
                     f"checked.")
    flagged = [f"{f.id} {gate}" for f in ledger for gate, value in f.gates.items()
               if value.startswith(("FAIL", "WAIVED")) or value == "not approved (capped)"]
    if flagged:
        parts.append("Look closely at: " + ", ".join(flagged) + ".")
    parts.append(f"Build: {build_result(events)}. The ledger below maps each acceptance criterion to its tests and "
                 f"commit.")
    return " ".join(parts)


def model_summary(llm, verdict: str, ledger_text: str, plan_summaries: list[str]) -> str:
    """One `cheap` call; returns "" for an empty reply. Raises on a provider error (the caller falls back)."""
    if len(ledger_text) > SUMMARY_INPUT_CHARS:
        ledger_text = ledger_text[:SUMMARY_INPUT_CHARS] + "\n[... ledger truncated ...]"
    prompt = prompts.load("pr_summary", verdict=verdict, plans="\n".join(f"- {p}" for p in plan_summaries) or "(none)",
                          ledger=ledger_text)
    text = llm.complete("cheap", [{"role": "user", "content": prompt}], agent="pr_summary")
    text = " ".join((text or "").replace("```", "").split()).strip()
    if len(text) > SUMMARY_MAX_CHARS:
        cut = text[:SUMMARY_MAX_CHARS]
        text = cut[:cut.rfind(". ") + 1] if ". " in cut else cut
    return text


def _cap(text: str, limit: int, note: str) -> str:
    if len(text) <= limit:
        return text
    return text[:max(0, limit - len(note) - 2)].rstrip() + "\n\n" + note


def pr_body(run_dir: Path, state, events: list[dict], report: str, verdict: str, llm: Any = None,
            log: Any = None, limit: int = BODY_LIMIT) -> str:
    """Summary (model-written, or the fixed fallback), ledger, gate results, then the report; under `limit`."""
    ledger = build_ledger(run_dir, state, events)
    gates = render_gates(ledger, events)
    full_ledger = render_ledger(ledger)
    summary, source, error = "", "fallback", ""
    if llm is not None:
        try:
            summary = model_summary(llm, verdict, full_ledger + "\n" + gates,
                                    [f"{f.id} {f.title}: {f.plan_summary}" for f in ledger if f.plan_summary])
            source = "model" if summary else "fallback"
            error = "" if summary else "empty reply"
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"[:300]
    else:
        error = "pr_summary is off"
    if not summary:
        summary = fallback_summary(ledger, verdict, events)
    if log is not None:
        try:
            log.log("pr_summary", "pr_summary", source=source, chars=len(summary), **({"reason": error} if error else {}))
        except Exception:
            pass
    head = f"## What changed and why\n\n{MODEL_LABEL if source == 'model' else FALLBACK_LABEL}\n\n{summary}\n\n"
    gates = render_gates(ledger, events, max(1_000, (limit - len(head)) // 4))
    room = limit - len(head) - len(gates) - 200
    report_room = min(len(report), max(2_000, room // 3))
    ledger_text = render_ledger(ledger, max(500, room - report_room))
    report_text = _cap(report, max(0, room - len(ledger_text)),
                       "(report truncated: the full report.md is in the run folder)")
    body = f"{head}{ledger_text}\n{gates}\n---\n\n{report_text}"
    return _cap(body, limit, "(truncated to fit GitHub's limit)")
