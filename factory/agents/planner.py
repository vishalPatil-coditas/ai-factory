"""Planner agent: feature request + repo context -> validated Plan."""

import json

from factory import prompts
from factory.llm import LLMClient
from factory.schemas import Plan


def make_plan(request: str, context: str, llm: LLMClient, retries: int, rules: str = "") -> Plan:
    prompt = prompts.load(
        "planner",
        request=request,
        context=context,
        rules=rules.strip() or "(none)",
        schema=json.dumps(Plan.model_json_schema()),
    )
    return llm.complete_json(
        "planner", [{"role": "user", "content": prompt}], Plan, agent="planner", retries=retries
    )
