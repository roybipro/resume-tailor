"""Provider-agnostic LLM interface plus the shared structured-output (JSON + retry) helper."""

import json
import time
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, TypeVar, runtime_checkable

from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)

DEFAULT_MAX_RETRIES = 2


class LLMError(Exception):
    """Base class for every LLM failure.

    ``usage``/``attempts``/``latency_ms`` are filled in by :func:`structured_call` when a call
    fails after spending tokens, so telemetry can still record the cost. ``usage`` is ``None``
    when the failure happened before any reply (nothing was spent that we know of)."""

    usage: "Usage | None" = None
    attempts: int = 0
    latency_ms: int = 0


class LLMUnavailableError(LLMError):
    """The provider cannot be used (missing SDK/key, server down, request rejected)."""


class LLMRateLimitedError(LLMUnavailableError):
    """The provider answered 429. ``retry_after`` is the advertised wait in seconds, if any."""

    def __init__(self, message: str = "", *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class LLMTimeoutError(LLMUnavailableError):
    """The provider did not answer in time."""


class LLMAuthError(LLMUnavailableError):
    """The provider rejected the credentials (401/403): a bad or unauthorised API key."""


class LLMOutputError(LLMError):
    """The model never produced output that validates against the requested schema."""


def parse_retry_after(headers: Any) -> float | None:
    """Seconds from a ``Retry-After`` header (numeric form only), else ``None``."""
    try:
        value = float(headers.get("retry-after"))
    except (AttributeError, TypeError, ValueError):
        return None
    return value if value >= 0 else None


@dataclass(frozen=True)
class Message:
    role: Literal["user", "assistant"]
    content: str


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(
            self.input_tokens + other.input_tokens,
            self.output_tokens + other.output_tokens,
            self.cache_creation_input_tokens + other.cache_creation_input_tokens,
            self.cache_read_input_tokens + other.cache_read_input_tokens,
        )


@dataclass(frozen=True)
class RawCompletion:
    """One un-parsed model reply."""

    text: str
    usage: Usage = field(default_factory=Usage)
    latency_ms: int = 0
    model: str = ""


@dataclass(frozen=True)
class LLMResult[R: BaseModel]:
    """A validated object plus what it cost (summed over retries)."""

    parsed: R
    usage: Usage
    latency_ms: int
    model: str
    raw_text: str
    attempts: int = 1


@runtime_checkable
class TextCompleter(Protocol):
    """Low-level provider surface: one prompt in, raw text out."""

    name: str
    model: str

    def complete_text(
        self,
        *,
        system: str,
        messages: list[Message],
        schema: type[BaseModel],
        max_tokens: int,
        temperature: float = 0,
    ) -> RawCompletion: ...


class LLMProvider(Protocol):
    name: str
    model: str

    def complete_json(
        self,
        *,
        system: str,
        messages: list[Message],
        schema: type[T],
        max_tokens: int,
        temperature: float = 0,
    ) -> LLMResult[T]: ...


class JSONProvider:
    """Mixin giving a ``TextCompleter`` the ``LLMProvider.complete_json`` method."""

    name: str
    model: str

    def complete_json(
        self,
        *,
        system: str,
        messages: list[Message],
        schema: type[T],
        max_tokens: int,
        temperature: float = 0,
    ) -> LLMResult[T]:
        assert isinstance(self, TextCompleter)
        return structured_call(
            self,
            system=system,
            messages=messages,
            schema=schema,
            max_tokens=max_tokens,
            temperature=temperature,
        )


def schema_instructions(schema: type[BaseModel]) -> str:
    return (
        "Respond with ONLY one JSON object that validates against this JSON Schema. "
        "No prose, no markdown fences, no comments.\n"
        + json.dumps(schema.model_json_schema(), separators=(",", ":"))
    )


def extract_json_object(text: str) -> object:
    """Parse the single top-level JSON object in ``text`` (code fences/prose tolerated).

    Raises ``ValueError`` if there is none or more than one."""
    decoder = json.JSONDecoder()
    found: list[dict[str, object]] = []
    pos = text.find("{")
    while pos != -1:
        try:
            value, end = decoder.raw_decode(text, pos)
        except json.JSONDecodeError:
            pos = text.find("{", pos + 1)
            continue
        if isinstance(value, dict):
            found.append(value)
            pos = text.find("{", end)  # skip nested objects of the one just parsed
        else:
            pos = text.find("{", pos + 1)
    if not found:
        raise ValueError("no JSON object found in the reply")
    if len(found) > 1:
        raise ValueError("the reply contains more than one JSON object; reply with exactly one")
    return found[0]


def _describe(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        # include_input=False: never echo (possibly untrusted) values back.
        parts = [
            f"{'.'.join(str(p) for p in e['loc']) or '<root>'}: {e['msg']}"
            for e in exc.errors(include_input=False, include_url=False)
        ]
        return "; ".join(parts)[:1500]
    return str(exc)[:500]


def _attach(exc: LLMError, usage: Usage, attempts: int, latency: int, started: float) -> None:
    """Record spend so far on ``exc`` (only if some reply was received, or the error has none)."""
    if exc.usage is None and attempts > 0:
        exc.usage = usage
    exc.attempts = attempts
    exc.latency_ms = max(latency, int((time.perf_counter() - started) * 1000))


def structured_call[T: BaseModel](
    provider: TextCompleter,
    *,
    system: str,
    messages: list[Message],
    schema: type[T],
    max_tokens: int,
    temperature: float = 0,
    max_retries: int = DEFAULT_MAX_RETRIES,
) -> LLMResult[T]:
    """Ask for JSON matching ``schema``; on invalid output feed the error back and retry."""
    full_system = f"{system}\n\n{schema_instructions(schema)}"
    convo = list(messages)
    usage = Usage()
    latency = 0
    started = time.perf_counter()
    last_error = ""
    attempts = 0
    for attempt in range(1, max_retries + 2):
        try:
            raw = provider.complete_text(
                system=full_system,
                messages=convo,
                schema=schema,
                max_tokens=max_tokens,
                temperature=temperature,
            )
        except LLMError as exc:
            # A later attempt failed: keep what the earlier ones already cost.
            _attach(exc, usage, attempts, latency, started)
            raise
        attempts = attempt
        usage = usage + raw.usage
        latency = max(latency + raw.latency_ms, int((time.perf_counter() - started) * 1000))
        try:
            parsed = schema.model_validate(extract_json_object(raw.text))
        except (ValueError, ValidationError) as exc:  # ValidationError subclasses ValueError
            last_error = _describe(exc)
            convo = [
                *convo,
                Message("assistant", raw.text),
                Message(
                    "user",
                    f"Your reply was not valid: {last_error}\n"
                    "Reply again with ONLY the corrected JSON object.",
                ),
            ]
            continue
        return LLMResult(
            parsed=parsed,
            usage=usage,
            latency_ms=latency,
            model=raw.model or provider.model,
            raw_text=raw.text,
            attempts=attempt,
        )
    error = LLMOutputError(
        f"{provider.name}/{provider.model} did not return valid JSON for {schema.__name__} "
        f"after {max_retries + 1} attempts: {last_error}"
    )
    _attach(error, usage, attempts, latency, started)
    raise error
