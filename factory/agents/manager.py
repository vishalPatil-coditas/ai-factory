"""Manager agent: problem statement -> ordered features plus clarifying questions."""

import json

from pydantic import model_validator

from factory import prompts
from factory.llm import LLMClient
from factory.schemas import Feature, ManagerPlan

MAX_PROBLEM_CHARS = 30_000
_TRUNCATED = "\n[... problem truncated ...]"
CONTRACT_HEADING = "## Fixed contract (use these names exactly)"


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
    lines += ["## Acceptance criteria", *(f"- {c}" for c in feature.acceptance_criteria), ""]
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
    """The Fixed contract items `feature_request` wrote into `request`; [] when it has none.

    Each item starts with "- "; a line without it continues the item above (an item with a line break).
    """
    items: list[str] = []
    lines = request.splitlines()
    try:
        start = lines.index(CONTRACT_HEADING) + 1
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
