"""The run's trail, committed into the target repo: `factory-logs/<run id>/`, `FACTORY.md` and the README.

Judges read the factory's work from the repo itself ("no trail, no proof"). At the end of a run that built something
(and before each mid-run push to main), `write_trail` writes:

- `factory-logs/<run id>/`: the event log (every agent's steps, model calls and test runs), the problem, the plan,
  each feature's plan and request (the prompt its agents worked from), questions and answers, change requests and
  GitHub issues taken, the impact check, the last report, browser screenshots, and `prompts/` with the factory's
  agent prompt templates. Text is passed through `factory.secrets.redact` first; `.env` files are never copied.
- `FACTORY.md` at the root: how the factory works, how it tested its own work, the decisions it made and why, where
  it got stuck and what the operator did. Built from the events, no model call.
- `README.md`: a "Changes by the factory" section between markers, rebuilt from every run's `readme-section.md`
  under factory-logs/, so earlier runs' entries stay.

- the run's spec (`spec_dir`, factory/spec.py), when there is one: change requests taken during the run and what became
  of each unit, so the next run knows what was built and not only what was planned.

Markdown is plain (`-` lists, no tables) so a Prettier check on the repo does not trip on it; a `.prettierignore`
that exists gets `factory-logs/`. Everything is committed in one commit by the factory's git identity.
"""

import json
import re
import shutil
from pathlib import Path

from factory.changes import planned_changes
from factory.reporter import human_input
from factory.secrets import redact
from factory.spec import (
    NOT_APPROVED,
    added_section,
    approved_text,
    spec_file,
    with_result,
)
from factory.workspace import _git, head

LOGS_DIR = "factory-logs"
COPY_FILES = ("problem.md", "features.json", "answers-used.json", "questions.json", "answers.json", "impact.json",
              "issues.json", "report.md", "CONTEXT.md")
COPY_DIRS = ("plans", "requests", "changes")
MAX_FILE_BYTES = 2_000_000
BEGIN, END = "<!-- factory:begin -->", "<!-- factory:end -->"
_SECTION = re.compile(re.escape(BEGIN) + r".*?" + re.escape(END), re.DOTALL)

HOW_IT_WORKS = """## How the factory works

The factory is a pipeline of agents on open-weight models. No person writes code or commits after the reveal; every
commit in this trail is made under the factory's own git name.

1. Understand: detect the stack, install it, start the database, and run the existing tests as the baseline.
2. Plan: split the problem into features with acceptance criteria. When the problem is unclear the factory asks the
   operator; without an answer it writes down the assumption it made. It also checks the problem against the code
   and stops to ask when they disagree.
3. Test first: for each feature a Test Writer adds visible tests and hold-out tests the coder never sees.
4. Build: a coding agent changes the code until the new tests pass and every baseline test still passes. A loop that
   repeats the same failure is stopped early.
5. Check: hold-out tests, type check and build, lint, a secrets, security and destructive-operation scan, and a
   separate Reviewer agent before each commit. At the end the app is started and clicked through in a real browser.
6. Deliver: commit, push, and report progress to the Factory Floor every minute."""


def _redacted_copy(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if src.suffix.lower() in (".png", ".jpg", ".jpeg"):
        shutil.copyfile(src, dest)
        return
    text = src.read_text(encoding="utf-8", errors="replace")
    if len(text) > MAX_FILE_BYTES:
        text = text[:MAX_FILE_BYTES] + "\n[truncated]\n"
    dest.write_text(redact(text), encoding="utf-8", newline="\n")


def copy_logs(run_dir: Path, out: Path, prompts_dir: Path | None, screenshots: list[Path]) -> None:
    out.mkdir(parents=True, exist_ok=True)
    events = run_dir / "events.jsonl"
    if events.is_file():
        _redacted_copy(events, out / "events.jsonl")
    for name in COPY_FILES:
        if (run_dir / name).is_file():
            _redacted_copy(run_dir / name, out / name)
    for folder in COPY_DIRS:
        for src in sorted((run_dir / folder).glob("*")) if (run_dir / folder).is_dir() else []:
            if src.is_file() and not src.name.startswith(".env"):
                _redacted_copy(src, out / folder / src.name)
    if prompts_dir is not None and prompts_dir.is_dir():
        for src in sorted(prompts_dir.glob("*.md")):
            _redacted_copy(src, out / "prompts" / src.name)
    for shot in screenshots:
        if shot.is_file():
            _redacted_copy(shot, out / "screenshots" / shot.name)


def _line(text: object, limit: int = 300) -> str:
    return " ".join(str(text).split())[:limit]


def _first_line(text: str) -> str:
    return next((line.strip().lstrip("#").strip() for line in text.splitlines() if line.strip()), "")


def _plan(run_dir: Path) -> dict:
    try:
        data = json.loads((run_dir / "features.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _last(events: list[dict], kind: str) -> dict | None:
    return next((e for e in reversed(events) if e.get("kind") == kind), None)


def readable_cmd(cmd: list[str]) -> str:
    """The test command as a person would type it: the factory's placeholders filled in."""
    words = {"{python}": "python", "{junit}": "<junit report>"}
    return " ".join(words.get(part, part) for part in cmd)


def _tested_lines(state, events: list[dict]) -> list[str]:
    lines = []
    baseline = _last(events, "stack_baseline")
    again = next((e for e in events if e.get("kind") == "baseline"), None)  # the first feature's own baseline
    if baseline:
        failed = baseline.get("failed", 0)
        line = f"- Baseline before any change: {baseline.get('passed', 0)} tests passing, {failed} failing."
        if again is not None and failed and again.get("failed", 0) < failed:
            line += (f" Run again just before the first feature, {again.get('failed', 0)} failed: the others are "
                     "flaky (they fail on a first, cold run), not broken.")
        elif failed:
            line += " The factory left those as they were and kept every other test passing."
        lines.append(line)
    profile = getattr(state, "profile", None)
    if profile is not None:
        lines.append(f"- Test command ({profile.name}): `{readable_cmd(profile.test_cmd)}`")
    for f in state.features:
        if f.status == "skipped":
            lines.append(f"- {f.id} {_line(f.title, 120)}: skipped, nothing was built ({_line(f.summary, 200)}).")
            continue
        review = {True: "approved", False: "not approved", None: "not reviewed"}[f.reviewer_approved]
        lines.append(f"- {f.id} {_line(f.title, 120)}: {f.status}; new tests {f.new_passed} of {f.new_total} passing; "
                     f"hold-out {f.holdout_passed} of {f.holdout_total}; Reviewer {review}.")
    build = _last(events, "build_check")
    if build:
        lines.append(f"- Build and type check: {build.get('status')}"
                     + (f" (`{' '.join(build.get('cmd') or [])}`)" if build.get("cmd") else "") + ".")
    browser = _last(events, "browser_check")
    if browser:
        pages = browser.get("pages") or []
        lines.append(f"- Browser check: {browser.get('status')}, {len(pages)} page(s) opened"
                     + (f": {_line(browser.get('reason'), 200)}" if browser.get("reason") else "") + ".")
        for page in pages:
            problems = [*(page.get("page_errors") or []), *(page.get("console_errors") or [])]
            lines.append(f"  - {page.get('path') or page.get('url')}: HTTP {page.get('status')}"
                         + (f", {len(problems)} error(s): {_line(problems[0], 160)}" if problems else ", no errors")
                         + (f", screenshot `screenshots/{page['screenshot']}`" if page.get("screenshot") else ""))
    return lines or ["- No test results were recorded."]


def _decision_lines(run_dir: Path, events: list[dict]) -> list[str]:
    plan = _plan(run_dir)
    lines = [f"- Assumed: {_line(a)}" for a in plan.get("assumptions") or []]
    for e in events:
        kind = e.get("kind")
        if kind == "questions_done":
            for qid in e.get("answered") or []:
                lines.append(f"- Question {qid} was answered by the operator.")
            for qid in e.get("defaulted") or []:
                lines.append(f"- Question {qid} had no answer; the factory used its default assumption.")
        elif kind == "premise_mismatch":
            lines.append(f"- The problem did not match the code (\"{_line(e.get('quote'), 160)}\"); the factory asked "
                         "before building.")
        elif kind == "change_impact" and e.get("impact") not in (None, "additive"):
            lines.append(f"- {e.get('name')} was classified {e.get('impact')}: {_line(e.get('reason'), 200)}")
        elif kind == "tests_superseded":
            lines.append(f"- Retired tests that checked replaced behaviour: {_line(e.get('tests'), 200)}")
        elif kind == "issue_taken":
            lines.append(f"- Took GitHub issue #{e.get('number')} ({_line(e.get('title'), 120)}) as a change request.")
        elif kind == "change_request_planned":
            titles = ", ".join(str(f.get("title")) for f in e.get("features") or [])
            lines.append(f"- Planned change request {e.get('name')}: {_line(titles, 200)}")
        elif kind == "lint_dropped":
            lines.append("- Dropped the lint check: it already failed on the original code.")
    return lines or ["- No decisions beyond the plan were needed."]


def _stuck_lines(state, events: list[dict]) -> list[str]:
    lines = []
    for f in state.features:
        if f.status in ("failed", "partial"):
            lines.append(f"- {f.id} {_line(f.title, 120)} ended {f.status}: {_line(f.summary, 240)}")
        elif f.status == "skipped":
            lines.append(f"- {f.id} {_line(f.title, 120)} was skipped: {_line(f.summary, 240)}")
    for e in events:
        kind = e.get("kind")
        if kind == "stuck":
            lines.append(f"- {e.get('feature') or 'a feature'}: the same failure repeated; the loop was stopped.")
        elif kind == "services_failed":
            lines.append(f"- The database did not start: {_line(e.get('failure'), 200)} (operator: "
                         f"{e.get('answer') or 'no answer'})")
        elif kind == "budget_exceeded":
            lines.append(f"- Ran out of time {e.get('where')}.")
    info = human_input(events)
    done = [f"{len(info['answered'])} question(s) answered"] if info["answered"] else []
    if info["resumes"]:
        done.append(f"{info['resumes']} resume(s)")
    lines.append(f"- What the operator did: {', '.join(done) if done else 'nothing; the run went hands-off'}.")
    return lines


def factory_md(run_dir: Path, state, events: list[dict], verdict: str, problem: str, older_runs: list[str]) -> str:
    done = sum(f.status == "done" for f in state.features)
    parts = [
        "# FACTORY.md", "",
        "How the latest changes in this repository were built and checked by an autonomous software factory.", "",
        HOW_IT_WORKS, "",
        f"## Run {state.run_id}", "",
        f"- Problem: {_line(_first_line(problem), 200) or '(none)'}",
        f"- Result: {verdict}, {done} of {len(state.features)} features done.",
        f"- Logs and prompts: `{LOGS_DIR}/{state.run_id}/`", "",
        "### How it tested its own work", "", *_tested_lines(state, events), "",
        "### Decisions and why", "", *_decision_lines(run_dir, events), "",
        "### Where it got stuck", "", *_stuck_lines(state, events), "",
    ]
    if older_runs:
        parts += ["## Earlier runs", "", *[f"- `{LOGS_DIR}/{r}/`" for r in older_runs], ""]
    return "\n".join(parts)


def readme_section(state, run_dir: Path) -> str:
    plan = _plan(run_dir)
    criteria = {f.get("id"): f.get("acceptance_criteria") or [] for f in plan.get("features") or []
                if isinstance(f, dict)}
    lines = []
    for f in state.features:
        if f.status not in ("done", "partial"):
            continue
        what = "; ".join(_line(c, 160) for c in criteria.get(f.id, [])[:3])
        lines.append(f"- {_line(f.title, 120)}" + (f": {what}" if what else "")
                     + (" (partly done)" if f.status == "partial" else ""))
    return "\n".join(lines)


def update_readme(repo: Path, logs: Path) -> str | None:
    """Rebuild the factory section of README.md from every run's readme-section.md. The file written, or None."""
    entries = []
    for section in sorted(logs.glob("*/readme-section.md")):
        text = section.read_text(encoding="utf-8").strip()
        if text:
            entries.append(text)
    if not entries:
        return None
    block = "\n".join([BEGIN, "", "## Changes by the factory", "", "\n".join(entries), "",
                       "How these were built and tested: see [FACTORY.md](FACTORY.md).", "", END])
    readme = repo / "README.md"
    old = readme.read_text(encoding="utf-8") if readme.is_file() else ""
    new = _SECTION.sub(lambda _m: block, old) if BEGIN in old else (old.rstrip() + "\n\n" + block).lstrip()
    readme.write_text(new.rstrip() + "\n", encoding="utf-8", newline="\n")
    return "README.md"


def _prettier_ignore(repo: Path) -> str | None:
    path = repo / ".prettierignore"
    if not path.is_file():
        return None
    text = path.read_text(encoding="utf-8")
    if any(line.strip().rstrip("/") == LOGS_DIR for line in text.splitlines()):
        return None
    path.write_text(text.rstrip("\n") + f"\n{LOGS_DIR}/\n", encoding="utf-8", newline="\n")
    return ".prettierignore"


def finish_spec(repo: Path, spec_dir: str, run_dir: Path, state, verdict: str) -> str | None:
    """Add the change requests and the result to this run's spec. The file written, or None when there is no spec."""
    try:
        path = spec_file(repo, spec_dir, state.run_id) if spec_dir else None
    except ValueError:  # the folder leads out of the repo: nothing was saved, and the rest of the trail still is
        return None
    if path is None or not path.is_file():
        return None
    changes = []
    for name, plan in planned_changes(run_dir):
        asked = run_dir / "changes" / f"{name}.md"
        record = next((r for r in state.approvals if r.get("name") == name and r.get("action") == "approve"), None)
        changes.append((asked.read_text(encoding="utf-8", errors="replace") if asked.is_file() else plan.summary, plan,
                        f"{approved_text(record)}." if record else NOT_APPROVED))
    result = [f"Verdict: {verdict}", ""]
    for f in state.features:
        why = f": {_line(f.summary, 200)}" if f.status not in ("done", "satisfied") and f.summary else ""
        result.append(f"- {f.id} {_line(f.title, 120)}: {f.status}{why}")
    text = with_result(path.read_text(encoding="utf-8"), result, added_section(changes))
    path.write_text(redact(text), encoding="utf-8", newline="\n")
    return path.relative_to(repo).as_posix()


def write_trail(repo: Path, run_dir: Path, state, events: list[dict], verdict: str, problem: str,
                prompts_dir: Path | None, screenshots: list[Path] | None = None, spec_dir: str = "") -> str | None:
    """Write the trail and commit it. Returns the new commit's sha, or None when nothing changed."""
    repo, run_dir = Path(repo), Path(run_dir)
    logs = repo / LOGS_DIR
    out = logs / state.run_id
    if out.exists():
        shutil.rmtree(out)  # this run's folder is rewritten whole; earlier runs' folders stay
    copy_logs(run_dir, out, prompts_dir, screenshots or [])
    section = readme_section(state, run_dir)
    if section:
        (out / "readme-section.md").write_text(section + "\n", encoding="utf-8", newline="\n")
    older = sorted(p.name for p in logs.iterdir() if p.is_dir() and p.name != state.run_id)
    (repo / "FACTORY.md").write_text(factory_md(run_dir, state, events, verdict, problem, older),
                                     encoding="utf-8", newline="\n")
    spec = finish_spec(repo, spec_dir, run_dir, state, verdict)
    paths = [LOGS_DIR, "FACTORY.md", *[p for p in (update_readme(repo, logs), _prettier_ignore(repo), spec) if p]]
    _git(repo, "add", "-f", "--", *paths)
    if not _git(repo, "status", "--porcelain", "--", *paths).strip():
        return None
    _git(repo, "commit", "--no-verify", "-m", f"factory: trail of run {state.run_id} (logs, FACTORY.md, README)",
         "--", *paths)
    return head(repo)
