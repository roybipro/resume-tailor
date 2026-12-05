"""Deterministic, offline provider used by every test (and by default in dev).

Output is produced by *handlers* registered per schema type; tests can also script raw replies
to exercise the retry path.
"""

import json
from collections import deque
from collections.abc import Callable, Iterable
from typing import Any

from pydantic import BaseModel

from app.llm.base import JSONProvider, LLMError, Message, RawCompletion, Usage

FakeHandler = Callable[[str, list[Message]], dict[str, Any]]

_HANDLERS: dict[type[BaseModel], FakeHandler] = {}
_defaults_loaded = False


def register_fake_handler(schema_type: type[BaseModel], fn: FakeHandler) -> None:
    """``fn(system, messages)`` returns a dict that validates against ``schema_type``."""
    _HANDLERS[schema_type] = fn


def _load_default_handlers() -> None:
    global _defaults_loaded
    if not _defaults_loaded:
        _defaults_loaded = True
        import app.cover.fake_handler  # noqa: F401  (registers the cover-letter handler)
        import app.jd.fake_handler  # noqa: F401  (registers the JD-analysis handler)
        import app.tailor.fake_handler  # noqa: F401  (registers the tailoring handler)


def _estimate_tokens(*texts: str) -> int:
    return max(1, sum(len(t) for t in texts) // 4)


class FakeProvider(JSONProvider):
    name = "fake"

    def __init__(self, *, model: str = "fake-1", script: Iterable[str] = ()) -> None:
        self.model = model
        self._script: deque[str] = deque(script)
        self.calls: list[tuple[str, list[Message]]] = []
        _load_default_handlers()

    @property
    def call_count(self) -> int:
        return len(self.calls)

    def complete_text(
        self,
        *,
        system: str,
        messages: list[Message],
        schema: type[BaseModel],
        max_tokens: int,
        temperature: float = 0,
    ) -> RawCompletion:
        self.calls.append((system, list(messages)))
        if self._script:
            text = self._script.popleft()
        else:
            handler = _HANDLERS.get(schema)
            if handler is None:
                raise LLMError(f"no fake handler registered for {schema.__name__}")
            text = json.dumps(handler(system, messages), sort_keys=True)
        usage = Usage(
            _estimate_tokens(system, *(m.content for m in messages)), _estimate_tokens(text)
        )
        return RawCompletion(text=text, usage=usage, latency_ms=0, model=self.model)
