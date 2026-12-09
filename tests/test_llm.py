import time

import pytest
from pydantic import BaseModel

from factory.config import Settings
from factory.errors import FactoryError
from factory.llm import preflight
from tests.fakes import FakeLLM


class Named(BaseModel):
    name: str


def test_complete_json_retries_then_succeeds():
    llm = FakeLLM({"planner": ["not json", '{"name": "x"}']})
    out = llm.complete_json("planner", [{"role": "user", "content": "go"}], Named, agent="planner")
    assert out.name == "x" and len(llm.calls) == 2


def test_complete_json_gives_up():
    llm = FakeLLM({"planner": ["bad"] * 3})
    with pytest.raises(FactoryError):
        llm.complete_json("planner", [], Named, agent="planner", retries=3)


def test_complete_json_strips_fences():
    llm = FakeLLM({"planner": ['```json\n{"name": "y"}\n```']})
    assert llm.complete_json("planner", [], Named, agent="planner").name == "y"


def test_preflight_proxy_down():
    s = Settings(proxy_url="http://localhost:59999")
    t = time.monotonic()
    with pytest.raises(FactoryError, match="LiteLLM proxy not reachable"):
        preflight(s)
    assert time.monotonic() - t < 5
