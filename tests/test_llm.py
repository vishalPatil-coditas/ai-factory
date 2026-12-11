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


def test_proxy_client_waits_longer_than_the_proxy(tmp_path):
    """A free model's whole test file took over 180 s; the client must outwait litellm.yaml's request_timeout."""
    import yaml
    from pathlib import Path
    from factory.events import RunLog
    from factory.llm import LLM_TIMEOUT_S, ProxyLLM
    client = ProxyLLM(Settings(), RunLog(tmp_path / "events.jsonl")).client
    assert client.timeout == LLM_TIMEOUT_S and client.max_retries == 1
    proxy = yaml.safe_load((Path(__file__).parent.parent / "litellm.yaml").read_text(encoding="utf-8"))
    assert LLM_TIMEOUT_S > proxy["litellm_settings"]["request_timeout"] >= 300
