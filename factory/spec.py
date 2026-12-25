"""The plan as one readable page: for the person who approves it before anything is built, and for the repo.

Written by code from the Manager's plan, the answers and the impact check; no model call. Order: goal, decisions and
assumptions (the part most often wrong, so it comes first), units of work, dependency map, approval.

With `spec_dir` set (settings) the page is committed into the target repo as `<spec_dir>/<run id>.spec.md` before the
first feature, with the request quoted on top. The end of the run adds what became of each unit (factory/trail.py), and
the next run's Manager reads the newest of these files (`earlier_specs`). Text goes through `factory.secrets.redact`.
"""

import hashlib
import re
from datetime import datetime, timezone
from pathlib import Path

from factory.schemas import ManagerPlan
from factory.secrets import redact
from factory.stacks import SPEC_SUFFIX
from factory.workspace import commit_paths

APPROVAL_HEADING = "## Approval"
ADDED_HEADING = "## Added while the run was going"
RESULT_HEADING = "## Result"
EARLIER_HEADING = "## Earlier decisions; the code wins where they disagree"
NOT_APPROVED = "Not approved by a person (the approval step was off)."
MAX_ASKED_CHARS = 6_000
# what the next Manager reads of an earlier spec, most useful first: a cut takes the end off
_FOR_THE_MANAGER = ("Goal", "Result", "Decisions and assumptions", "Units of work", "Added while the run was going")
_CUT = "\n[... cut ...]"


def _line(text: object) -> str:
    """One line: a model's line break cannot start a heading or a section of its own."""
    return " ".join(str(text).split())


def _decisions(plan: ManagerPlan, answers_used: dict, impact: dict) -> list[str]:
    answers, answered = answers_used.get("answers") or {}, answers_used.get("answered") or []
    lines = [f"- Assumed: {_line(a)}" for a in plan.assumptions]
    for q in plan.questions:
        who = "Answered by a person" if q.id in answered else "Assumed, nobody answered"
        lines.append(f"- {who}: {_line(q.question)} {_line(answers.get(q.id, q.default_assumption))}")
    found, retired = impact.get("impact") or {}, impact.get("retired") or []
    reason = _line(found.get("reason") or "no reason given")
    if retired:
        lines.append(f"- Existing tests removed, because this work replaces what they check ({reason}): "
                     + ", ".join(_line(t) for t in retired))
    if found.get("kind") == "already_satisfied":
        lines.append(f"- The code may already do this: {reason}")
    if found.get("kind") == "stale_premise":
        lines.append(f"- The request describes older code: {reason}")
    return lines or ["- None."]


def _units(plan: ManagerPlan) -> list[str]:
    lines = []
    for f in plan.features:
        lines += [f"### {f.id}: {_line(f.title)}", "", _line(f.description), "", "Done when:",
                  *(f"- {_line(c)}" for c in f.acceptance_criteria)]
        if f.contract:
            lines.append(f"- these exact names exist: {'; '.join(_line(c) for c in f.contract)}")
        lines.append("")
    return lines


def quoted(text: str) -> list[str]:
    """Someone's own words as a quote: no line of them can start a section of the page."""
    text = text.strip()
    if len(text) > MAX_ASKED_CHARS:
        text = text[:MAX_ASKED_CHARS].rstrip() + "\n\n[cut here: the request is longer]"
    return [f"> {line.rstrip()}".rstrip() for line in text.splitlines()]


def render_spec(run_id: str, plan: ManagerPlan, answers_used: dict, impact: dict, approval: str,
                asked: str = "", size: str = "") -> str:
    """`answers_used` is answers-used.json, `impact` the saved impact check ({} when there was none), `approval` the
    text of the last section, which `spec_digest` leaves out. `asked` is the request itself, for the copy in the repo:
    a person who approves a plan has just written it. `size` is the size of the run (factory/sizes.py)."""
    head = [f"# Spec: {_line(run_id)}" if asked else f"# Plan for approval: {_line(run_id)}",
            *(["", f"Size: {_line(size)}"] if size else []),
            *(["", "## What was asked", "", *quoted(asked)] if asked else [])]
    lines = [*head, "", "## Goal", "", _line(plan.summary), "",
             "## Decisions and assumptions", "", *_decisions(plan, answers_used, impact), "", "## Units of work", "",
             *_units(plan)]
    lines += ["## Dependency map", "",
              *(f"- {f.id} needs {', '.join(f.depends_on) or 'nothing first'}" for f in plan.features), "",
              *(["If a unit fails, the units that need it are skipped, not built.", ""]
                if any(f.depends_on for f in plan.features) else []),
              APPROVAL_HEADING, "", approval.strip()]
    return "\n".join(lines).rstrip() + "\n"


def approved_text(record: dict) -> str:
    when = datetime.fromtimestamp(record["ts"], timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    rounds = "1 round" if record["round"] == 1 else f"{record['round']} rounds"
    who = f"{record['by']} (a typed name, not checked)" if record["by"] else "a person who gave no name"
    return f"Approved by {who} at {when} after {rounds}"


def spec_digest(text: str) -> str:
    """sha256 of the plan part: an approval names exactly the plan that was read, whatever its approval lines say."""
    return hashlib.sha256(text.split(f"\n{APPROVAL_HEADING}\n", 1)[0].strip().encode("utf-8")).hexdigest()


def spec_file(repo: Path, spec_dir: str, run_id: str) -> Path:
    """Where this run's spec is; ValueError when a link in the repo leads that folder out of it."""
    path = Path(repo) / spec_dir / f"{run_id}{SPEC_SUFFIX}"
    if not path.resolve().is_relative_to(Path(repo).resolve()):
        raise ValueError(f"{spec_dir} leads out of the repo")
    return path


def commit_spec(repo: Path, spec_dir: str, run_id: str, text: str) -> str:
    """Write and commit `<spec_dir>/<run id>.spec.md`, and nothing else that is changed; returns the commit's sha."""
    repo, path = Path(repo), spec_file(repo, spec_dir, run_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(redact(text), encoding="utf-8", newline="\n")
    paths = [path.relative_to(repo).as_posix()]
    ignore = repo / ".prettierignore"  # a Prettier check on the whole repo would trip on a quoted request
    if ignore.is_file():
        old = ignore.read_text(encoding="utf-8")
        if not any(line.strip().rstrip("/") == spec_dir for line in old.splitlines()):
            ignore.write_text(f"{old.rstrip(chr(10))}\n{spec_dir}/\n".lstrip("\n"), encoding="utf-8", newline="\n")
            paths.append(ignore.name)
    return commit_paths(repo, paths, f"factory: spec of run {run_id}")


def added_section(changes: list[tuple[str, ManagerPlan, str]]) -> list[str]:
    """Change requests planned during the run, as (the request, its plan, who approved it)."""
    lines = [ADDED_HEADING, ""] if changes else []
    for asked, plan, approval in changes:
        lines += [*quoted(asked), "", approval, "", *(f"- Assumed: {_line(a)}" for a in plan.assumptions),
                  *([""] if plan.assumptions else []), *_units(plan)]
    return lines


def with_result(text: str, result: list[str], added: list[str] | None = None) -> str:
    """`text` with what became of its units at the end, in place of what an earlier call put there."""
    for heading in (ADDED_HEADING, RESULT_HEADING):
        text = text.split(f"\n{heading}\n", 1)[0]
    return "\n".join([text.rstrip(), "", *(added or []), RESULT_HEADING, "", *result]).rstrip() + "\n"


def _for_the_manager(text: str) -> str:
    """The parts of a saved spec a new plan needs; a file without them (written by a person) is read as it is."""
    parts = dict(re.findall(r"(?ms)^## (.+?)\n+(.*?)(?=^## |\Z)", text))
    kept = [f"{name}:\n{parts[name].strip()}" for name in _FOR_THE_MANAGER if name in parts]
    return "\n\n".join(kept) or text.strip()


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:max(0, limit - len(_CUT))].rstrip() + _CUT


def earlier_specs(repo: Path, spec_dir: str, limit_chars: int = 4000, skip: str = "") -> str:
    """The newest specs in the repo (a run id starts with its date), "" when there are none. One spec takes at most
    half of the limit, so a long one does not hide the one before it. `skip` is the run that asks."""
    folder = Path(repo) / spec_dir
    if not spec_dir or not folder.is_dir():
        return ""
    out = ""
    for path in sorted(folder.glob(f"*{SPEC_SUFFIX}"), key=lambda p: p.name, reverse=True):
        if path.name == f"{skip}{SPEC_SUFFIX}" or not path.resolve().is_relative_to(Path(repo).resolve()):
            continue
        try:
            body = _for_the_manager(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        block = _cut(f"--- {spec_dir}/{path.name}\n{body}", (limit_chars - 2) // 2)
        if out and len(out) + len(block) + 2 > limit_chars:
            break
        out += ("\n\n" if out else "") + block
    return out
