"""Change requests that land while a run is going.

The control screen (or `factory change`) saves each request as `changes/cr-<time>-<nn>.md` in the run folder. Between two
features the run hands every new request to the Manager, which plans only the work the change needs; those features
are numbered after the existing ones and appended to the run. A request is done once `<name>.plan.json` (planned) or
`<name>.error` (the Manager failed) sits next to it, so a resumed run never plans the same request twice.
"""

import re
from datetime import datetime, timezone
from pathlib import Path

from factory.fsutil import write_atomic
from factory.schemas import Feature, ManagerPlan

CHANGES_DIR = "changes"
MAX_CHANGE_CHARS = 20_000


def submit_change(run_dir: Path, text: str) -> str:
    """Queue one change request; returns its name. Raises ValueError for an empty or oversized request."""
    text = text.strip()
    if not text:
        raise ValueError("the change request is empty")
    if len(text) > MAX_CHANGE_CHARS:
        raise ValueError(f"the change request is longer than {MAX_CHANGE_CHARS} characters")
    folder = run_dir / CHANGES_DIR
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    n = 1
    while (folder / f"cr-{stamp}-{n:02d}.md").exists():  # same second: the counter keeps the names in order
        n += 1
    name = f"cr-{stamp}-{n:02d}"
    write_atomic(folder / f"{name}.md", text + "\n")
    return name


def pending_changes(run_dir: Path) -> list[Path]:
    """Requests not yet planned (nor failed), oldest first."""
    folder = run_dir / CHANGES_DIR
    if not folder.is_dir():
        return []
    return [p for p in sorted(folder.glob("cr-*.md"))
            if not p.with_suffix(".plan.json").exists() and not p.with_suffix(".error").exists()]


def planned_changes(run_dir: Path) -> list[tuple[str, ManagerPlan]]:
    """(name, plan) for every planned request, oldest first; unreadable plans are skipped."""
    folder = run_dir / CHANGES_DIR
    out = []
    for path in sorted(folder.glob("cr-*.plan.json")) if folder.is_dir() else []:
        try:
            out.append((path.name.removesuffix(".plan.json"), ManagerPlan.model_validate_json(path.read_text("utf-8"))))
        except (OSError, ValueError):
            continue
    return out


def next_number(feature_ids: list[str]) -> int:
    numbers = [int(m.group(1)) for i in feature_ids if (m := re.fullmatch(r"f(\d+)", i))]
    return max(numbers, default=0) + 1


def renumber(plan: ManagerPlan, start: int, existing_ids: list[str]) -> ManagerPlan:
    """The change's features become f<start>, f<start+1>, ...; their dependencies follow, unknown ones are dropped."""
    mapping = {f.id: f"f{start + i}" for i, f in enumerate(plan.features)}
    known = set(existing_ids)
    features = [
        Feature(**{**f.model_dump(), "id": mapping[f.id],
                   "depends_on": [mapping.get(d, d) for d in f.depends_on if d in mapping or d in known]})
        for f in plan.features
    ]
    return plan.model_copy(update={"features": features})


def change_problem(problem: str, change: str, features: list[tuple[str, str, str]]) -> str:
    """The Manager's input for a change: the original problem, what is already planned, then the change."""
    lines = [problem.strip(), "", "## Features already planned or built in this run (do not plan them again)"]
    lines += [f"- {fid}: {title} ({status})" for fid, title, status in features]
    lines += [
        "",
        "## Change request (arrived while the run was going)",
        "Plan ONLY the features this change needs, on top of the work above. Do not repeat finished work. "
        "Do not ask blocking questions: give a default assumption for anything unclear.",
        "",
        change.strip(),
    ]
    return "\n".join(lines) + "\n"


def replan_problem(problem: str, plan: ManagerPlan, answers: dict[str, str], notes: list[str]) -> str:
    """The Manager's input for a new plan after a person asked for changes. Their words come first: a long problem
    is cut at its end. Answers go in as text, because the new plan's questions reuse the ids of the old ones."""
    lines = ["## Changes a person asked for in your earlier plan (they win over the problem statement)", ""]
    for note in notes:
        lines += [note.strip(), ""]
    lines += ["## Your earlier plan (nothing of it is built; plan the whole problem again)", "", plan.summary]
    lines += [f"- {f.id}: {f.title}: {'; '.join(f.acceptance_criteria)}" for f in plan.features]
    answered = [f"- {q.question} {answers[q.id]}" for q in plan.questions if answers.get(q.id)]
    if answered:
        lines += ["", "## Questions a person already answered (do not ask them again)", *answered]
    return "\n".join([*lines, "", "## Problem statement", "", problem.strip()]) + "\n"


def list_changes(run_dir: Path) -> list[dict]:
    """Every request with its state (`waiting`, `planned` or `failed`) and first line, oldest first; for the screen."""
    folder = run_dir / CHANGES_DIR
    out = []
    for path in sorted(folder.glob("cr-*.md")) if folder.is_dir() else []:
        state = ("planned" if path.with_suffix(".plan.json").exists()
                 else "failed" if path.with_suffix(".error").exists() else "waiting")
        try:
            first = (path.read_text(encoding="utf-8").strip().splitlines() or [""])[0][:200]
        except OSError:
            first = ""
        out.append({"name": path.stem, "state": state, "first_line": first})
    return out
