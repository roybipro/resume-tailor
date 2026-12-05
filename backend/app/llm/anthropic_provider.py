"""Anthropic provider. The ``anthropic`` SDK is an optional extra and imported lazily."""

import time
from typing import Any

from pydantic import BaseModel

from app.llm.base import JSONProvider, LLMUnavailableError, Message, RawCompletion, Usage

# Extra output room for adaptive thinking, which current models (Claude Haiku/Sonnet/Opus 5.x)
# run by default and which counts against ``max_tokens``. Without it the JSON answer can be cut
# off mid-object and fail validation.
THINKING_HEADROOM_TOKENS = 8000

# Models that predate adaptive thinking and the ``effort`` control; they get neither.
LEGACY_MODEL_PREFIXES = ("claude-haiku-4-5", "claude-3")

INSTALL_HINT = (
    "The 'anthropic' package is not installed. Install it with: uv sync --extra anthropic"
)


class AnthropicProvider(JSONProvider):
    name = "anthropic"

    def __init__(self, model: str, *, client: Any | None = None, timeout: float = 60.0) -> None:
        self.model = model
        if client is None:
            try:
                import anthropic
            except ImportError as exc:
                raise LLMUnavailableError(INSTALL_HINT) from exc
            try:
                # The SDK reads ANTHROPIC_API_KEY from the environment itself.
                client = anthropic.Anthropic(timeout=timeout)
            except Exception as exc:
                raise LLMUnavailableError(
                    f"Could not create the Anthropic client ({type(exc).__name__}); "
                    "is ANTHROPIC_API_KEY set?"
                ) from exc
        self._client = client

    def build_request(
        self, *, system: str, messages: list[Message], max_tokens: int, temperature: float
    ) -> dict[str, Any]:
        # ``temperature`` is accepted for interface compatibility but never sent: the SDK's
        # API version (2026-10-21) rejects any sampling parameter on every model with a 400.
        del temperature
        request: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens,
            # Cache the (static, long) system prompt across calls.
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": m.role, "content": m.content} for m in messages],
        }
        if not self.model.startswith(LEGACY_MODEL_PREFIXES):
            # Structured extraction/rewriting: keep thinking short and leave room for the answer.
            request["max_tokens"] = max_tokens + THINKING_HEADROOM_TOKENS
            request["output_config"] = {"effort": "low"}
        return request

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
            # Only the exception type: messages could echo request content.
            raise LLMUnavailableError(f"Anthropic request failed ({type(exc).__name__})") from exc
        latency_ms = int((time.perf_counter() - started) * 1000)
        if getattr(response, "stop_reason", None) == "refusal":
            raise LLMUnavailableError("Anthropic model declined the request (stop_reason=refusal)")
        text = "".join(
            block.text for block in response.content if getattr(block, "type", "text") == "text"
        )
        usage = Usage(
            int(getattr(response.usage, "input_tokens", 0) or 0),
            int(getattr(response.usage, "output_tokens", 0) or 0),
        )
        return RawCompletion(
            text=text, usage=usage, latency_ms=latency_ms, model=str(response.model or self.model)
        )
