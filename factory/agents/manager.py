"""Manager agent: problem statement -> ordered features plus clarifying questions."""

import json
import re

from pydantic import model_validator

from factory import prompts
from factory.llm import LLMClient
from factory.schemas import Feature, ManagerPlan

MAX_PROBLEM_CHARS = 30_000
_TRUNCATED = "\n[... problem truncated ...]"
CRITERIA_HEADING = "## Acceptance criteria"
CONTRACT_HEADING = "## Fixed contract (use these names exactly)"


RULE_KEEP_CHARS = 1_500  # a rules file with no "Applies when" line is kept up to this length
RULES_NOTE = ("Summaries: the full rules go to the planner, test writer, coder and reviewer. Plan work for a rule "
              "only when the problem statement asks for what the rule applies to.")
_APPLIES = re.compile(r"^\s*Applies (?:when|to)\b", re.I)


def manager_rules(rules: str) -> str:
    """RULES.md cut down for the Manager: each house standard's title and its "Applies when" paragraph.

    Given a whole standard (the Potato login rule talks about users, sessions and the current user), a Manager
    planned a user-record column for a change to a front-end default (run 20261212-125359). The Manager only needs to
    know when a rule applies; the agents that write and check the code still get the full text."""
    if not rules.strip():
        return rules
    blocks = re.split(r"(?m)^(?=### )", rules)
    out = []
    for block in blocks:
        if not block.strip():
            continue
        lines = block.strip().splitlines()
        header, body = (lines[0], lines[1:]) if lines[0].startswith("### ") else ("", lines)
        paragraphs = [p.strip() for p in "\n".join(body).split("\n\n") if p.strip()]
        applies = next((p for p in paragraphs if _APPLIES.match(p)), None)
        if applies is None:
            text = "\n".join(body).strip()
            kept = text[:RULE_KEEP_CHARS] + ("\n[... cut for the manager ...]" if len(text) > RULE_KEEP_CHARS else "")
            out.append("\n".join(x for x in (header, kept) if x))
            continue
        title = next((line for line in body if line.startswith("# ")), "")
        out.append("\n".join(x for x in (header, title, applies) if x))
    return RULES_NOTE + "\n\n" + "\n\n".join(out)


def _limited_plan(max_features: int) -> type[ManagerPlan]:
    """A ManagerPlan subclass that rejects replies with too many features (retried by the LLM client)."""

    class _LimitedPlan(ManagerPlan):
        @model_validator(mode="after")
        def _max_features(self) -> "_LimitedPlan":
            if len(self.features) > max_features:
                raise ValueError(
                    f"too many features: got {len(self.features)}, use at most {max_features}; "
                    "merge related features"
                )
            return self

    return _LimitedPlan


def make_features(
    problem: str, context: str, rules: str, llm: LLMClient, retries: int, max_features: int
) -> ManagerPlan:
    if len(problem) > MAX_PROBLEM_CHARS:
        problem = problem[:MAX_PROBLEM_CHARS] + _TRUNCATED
    prompt = prompts.load(
        "manager",
        problem=problem,
        context=context,
        rules=rules,
        max_features=max_features,
        schema=json.dumps(ManagerPlan.model_json_schema()),
    )
    return llm.complete_json(
        "planner",
        [{"role": "user", "content": prompt}],
        _limited_plan(max_features),
        agent="manager",
        retries=retries,
    )


def feature_request(feature: Feature, plan: ManagerPlan, answers: dict[str, str]) -> str:
    """Markdown request for one feature, sent to the Planner."""
    lines = [f"# Feature {feature.id}: {feature.title}", "", feature.description, ""]
    lines += [CRITERIA_HEADING, *(f"- {c}" for c in feature.acceptance_criteria), ""]
    if feature.contract:
        lines += [
            CONTRACT_HEADING,
            *(f"- {c}" for c in feature.contract),
            "",
        ]
    lines += ["## Overall problem", plan.summary, "", "## Assumptions"]
    lines += [f"- {a}" for a in plan.assumptions]
    for q in plan.questions:
        answer = answers.get(q.id, "").strip()
        if answer:
            lines.append(f"- Q: {q.question} A: {answer}")
        else:
            lines.append(f"- Q: {q.question} A (assumed): {q.default_assumption}")
    return "\n".join(lines) + "\n"


def contract_of(request: str) -> list[str]:
    """The Fixed contract items `feature_request` wrote into `request`; [] when it has none."""
    return _items(request, CONTRACT_HEADING)


def criteria_of(request: str) -> list[str]:
    """The acceptance criteria `feature_request` wrote into `request`; [] when it has none."""
    return _items(request, CRITERIA_HEADING)


def _items(request: str, heading: str) -> list[str]:
    """The list under `heading`. Each item starts with "- "; a line without it continues the item above (an item
    with a line break)."""
    items: list[str] = []
    lines = request.splitlines()
    try:
        start = lines.index(heading) + 1
    except ValueError:
        return items
    for line in lines[start:]:
        if not line.strip() or line.startswith("## "):
            break
        if line.startswith("- "):
            items.append(line[2:])
        elif items:
            items[-1] += "\n" + line
    return items
