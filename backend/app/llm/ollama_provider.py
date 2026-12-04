"""Local Ollama provider (``/api/chat`` with a JSON-schema ``format``)."""

import time

import httpx
from pydantic import BaseModel

from app.llm.base import JSONProvider, LLMUnavailableError, Message, RawCompletion, Usage


class OllamaProvider(JSONProvider):
    name = "ollama"

    def __init__(
        self,
        base_url: str,
        model: str,
        *,
        client: httpx.Client | None = None,
        timeout: float = 120.0,
    ) -> None:
        self.model = model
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
        try:
            response = self._client.post(self._url, json=payload)
            response.raise_for_status()
            data = response.json()
            text = str(data["message"]["content"])
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            raise LLMUnavailableError(f"Ollama request failed ({type(exc).__name__})") from exc
        latency_ms = int((time.perf_counter() - started) * 1000)
        usage = Usage(int(data.get("prompt_eval_count") or 0), int(data.get("eval_count") or 0))
        return RawCompletion(text=text, usage=usage, latency_ms=latency_ms, model=self.model)
