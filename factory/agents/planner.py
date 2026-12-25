"""Planner agent: feature request + repo context -> validated Plan."""

import json

from factory import prompts
from factory.agents.manager import criteria_of
from factory.ledger import same_text
from factory.llm import LLMClient
from factory.schemas import Plan

_ASK_AGAIN = """Your plan left out these acceptance criteria of the feature request:
{missing}

Send the whole plan again. Put each of them in "acceptance_criteria" with the words used here. If one was left out,
moved or corrected on purpose, keep it out and add an entry to "assumptions" that starts with the criterion's own words
and says why. Change nothing else."""


def _planner_schema() -> dict:
    """Plan's JSON schema without "contract": the orchestrator copies the feature's contract in itself."""
    schema = Plan.model_json_schema()
    schema["properties"].pop("contract", None)
    return schema


def missing_criteria(request: str, plan: Plan) -> list[str]:
    """The request's criteria that are neither in the plan nor named in its assumptions with a reason."""
    planned = {same_text(c) for c in plan.acceptance_criteria}
    reasons = [same_text(a) for a in plan.assumptions]
    return [c for c in criteria_of(request)
            if same_text(c) not in planned and not any(same_text(c) in r for r in reasons)]


def make_plan(request: str, context: str, llm: LLMClient, retries: int, rules: str = "") -> Plan:
    """The feature's plan. When it drops a criterion the Planner is asked once more; the better of the two plans is
    returned as it is (the prompt lets the Planner correct a wrong criterion, so none is forced back in)."""
    prompt = prompts.load(
        "planner",
        request=request,
        context=context,
        rules=rules.strip() or "(none)",
        schema=json.dumps(_planner_schema()),
    )
    messages = [{"role": "user", "content": prompt}]
    plan = llm.complete_json("planner", messages, Plan, agent="planner", retries=retries)
    missing = missing_criteria(request, plan)
    if not missing:
        return plan
    messages += [{"role": "assistant", "content": plan.model_dump_json(exclude={"contract"})},
                 {"role": "user", "content": _ASK_AGAIN.replace("{missing}", prompts.bullets(missing))}]
    try:
        again = llm.complete_json("planner", messages, Plan, agent="planner", retries=retries)
    except Exception:  # the plan in hand is valid: a provider error here must not cost the feature
        return plan
    return again if len(missing_criteria(request, again)) < len(missing) else plan
