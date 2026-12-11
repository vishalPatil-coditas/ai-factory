import json

import pytest

from factory.agents.planner import make_plan
from factory.errors import FactoryError
from factory.prompts import load
from factory.schemas import Plan
from tests.fakes import FakeLLM

VALID = {
    "summary": "Add subtract",
    "acceptance_criteria": ["subtract(3, 1) == 2"],
    "tasks": [{"id": "t1", "description": "add subtract", "files": ["calc.py"]}],
    "test_plan": ["test subtract"],
    "assumptions": [],
}


def test_make_plan_uses_planner_alias():
    llm = FakeLLM({"planner": [json.dumps(VALID)]})
    plan = make_plan("add subtract", "CONTEXT", llm, retries=3)
    assert isinstance(plan, Plan)
    assert llm.calls[0] == ("planner", "planner")


def test_make_plan_retries_on_escaping_path():
    bad = {**VALID, "tasks": [{"id": "t1", "description": "d", "files": ["../x.py"]}]}
    llm = FakeLLM({"planner": [json.dumps(bad), json.dumps(VALID)]})
    plan = make_plan("r", "c", llm, retries=3)
    assert plan.tasks[0].files == ["calc.py"]
    assert len(llm.calls) == 2


def test_make_plan_fails_after_retries():
    bad = {**VALID, "tasks": []}
    llm = FakeLLM({"planner": [json.dumps(bad)] * 2})
    with pytest.raises(FactoryError):
        make_plan("r", "c", llm, retries=2)


def test_prompts_load_is_cwd_independent(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    text = load("planner", request="REQ", context="CTX", rules="RULES", schema="{SCHEMA}")
    assert "REQ" in text and "CTX" in text and "{SCHEMA}" in text
    assert "1-2 source files" in text


def test_make_plan_passes_rules_and_checkable_rule_instruction():
    llm = FakeLLM({"planner": [json.dumps(VALID)]})
    seen = []
    real = llm.complete

    def spy(alias, messages, agent):
        seen.append(messages[0]["content"])
        return real(alias, messages, agent)

    llm.complete = spy
    make_plan("r", "c", llm, retries=3, rules="Login uses Potato.")
    assert "Login uses Potato." in seen[0]
    assert "acceptance criteria" in seen[0].lower() and "rule" in seen[0].lower()
    make_plan("r", "c", FakeLLM({"planner": [json.dumps(VALID)]}), retries=3)  # rules are optional


def test_planner_schema_has_no_contract_and_prompt_names_it():
    llm = FakeLLM({"planner": [json.dumps(VALID)]})
    plan = make_plan("r", "c", llm, retries=3)
    prompt = llm.prompts[0][1]
    assert '"contract"' not in prompt  # the orchestrator sets it from the feature
    assert "Fixed contract" in prompt and "never drop or weaken" in prompt
    assert plan.contract == []
