"""The plan as one readable page, for the person who approves it before anything is built.

Written by code from the Manager's plan, the answers and the impact check; no model call. Order: goal, decisions and
assumptions (the part most often wrong, so it comes first), units of work, dependency map, approval.
"""

import hashlib

from factory.schemas import ManagerPlan

APPROVAL_HEADING = "## Approval"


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


def render_spec(run_id: str, plan: ManagerPlan, answers_used: dict, impact: dict, approval: str) -> str:
    """`answers_used` is answers-used.json, `impact` the saved impact check ({} when there was none), `approval` the
    text of the last section, which `spec_digest` leaves out."""
    lines = [f"# Plan for approval: {_line(run_id)}", "", "## Goal", "", _line(plan.summary), "",
             "## Decisions and assumptions", "", *_decisions(plan, answers_used, impact), "", "## Units of work", ""]
    for f in plan.features:
        lines += [f"### {f.id}: {_line(f.title)}", "", _line(f.description), "", "Done when:",
                  *(f"- {_line(c)}" for c in f.acceptance_criteria)]
        if f.contract:
            lines.append(f"- these exact names exist: {'; '.join(_line(c) for c in f.contract)}")
        lines.append("")
    lines += ["## Dependency map", "",
              *(f"- {f.id} needs {', '.join(f.depends_on) or 'nothing first'}" for f in plan.features), "",
              APPROVAL_HEADING, "", approval.strip()]
    return "\n".join(lines).rstrip() + "\n"


def spec_digest(text: str) -> str:
    """sha256 of the plan part: an approval names exactly the plan that was read, whatever its approval lines say."""
    return hashlib.sha256(text.split(f"\n{APPROVAL_HEADING}\n", 1)[0].strip().encode("utf-8")).hexdigest()
