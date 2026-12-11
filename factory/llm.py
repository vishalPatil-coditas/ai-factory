"""LLM client: abstract interface with JSON retries, and the LiteLLM-proxy implementation."""

import time
import urllib.error
import urllib.parse
import urllib.request
from abc import ABC, abstractmethod
from typing import TypeVar

import openai
from pydantic import BaseModel, ValidationError

from factory.config import Settings
from factory.errors import FactoryError
from factory.events import RunLog

T = TypeVar("T", bound=BaseModel)

# One model call may take minutes: a free model writing a whole test file took over 180 s on 11 Dec, so a test
# revision timed out three times and was lost. Wait longer than the proxy's request_timeout (litellm.yaml, 300 s)
# so the proxy's own retry or fallback can still answer; one client retry bounds a call at about 12 minutes.
LLM_TIMEOUT_S = 360
LLM_CLIENT_RETRIES = 1

_JSON_INSTRUCTION = "Respond with a single JSON object only. No prose, no markdown fences."


def _strip_fences(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        if text.rstrip().endswith("```"):
            text = text.rstrip()[:-3]
    return text.strip()


class LLMClient(ABC):
    @abstractmethod
    def complete(self, alias: str, messages: list[dict], agent: str) -> str:
        """Return the model's text reply."""

    def complete_json(
        self, alias: str, messages: list[dict], schema: type[T], agent: str, retries: int = 3
    ) -> T:
        convo = [*messages, {"role": "user", "content": _JSON_INSTRUCTION}]
        last_error = ""
        for _ in range(retries):
            reply = self.complete(alias, convo, agent)
            try:
                return schema.model_validate_json(_strip_fences(reply))
            except (ValidationError, ValueError) as e:
                last_error = str(e)
                convo = [
                    *convo,
                    {"role": "assistant", "content": reply},
                    {
                        "role": "user",
                        "content": f"That was not valid: {last_error}\n{_JSON_INSTRUCTION}",
                    },
                ]
        raise FactoryError(
            f"{agent}: no valid JSON after {retries} attempts. Last error: {last_error}"
        )


def served_by(resp, headers) -> dict:
    """Which model really answered (the proxy may have fallen back to another provider) and how many retries and
    fallbacks the proxy needed, from the reply and LiteLLM's response headers; only the fields that are there."""
    fields: dict = {}
    # the reply's own `model` is only the alias asked for; LiteLLM names the deployment that answered in a header
    model = headers.get("x-litellm-model-name") if headers is not None else None
    if isinstance(model, str) and model:
        fields["model"] = model
    for name, key in (("x-litellm-attempted-fallbacks", "fallbacks"), ("x-litellm-attempted-retries", "retries")):
        value = headers.get(name) if headers is not None else None
        if value not in (None, "") and str(value).isdigit():
            fields[key] = int(value)
    return fields


class ProxyLLM(LLMClient):
    def __init__(self, settings: Settings, log: RunLog):
        self.log = log
        self.client = openai.OpenAI(
            base_url=settings.proxy_url.rstrip("/") + "/v1",
            api_key=settings.proxy_key,
            timeout=LLM_TIMEOUT_S,
            max_retries=LLM_CLIENT_RETRIES,
        )

    def complete(self, alias: str, messages: list[dict], agent: str) -> str:
        start = time.monotonic()
        try:
            raw = self.client.chat.completions.with_raw_response.create(model=alias, messages=messages)
            resp = raw.parse()
        except Exception as e:
            self.log.log(
                agent, "llm_call", alias=alias, latency_s=round(time.monotonic() - start, 2),
                ok=False, error=str(e),
            )
            raise
        usage = resp.usage
        self.log.log(
            agent,
            "llm_call",
            alias=alias,
            prompt_tokens=usage.prompt_tokens if usage else None,
            completion_tokens=usage.completion_tokens if usage else None,
            latency_s=round(time.monotonic() - start, 2),
            ok=True,
            **served_by(resp, raw.headers),
        )
        return resp.choices[0].message.content or ""


def _probe_url(proxy_url: str) -> str:
    """Probe 127.0.0.1 when the host is "localhost": on Windows a closed port tries IPv6 then
    IPv4, which alone can take over 4 s."""
    parts = urllib.parse.urlsplit(proxy_url.rstrip("/"))
    if parts.hostname == "localhost":
        netloc = "127.0.0.1" + (f":{parts.port}" if parts.port else "")
        parts = parts._replace(netloc=netloc)
    return urllib.parse.urlunsplit(parts) + "/health/liveliness"


def preflight(settings: Settings) -> None:
    """Fail fast (well under 5 s) if the LiteLLM proxy is not up."""
    try:
        with urllib.request.urlopen(_probe_url(settings.proxy_url), timeout=1.5):
            return
    except (urllib.error.URLError, OSError) as e:
        raise FactoryError(
            f"LiteLLM proxy not reachable at {settings.proxy_url} \u2014 run `uv run factory proxy`"
        ) from e
