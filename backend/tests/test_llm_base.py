import json

import pytest
from pydantic import BaseModel

from app.llm.base import (
    LLMOutputError,
    Message,
    extract_json_object,
    structured_call,
)
from app.llm.fake import FakeProvider, register_fake_handler


class Pet(BaseModel):
    name: str
    legs: int


register_fake_handler(Pet, lambda system, messages: {"name": "rex", "legs": 4})


def _call(provider: FakeProvider):  # type: ignore[no-untyped-def]
    return structured_call(
        provider, system="sys", messages=[Message("user", "hi")], schema=Pet, max_tokens=100
    )


def test_fake_is_deterministic() -> None:
    a = _call(FakeProvider())
    b = _call(FakeProvider())
    assert a.parsed == b.parsed == Pet(name="rex", legs=4)
    assert a.raw_text == b.raw_text
    assert a.usage == b.usage and a.usage.input_tokens > 0


def test_unregistered_schema_raises() -> None:
    class Other(BaseModel):
        x: int

    from app.llm.base import LLMError

    with pytest.raises(LLMError):
        structured_call(
            FakeProvider(), system="s", messages=[Message("user", "u")], schema=Other, max_tokens=5
        )


def test_schema_is_in_system_prompt() -> None:
    provider = FakeProvider()
    _call(provider)
    assert '"legs"' in provider.calls[0][0]


def test_retry_after_invalid_json_then_success() -> None:
    provider = FakeProvider(
        script=["not json at all", '{"name": "tom"}', '{"name":"tom","legs":4}']
    )
    result = _call(provider)
    assert result.parsed.name == "tom"
    assert result.attempts == 3
    assert provider.call_count == 3
    # The validation error is sent back to the model.
    last_messages = provider.calls[-1][1]
    assert last_messages[-2].role == "assistant"
    assert "legs" in last_messages[-1].content


def test_fails_after_retries() -> None:
    provider = FakeProvider(script=["nope"] * 5)
    with pytest.raises(LLMOutputError):
        _call(provider)
    assert provider.call_count == 3  # 1 attempt + 2 retries


def test_code_fences_and_prose_are_tolerated() -> None:
    text = "Sure!\n```json\n" + json.dumps({"name": "a", "legs": 2}) + "\n```\nDone."
    assert extract_json_object(text) == {"name": "a", "legs": 2}
    assert _call(FakeProvider(script=[text])).parsed.legs == 2


def test_error_feedback_does_not_echo_input_values() -> None:
    provider = FakeProvider(
        script=['{"name": "SECRET-VALUE", "legs": "many"}', '{"name":"a","legs":1}']
    )
    _call(provider)
    assert "SECRET-VALUE" not in provider.calls[1][1][-1].content


def test_failed_call_carries_usage_of_every_attempt() -> None:
    provider = FakeProvider(script=["nope"] * 3)
    with pytest.raises(LLMOutputError) as info:
        _call(provider)
    err = info.value
    assert err.attempts == 3 and err.usage is not None
    assert err.usage.input_tokens > 0 and err.usage.output_tokens > 0
    assert err.latency_ms >= 0


def test_provider_error_after_a_bad_reply_keeps_earlier_usage() -> None:
    from app.llm.base import LLMTimeoutError, RawCompletion, Usage

    class Flaky:
        name, model = "flaky", "m"

        def __init__(self) -> None:
            self.n = 0

        def complete_text(self, **_: object) -> RawCompletion:
            self.n += 1
            if self.n == 1:
                return RawCompletion("bad", Usage(10, 5, 2, 1))
            raise LLMTimeoutError("slow")

    with pytest.raises(LLMTimeoutError) as info:
        structured_call(
            Flaky(), system="s", messages=[Message("user", "q")], schema=Pet, max_tokens=5
        )
    assert info.value.usage == Usage(10, 5, 2, 1) and info.value.attempts == 1


def test_error_before_any_reply_has_no_usage() -> None:
    from app.llm.base import LLMTimeoutError, RawCompletion

    class Down:
        name, model = "down", "m"

        def complete_text(self, **_: object) -> RawCompletion:
            raise LLMTimeoutError("slow")

    with pytest.raises(LLMTimeoutError) as info:
        structured_call(
            Down(), system="s", messages=[Message("user", "q")], schema=Pet, max_tokens=5
        )
    assert info.value.usage is None


def test_new_errors_are_unavailable_subclasses() -> None:
    from app.llm.base import (
        LLMAuthError,
        LLMRateLimitedError,
        LLMTimeoutError,
        LLMUnavailableError,
    )

    assert LLMRateLimitedError("x", retry_after=2).retry_after == 2
    for cls in (LLMRateLimitedError, LLMTimeoutError, LLMAuthError):
        assert issubclass(cls, LLMUnavailableError)


def test_usage_addition_includes_cache_tokens() -> None:
    from app.llm.base import Usage

    assert Usage(1, 2, 3, 4) + Usage(10, 20, 30, 40) == Usage(11, 22, 33, 44)
