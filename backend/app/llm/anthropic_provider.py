"""Anthropic provider. The ``anthropic`` SDK is an optional extra and imported lazily."""

import time
from typing import Any

from pydantic import BaseModel

from app.llm.base import (
    JSONProvider,
    LLMAuthError,
    LLMError,
    LLMOutputError,
    LLMRateLimitedError,
    LLMTimeoutError,
    LLMUnavailableError,
    Message,
    RawCompletion,
    Usage,
    parse_retry_after,
)

# Current Claude models think adaptively by default and those tokens count against
# ``max_tokens``, so the caller's budget gets this fixed headroom on top. Consequently the
# caller's ``max_tokens`` is NOT a hard cap on output: up to this many extra tokens may be spent
# (mostly on thinking). Thinking is neither
# configured nor disabled (Opus 5.5 rejects ``{"type": "disabled"}``); spend is steered with
# ``output_config.effort`` instead.
THINKING_HEADROOM_TOKENS = 8000
EFFORT = "low"

# The SDK already retries 429/5xx/connection errors with backoff; this is the only retry layer.
SDK_MAX_RETRIES = 2


def map_sdk_error(exc: Exception) -> LLMError:
    """Translate an Anthropic SDK exception. Only the type name is used in the message (it could
    otherwise echo request content). Classes are matched by name along the MRO so this works
    without importing the optional SDK (and with test doubles)."""
    names = {cls.__name__ for cls in type(exc).__mro__}
    label = f"Anthropic request failed ({type(exc).__name__})"
    if "RateLimitError" in names:
        headers = getattr(getattr(exc, "response", None), "headers", None)
        return LLMRateLimitedError(label, retry_after=parse_retry_after(headers))
    if "APITimeoutError" in names:
        return LLMTimeoutError(label)
    if names & {"AuthenticationError", "PermissionDeniedError"}:
        return LLMAuthError(label)
    return LLMUnavailableError(label)


INSTALL_HINT = (
    "The 'anthropic' package is not installed. Install it with: uv sync --extra anthropic"
)


class AnthropicProvider(JSONProvider):
    name = "anthropic"

    def __init__(
        self,
        model: str,
        *,
        client: Any | None = None,
        timeout: float = 120.0,
        api_key: str | None = None,
    ) -> None:
        self.model = model
        if client is None:
            try:
                import anthropic
            except ImportError as exc:
                raise LLMUnavailableError(INSTALL_HINT) from exc
            try:
                # Without an explicit key the SDK reads ANTHROPIC_API_KEY from the environment.
                kwargs: dict[str, Any] = {"timeout": timeout, "max_retries": SDK_MAX_RETRIES}
                if api_key:
                    kwargs["api_key"] = api_key
                client = anthropic.Anthropic(**kwargs)
            except Exception as exc:
                raise LLMUnavailableError(
                    f"Could not create the Anthropic client ({type(exc).__name__}); "
                    "is RT_ANTHROPIC_API_KEY (or ANTHROPIC_API_KEY) set?"
                ) from exc
        self._client = client

    def build_request(
        self, *, system: str, messages: list[Message], max_tokens: int, temperature: float
    ) -> dict[str, Any]:
        # ``temperature`` stays in the interface (ollama/fake use it) but is never sent: the
        # current API version returns 400 for temperature/top_p/top_k on every model.
        del temperature
        if messages and messages[-1].role == "assistant":
            raise LLMUnavailableError("Anthropic models reject assistant prefill (last turn)")
        return {
            "model": self.model,
            "max_tokens": max_tokens + THINKING_HEADROOM_TOKENS,
            "output_config": {"effort": EFFORT},
            # Cache the (static, long) system prompt across calls.
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            # Assistant prefill is rejected by these models: a request must end with a user turn.
            "messages": [{"role": m.role, "content": m.content} for m in messages],
        }

    def complete_text(
        self,
        *,
        system: str,
        messages: list[Message],
        schema: type[BaseModel],
        max_tokens: int,
        temperature: float = 0,
    ) -> RawCompletion:
        request = self.build_request(
            system=system, messages=messages, max_tokens=max_tokens, temperature=temperature
        )
        started = time.perf_counter()
        try:
            response = self._client.messages.create(**request)
        except Exception as exc:
            raise map_sdk_error(exc) from exc
        latency_ms = int((time.perf_counter() - started) * 1000)
        stop_reason = getattr(response, "stop_reason", None)
        if stop_reason == "refusal":
            # HTTP 200 but the model declined; never echo content.
            raise LLMUnavailableError("Anthropic model declined the request (stop_reason=refusal)")
        if stop_reason == "max_tokens":
            raise LLMOutputError(
                "Anthropic reply was cut off at max_tokens before the JSON was complete"
            )
        # Skip ``thinking`` (and any other non-text) blocks.
        text = "".join(
            block.text for block in response.content if getattr(block, "type", None) == "text"
        )
        raw_usage = response.usage
        usage = Usage(
            int(getattr(raw_usage, "input_tokens", 0) or 0),
            int(getattr(raw_usage, "output_tokens", 0) or 0),
            int(getattr(raw_usage, "cache_creation_input_tokens", 0) or 0),
            int(getattr(raw_usage, "cache_read_input_tokens", 0) or 0),
        )
        return RawCompletion(
            text=text, usage=usage, latency_ms=latency_ms, model=str(response.model or self.model)
        )
