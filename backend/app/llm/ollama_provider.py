"""Local Ollama provider (``/api/chat`` with a JSON-schema ``format``)."""

import time
from collections.abc import Callable
from typing import Any

import httpx
from pydantic import BaseModel

from app.llm.base import (
    JSONProvider,
    LLMError,
    LLMRateLimitedError,
    LLMTimeoutError,
    LLMUnavailableError,
    Message,
    RawCompletion,
    Usage,
    parse_retry_after,
)

MAX_RETRIES = 2
BACKOFF_SECONDS = (0.5, 1.0)


class OllamaProvider(JSONProvider):
    name = "ollama"

    def __init__(
        self,
        base_url: str,
        model: str,
        *,
        client: httpx.Client | None = None,
        timeout: float = 120.0,
        max_retries: int = MAX_RETRIES,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.model = model
        self._max_retries = max_retries
        self._sleep = sleep
        self._url = f"{base_url.rstrip('/')}/api/chat"
        self._client = client or httpx.Client(timeout=timeout)

    def complete_text(
        self,
        *,
        system: str,
        messages: list[Message],
        schema: type[BaseModel],
        max_tokens: int,
        temperature: float = 0,
    ) -> RawCompletion:
        payload = {
            "model": self.model,
            "stream": False,
            "format": schema.model_json_schema(),
            "options": {"temperature": temperature, "num_predict": max_tokens},
            "messages": [
                {"role": "system", "content": system},
                *({"role": m.role, "content": m.content} for m in messages),
            ],
        }
        started = time.perf_counter()
        data = self._post_with_retries(payload)
        try:
            text = str(data["message"]["content"])
        except (KeyError, TypeError) as exc:
            raise LLMUnavailableError(f"Ollama request failed ({type(exc).__name__})") from exc
        latency_ms = int((time.perf_counter() - started) * 1000)
        usage = Usage(int(data.get("prompt_eval_count") or 0), int(data.get("eval_count") or 0))
        return RawCompletion(text=text, usage=usage, latency_ms=latency_ms, model=self.model)

    def _post_with_retries(self, payload: dict[str, Any]) -> dict[str, Any]:
        """POST with bounded exponential backoff on timeouts, connection errors and 5xx.
        429 and other 4xx are not retried (a 429 is surfaced with its ``Retry-After``)."""
        for attempt in range(self._max_retries + 1):
            outcome, retryable = self._try_once(payload)
            if not isinstance(outcome, LLMError):
                return outcome
            if not retryable or attempt >= self._max_retries:
                raise outcome
            self._sleep(BACKOFF_SECONDS[min(attempt, len(BACKOFF_SECONDS) - 1)])
        raise AssertionError("unreachable")  # pragma: no cover

    def _try_once(self, payload: dict[str, Any]) -> tuple[dict[str, Any] | LLMError, bool]:
        try:
            response = self._client.post(self._url, json=payload)
            response.raise_for_status()
            data = response.json()
        except httpx.TimeoutException as exc:
            return LLMTimeoutError(f"Ollama request failed ({type(exc).__name__})"), True
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            label = f"Ollama request failed (HTTP {status})"
            if status == 429:
                return LLMRateLimitedError(
                    label, retry_after=parse_retry_after(exc.response.headers)
                ), False
            return LLMUnavailableError(label), status >= 500
        except httpx.TransportError as exc:  # connection refused/reset, DNS, ...
            return LLMUnavailableError(f"Ollama request failed ({type(exc).__name__})"), True
        except (httpx.HTTPError, ValueError) as exc:
            return LLMUnavailableError(f"Ollama request failed ({type(exc).__name__})"), False
        if not isinstance(data, dict):
            return LLMUnavailableError("Ollama request failed (unexpected reply)"), False
        return data, False
