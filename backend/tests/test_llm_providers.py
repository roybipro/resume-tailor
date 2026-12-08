import json
import sys
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from pydantic import BaseModel

from app.core.config import Settings
from app.llm.anthropic_provider import THINKING_HEADROOM_TOKENS, AnthropicProvider
from app.llm.base import (
    LLMAuthError,
    LLMOutputError,
    LLMRateLimitedError,
    LLMTimeoutError,
    LLMUnavailableError,
    Message,
)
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
    def __init__(
        self,
        content: list[Any] | None = None,
        stop_reason: str = "end_turn",
    ) -> None:
        self.requests: list[dict[str, Any]] = []
        self.content = content or [SimpleNamespace(type="text", text='{"answer": "42"}')]
        self.stop_reason = stop_reason

    def create(self, **kwargs: Any) -> Any:
        self.requests.append(kwargs)
        return SimpleNamespace(
            content=self.content,
            stop_reason=self.stop_reason,
            usage=SimpleNamespace(input_tokens=11, output_tokens=7),
            model="claude-test",
        )


def _anthropic(stub: _StubMessages, model: str = "claude-test") -> AnthropicProvider:
    return AnthropicProvider(model, client=SimpleNamespace(messages=stub))


def _ask(provider: AnthropicProvider) -> Any:
    return provider.complete_json(
        system="be brief", messages=[Message("user", "q")], schema=Out, max_tokens=50
    )


def test_anthropic_builds_request_with_stub_client() -> None:
    stub = _StubMessages()
    result = _ask(_anthropic(stub))
    assert result.parsed.answer == "42"
    assert (result.usage.input_tokens, result.usage.output_tokens) == (11, 7)
    req = stub.requests[0]
    assert req["model"] == "claude-test"
    assert req["system"][0]["text"].startswith("be brief")
    assert req["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert req["messages"] == [{"role": "user", "content": "q"}]


def test_anthropic_request_has_no_rejected_params_and_sets_effort() -> None:
    stub = _StubMessages()
    _ask(_anthropic(stub))
    req = stub.requests[0]
    for rejected in ("temperature", "top_p", "top_k", "thinking"):
        assert rejected not in req
    assert "budget_tokens" not in json.dumps(req)
    assert req["output_config"] == {"effort": "low"}


def test_anthropic_max_tokens_includes_thinking_headroom() -> None:
    stub = _StubMessages()
    _ask(_anthropic(stub))
    assert stub.requests[0]["max_tokens"] == 50 + THINKING_HEADROOM_TOKENS


def test_anthropic_default_model_is_current() -> None:
    assert Settings().anthropic_model == "claude-haiku-5-5"


def test_anthropic_skips_thinking_blocks() -> None:
    stub = _StubMessages(
        [
            SimpleNamespace(type="thinking", thinking="hmm", signature="s"),
            SimpleNamespace(type="text", text='{"answer": '),
            SimpleNamespace(type="text", text='"ok"}'),
        ]
    )
    assert _ask(_anthropic(stub)).parsed.answer == "ok"


def test_anthropic_refusal_raises_unavailable_without_content() -> None:
    stub = _StubMessages(
        [SimpleNamespace(type="text", text="secret refusal text")], stop_reason="refusal"
    )
    with pytest.raises(LLMUnavailableError) as info:
        _ask(_anthropic(stub))
    assert "secret refusal text" not in str(info.value)


def test_anthropic_max_tokens_stop_raises_output_error() -> None:
    stub = _StubMessages([SimpleNamespace(type="text", text='{"answer": "tru')], "max_tokens")
    with pytest.raises(LLMOutputError, match="max_tokens") as info:
        _ask(_anthropic(stub))
    assert "tru" not in str(info.value).replace("max_tokens", "")
    assert len(stub.requests) == 1


def test_anthropic_never_sends_trailing_assistant_turn() -> None:
    provider = _anthropic(_StubMessages())
    with pytest.raises(LLMUnavailableError, match="prefill"):
        provider.complete_text(
            system="s",
            messages=[Message("user", "q"), Message("assistant", "{")],
            schema=Out,
            max_tokens=5,
        )


def test_anthropic_schema_retry_request_ends_with_user_turn() -> None:
    stub = _StubMessages([SimpleNamespace(type="text", text="not json")])
    with pytest.raises(LLMOutputError):
        _ask(_anthropic(stub))
    assert len(stub.requests) == 3
    assert all(r["messages"][-1]["role"] == "user" for r in stub.requests)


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


def _fake_sdk(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def ctor(**kwargs: Any) -> Any:
        calls.append(kwargs)
        return SimpleNamespace(messages=None)

    monkeypatch.setitem(sys.modules, "anthropic", SimpleNamespace(Anthropic=ctor))
    return calls


def test_anthropic_provider_passes_configured_key(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.llm.registry import get_provider

    calls = _fake_sdk(monkeypatch)
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        llm_provider="anthropic",
        anthropic_api_key="sk-test-123",  # type: ignore[arg-type]
    )
    assert "sk-test-123" not in repr(settings)
    get_provider(settings)
    assert calls[0]["api_key"] == "sk-test-123"


def test_anthropic_provider_without_key_leaves_sdk_env_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.llm.registry import get_provider

    calls = _fake_sdk(monkeypatch)
    get_provider(Settings(_env_file=None, llm_provider="anthropic"))  # type: ignore[call-arg]
    assert "api_key" not in calls[0]


def test_anthropic_client_failure_message_names_both_vars(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(**kwargs: Any) -> Any:
        raise RuntimeError("no key")

    monkeypatch.setitem(sys.modules, "anthropic", SimpleNamespace(Anthropic=boom))
    with pytest.raises(LLMUnavailableError, match="RT_ANTHROPIC_API_KEY.*ANTHROPIC_API_KEY"):
        AnthropicProvider("claude-test")


# --- error taxonomy -------------------------------------------------------------------------


def _sdk_error(name: str, headers: dict[str, str] | None = None) -> Exception:
    exc = type(name, (Exception,), {})("secret-key-in-message")
    exc.response = SimpleNamespace(headers=headers or {})  # type: ignore[attr-defined]
    return exc


def _anthropic_raising(exc: Exception) -> AnthropicProvider:
    class Boom:
        def create(self, **_: Any) -> Any:
            raise exc

    return AnthropicProvider("m", client=SimpleNamespace(messages=Boom()))


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("RateLimitError", LLMRateLimitedError),
        ("APITimeoutError", LLMTimeoutError),
        ("AuthenticationError", LLMAuthError),
        ("PermissionDeniedError", LLMAuthError),
        ("InternalServerError", LLMUnavailableError),
    ],
)
def test_anthropic_maps_sdk_errors(name: str, expected: type[Exception]) -> None:
    with pytest.raises(LLMUnavailableError) as info:
        _ask(_anthropic_raising(_sdk_error(name)))
    assert type(info.value) is expected
    assert "secret" not in str(info.value)


def test_anthropic_rate_limit_carries_retry_after() -> None:
    with pytest.raises(LLMRateLimitedError) as info:
        _ask(_anthropic_raising(_sdk_error("RateLimitError", {"retry-after": "7"})))
    assert info.value.retry_after == 7.0
    with pytest.raises(LLMRateLimitedError) as info:
        _ask(_anthropic_raising(_sdk_error("RateLimitError", {"retry-after": "soon"})))
    assert info.value.retry_after is None


def test_anthropic_reads_cache_usage_and_defaults_to_zero() -> None:
    class Msgs(_StubMessages):
        def create(self, **kwargs: Any) -> Any:
            response = super().create(**kwargs)
            response.usage = SimpleNamespace(
                input_tokens=3,
                output_tokens=4,
                cache_creation_input_tokens=100,
                cache_read_input_tokens=None,
            )
            return response

    usage = _ask(_anthropic(Msgs())).usage
    assert (usage.cache_creation_input_tokens, usage.cache_read_input_tokens) == (100, 0)
    plain = _ask(_anthropic(_StubMessages())).usage
    assert plain.cache_creation_input_tokens == plain.cache_read_input_tokens == 0


def test_anthropic_client_gets_explicit_max_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _fake_sdk(monkeypatch)
    AnthropicProvider("m")
    assert calls[0]["max_retries"] == 2


def _ollama(handler: Any, sleeps: list[float]) -> OllamaProvider:
    return OllamaProvider(
        "http://x",
        "m",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=sleeps.append,
    )


def _ok() -> httpx.Response:
    return httpx.Response(
        200, json={"message": {"content": '{"answer": "1"}'}, "prompt_eval_count": 2}
    )


def test_ollama_retries_5xx_with_backoff_then_succeeds() -> None:
    seen: list[int] = []

    def handler(_: httpx.Request) -> httpx.Response:
        seen.append(1)
        return httpx.Response(503) if len(seen) < 3 else _ok()

    sleeps: list[float] = []
    assert _ask(_ollama(handler, sleeps)).parsed.answer == "1"  # type: ignore[arg-type]
    assert len(seen) == 3 and sleeps == [0.5, 1.0]


def test_ollama_timeout_exhausts_retries_as_timeout_error() -> None:
    n = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal n
        n += 1
        raise httpx.ReadTimeout("slow", request=request)

    sleeps: list[float] = []
    with pytest.raises(LLMTimeoutError):
        _ask(_ollama(handler, sleeps))  # type: ignore[arg-type]
    assert n == 3 and sleeps == [0.5, 1.0]


def test_ollama_connection_error_retried_then_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    sleeps: list[float] = []
    with pytest.raises(LLMUnavailableError) as info:
        _ask(_ollama(handler, sleeps))  # type: ignore[arg-type]
    assert type(info.value) is LLMUnavailableError and len(sleeps) == 2


def test_ollama_429_not_retried_and_carries_retry_after() -> None:
    n = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal n
        n += 1
        return httpx.Response(429, headers={"retry-after": "3"})

    sleeps: list[float] = []
    with pytest.raises(LLMRateLimitedError) as info:
        _ask(_ollama(handler, sleeps))  # type: ignore[arg-type]
    assert n == 1 and not sleeps and info.value.retry_after == 3.0


def test_ollama_4xx_not_retried() -> None:
    n = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal n
        n += 1
        return httpx.Response(400)

    with pytest.raises(LLMUnavailableError):
        _ask(_ollama(handler, []))  # type: ignore[arg-type]
    assert n == 1
