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
