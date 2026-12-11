"""Planner agent: feature request + repo context -> validated Plan."""

import json

from factory import prompts
from factory.llm import LLMClient
from factory.schemas import Plan


def _planner_schema() -> dict:
    """Plan's JSON schema without "contract": the orchestrator copies the feature's contract in itself."""
    schema = Plan.model_json_schema()
    schema["properties"].pop("contract", None)
    return schema


def make_plan(request: str, context: str, llm: LLMClient, retries: int, rules: str = "") -> Plan:
    prompt = prompts.load(
        "planner",
        request=request,
        context=context,
        rules=rules.strip() or "(none)",
        schema=json.dumps(_planner_schema()),
    )
    return llm.complete_json(
        "planner", [{"role": "user", "content": prompt}], Plan, agent="planner", retries=retries
    )
