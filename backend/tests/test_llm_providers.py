import json
import sys
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from pydantic import BaseModel

from app.core.config import Settings
from app.llm.anthropic_provider import THINKING_HEADROOM_TOKENS, AnthropicProvider
from app.llm.base import LLMUnavailableError, Message
from app.llm.fake import FakeProvider
from app.llm.ollama_provider import OllamaProvider
from app.llm.registry import get_provider


class Out(BaseModel):
    answer: str


def test_anthropic_missing_sdk_raises_with_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "anthropic", None)
    with pytest.raises(LLMUnavailableError, match="uv sync --extra anthropic"):
        AnthropicProvider("claude-test")


class _StubMessages:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> Any:
        self.requests.append(kwargs)
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text='{"answer": "42"}')],
            usage=SimpleNamespace(input_tokens=11, output_tokens=7),
            model="claude-test",
        )


def test_anthropic_builds_request_with_stub_client() -> None:
    stub = _StubMessages()
    provider = AnthropicProvider("claude-test", client=SimpleNamespace(messages=stub))
    result = provider.complete_json(
        system="be brief", messages=[Message("user", "q")], schema=Out, max_tokens=50
    )
    assert result.parsed.answer == "42"
    assert (result.usage.input_tokens, result.usage.output_tokens) == (11, 7)
    req = stub.requests[0]
    assert req["model"] == "claude-test" and req["max_tokens"] == 50 + THINKING_HEADROOM_TOKENS
    assert "temperature" not in req
    assert req["output_config"] == {"effort": "low"}
    assert req["system"][0]["text"].startswith("be brief")
    assert req["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert req["messages"] == [{"role": "user", "content": "q"}]


def test_anthropic_legacy_model_gets_no_effort_or_headroom() -> None:
    stub = _StubMessages()
    provider = AnthropicProvider("claude-haiku-4-5", client=SimpleNamespace(messages=stub))
    provider.complete_json(system="s", messages=[Message("user", "q")], schema=Out, max_tokens=50)
    req = stub.requests[0]
    assert req["max_tokens"] == 50 and "output_config" not in req and "temperature" not in req


def test_anthropic_refusal_raises_unavailable() -> None:
    class Refuses:
        def create(self, **_: Any) -> Any:
            return SimpleNamespace(
                content=[],
                usage=SimpleNamespace(input_tokens=1, output_tokens=0),
                model="m",
                stop_reason="refusal",
            )

    provider = AnthropicProvider("m", client=SimpleNamespace(messages=Refuses()))
    with pytest.raises(LLMUnavailableError, match="refusal"):
        provider.complete_json(
            system="s", messages=[Message("user", "q")], schema=Out, max_tokens=5
        )


def test_anthropic_wraps_sdk_errors_without_leaking_message() -> None:
    class Boom:
        def create(self, **_: Any) -> Any:
            raise RuntimeError("sk-ant-secret in message")

    provider = AnthropicProvider("m", client=SimpleNamespace(messages=Boom()))
    with pytest.raises(LLMUnavailableError) as info:
        provider.complete_json(
            system="s", messages=[Message("user", "q")], schema=Out, max_tokens=5
        )
    assert "sk-ant" not in str(info.value)


def test_ollama_with_mock_transport() -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/chat"
        seen.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "message": {"role": "assistant", "content": '{"answer": "hi"}'},
                "prompt_eval_count": 5,
                "eval_count": 3,
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = OllamaProvider("http://ollama.test:11434/", "llama-test", client=client)
    result = provider.complete_json(
        system="sys", messages=[Message("user", "q")], schema=Out, max_tokens=64
    )
    assert result.parsed.answer == "hi"
    assert (result.usage.input_tokens, result.usage.output_tokens) == (5, 3)
    body = seen[0]
    assert body["stream"] is False and body["model"] == "llama-test"
    assert body["format"]["properties"]["answer"]
    assert body["messages"][0]["role"] == "system"
    assert body["options"]["num_predict"] == 64


def test_ollama_http_error_is_unavailable() -> None:
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    provider = OllamaProvider("http://x", "m", client=client)
    with pytest.raises(LLMUnavailableError):
        provider.complete_json(
            system="s", messages=[Message("user", "q")], schema=Out, max_tokens=5
        )


def test_registry_picks_provider() -> None:
    assert isinstance(get_provider(Settings(llm_provider="fake")), FakeProvider)
    ollama = get_provider(Settings(llm_provider="ollama", ollama_model="m1"))
    assert ollama.name == "ollama" and ollama.model == "m1"
    with pytest.raises(LLMUnavailableError):
        get_provider(Settings(llm_provider="nope"))
