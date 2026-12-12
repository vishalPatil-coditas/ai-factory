import json

import pytest

from factory.agents.manager import MAX_PROBLEM_CHARS, feature_request, make_features
from factory.schemas import Feature, ManagerPlan, Question
from tests.fakes import FakeLLM


def _feature(n: int, **over) -> dict:
    base = {
        "id": f"f{n}",
        "title": f"Feature {n}",
        "description": f"do thing {n}",
        "acceptance_criteria": [f"thing {n} works"],
        "depends_on": [],
    }
    return {**base, **over}


def _plan(n_features: int, **over) -> str:
    plan = {
        "summary": "Overall problem",
        "features": [_feature(i) for i in range(1, n_features + 1)],
        "questions": [],
        "assumptions": ["python 3"],
    }
    return json.dumps({**plan, **over})


class CapturingLLM(FakeLLM):
    def __init__(self, replies):
        super().__init__(replies)
        self.messages: list[list[dict]] = []

    def complete(self, alias, messages, agent):
        self.messages.append(messages)
        return super().complete(alias, messages, agent)


def test_make_features_valid():
    llm = FakeLLM({"manager": [_plan(3)]})
    plan = make_features("problem", "ctx", "rules", llm, retries=3, max_features=8)
    assert isinstance(plan, ManagerPlan)
    assert [f.id for f in plan.features] == ["f1", "f2", "f3"]
    assert llm.calls == [("planner", "manager")]


def test_single_feature_problem():
    llm = FakeLLM({"manager": [_plan(1)]})
    plan = make_features("small", "ctx", "rules", llm, retries=3, max_features=8)
    assert len(plan.features) == 1


def test_too_many_features_retried():
    llm = CapturingLLM({"manager": [_plan(8), _plan(2)]})
    plan = make_features("p", "c", "r", llm, retries=3, max_features=2)
    assert len(plan.features) == 2
    assert len(llm.calls) == 2
    # the validation error (with the limit) was fed back to the model
    feedback = llm.messages[1][-1]["content"]
    assert "at most 2" in feedback


def test_too_many_features_exhausts_retries():
    from factory.errors import FactoryError

    llm = FakeLLM({"manager": [_plan(5), _plan(5)]})
    with pytest.raises(FactoryError):
        make_features("p", "c", "r", llm, retries=2, max_features=3)


def test_depends_on_must_be_earlier():
    bad = json.dumps(
        {
            "summary": "s",
            "features": [_feature(1, depends_on=["f2"]), _feature(2)],
            "questions": [],
            "assumptions": [],
        }
    )
    llm = FakeLLM({"manager": [bad, _plan(2)]})
    plan = make_features("p", "c", "r", llm, retries=3, max_features=8)
    assert len(llm.calls) == 2
    assert len(plan.features) == 2


def test_problem_with_braces_is_safe():
    problem = "use {name} and {{x}}"
    llm = CapturingLLM({"manager": [_plan(1)]})
    make_features(problem, "ctx {y}", "rules {z}", llm, retries=3, max_features=8)
    prompt = llm.messages[0][0]["content"]
    assert problem in prompt
    assert "ctx {y}" in prompt
    assert "rules {z}" in prompt


def test_long_problem_truncated():
    problem = "a" * (MAX_PROBLEM_CHARS + 5000)
    llm = CapturingLLM({"manager": [_plan(1)]})
    make_features(problem, "c", "r", llm, retries=3, max_features=8)
    prompt = llm.messages[0][0]["content"]
    assert "a" * MAX_PROBLEM_CHARS in prompt
    assert "a" * (MAX_PROBLEM_CHARS + 1) not in prompt
    assert "truncated" in prompt


def test_short_problem_not_truncated():
    llm = CapturingLLM({"manager": [_plan(1)]})
    make_features("short problem", "c", "r", llm, retries=3, max_features=8)
    assert "truncated" not in llm.messages[0][0]["content"]


def test_prompt_mentions_limit_and_contract_rule():
    llm = CapturingLLM({"manager": [_plan(1)]})
    make_features("p", "c", "r", llm, retries=3, max_features=5)
    prompt = llm.messages[0][0]["content"]
    assert "at most 5" in prompt
    assert "verbatim" in prompt


def _plan_obj(contract: list[str]) -> ManagerPlan:
    return ManagerPlan(
        summary="Build a calculator",
        features=[
            Feature(
                id="f1",
                title="Add",
                description="Implement add.",
                acceptance_criteria=["add(1, 2) == 3", "add handles floats"],
                contract=contract,
            )
        ],
        questions=[
            Question(id="q1", question="Which python?", default_assumption="3.12"),
            Question(id="q2", question="Rounding?", default_assumption="none"),
        ],
        assumptions=["stdlib only"],
    )


def test_feature_request_sections():
    plan = _plan_obj(["def add(a, b)"])
    text = feature_request(plan.features[0], plan, {"q1": "3.11"})
    order = [
        "# Feature f1: Add",
        "Implement add.",
        "## Acceptance criteria",
        "- add(1, 2) == 3",
        "## Fixed contract (use these names exactly)",
        "- def add(a, b)",
        "## Overall problem",
        "Build a calculator",
        "## Assumptions",
        "- stdlib only",
    ]
    pos = -1
    for part in order:
        nxt = text.index(part)
        assert nxt > pos, part
        pos = nxt
    assert "Q: Which python? A: 3.11" in text
    assert "Q: Rounding? A (assumed): none" in text


def test_feature_request_no_contract_section_when_empty():
    plan = _plan_obj([])
    text = feature_request(plan.features[0], plan, {})
    assert "Fixed contract" not in text
    assert "## Overall problem" in text


def test_feature_request_blank_answer_uses_default():
    plan = _plan_obj([])
    text = feature_request(plan.features[0], plan, {"q1": "  "})
    assert "Q: Which python? A (assumed): 3.12" in text


def test_contract_of_reads_back_what_feature_request_wrote():
    from factory.agents.manager import contract_of

    contract = ["def add(a, b) -> int", "POST /api/items returns 201", "two\nlines"]
    plan = _plan_obj(contract)
    assert contract_of(feature_request(plan.features[0], plan, {})) == contract
    assert contract_of(feature_request(_plan_obj([]).features[0], _plan_obj([]), {})) == []
    assert contract_of("# Feature f1: x\n\nno sections\n") == []


def test_manager_prompt_asks_for_examples_coverage_and_names():
    llm = FakeLLM({"manager": [_plan(1)]})
    make_features("p", "c", "r", llm, retries=1, max_features=3)
    prompt = llm.prompts[0][1]
    assert "`pluck('a')` on `[{a:1},{b:2}]` returns `[1]`" in prompt  # doubled braces render as single ones
    assert "Every requirement in the problem statement" in prompt
    assert "pick one name yourself" in prompt
    assert "changes existing behaviour" in prompt
    assert "Before you answer, check:" in prompt


RULES = """### rules/potato.md
# House standard: login with Potato

Applies when the feature adds or changes sign-in, sign-out, sessions or the current user.

## Must

- Use Potato's Authorization Code flow with PKCE.
- Never write your own password login.

### rules/sunset-ui.md
<!-- factory: only-if-repo-uses sunset-ui -->
# House standard: web UI with Sunset UI

Applies when the feature adds or changes a web front end.

Import components from the package.

### AGENTS.md
Use pnpm. Run the tests with pnpm test.
"""


def test_manager_rules_keeps_each_title_and_applies_line_only():
    from factory.agents.manager import RULES_NOTE, manager_rules

    text = manager_rules(RULES)
    assert text.startswith(RULES_NOTE)
    assert "### rules/potato.md\n# House standard: login with Potato\nApplies when the feature adds" in text
    assert "### rules/sunset-ui.md\n# House standard: web UI with Sunset UI\nApplies when" in text
    assert "PKCE" not in text and "Import components" not in text
    assert "### AGENTS.md\nUse pnpm. Run the tests with pnpm test." in text  # no Applies line: kept


def test_manager_rules_cuts_a_long_file_without_applies_line_and_keeps_empty_rules():
    from factory.agents.manager import RULE_KEEP_CHARS, manager_rules

    text = manager_rules("### AGENTS.md\n" + "x" * (RULE_KEEP_CHARS + 50))
    assert "x" * RULE_KEEP_CHARS in text and "x" * (RULE_KEEP_CHARS + 1) not in text
    assert "[... cut for the manager ...]" in text
    assert manager_rules("") == ""


def test_manager_prompt_asks_for_the_smallest_grounded_plan():
    from factory import prompts

    text = prompts.load("manager", problem="p", context="c", rules="r", max_features=3, schema="{}")
    assert "Plan the smallest change" in text
    assert "Do not add database columns" in text
    assert "must name the file it comes from" in text
    assert "source excerpts" in text
    assert "Never make a feature that only adds or updates tests" in text
