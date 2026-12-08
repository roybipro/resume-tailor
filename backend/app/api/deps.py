"""Dependencies shared by the API routers: LLM provider, rate limiting, telemetry recorder."""

import threading
import time
from functools import lru_cache
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from app.api.errors import ApiError, llm_http_error
from app.core.config import get_settings
from app.core.telemetry import RunRecorder
from app.db.session import get_db
from app.llm.base import LLMProvider, LLMUnavailableError
from app.llm.registry import get_provider
from app.services.telemetry import DbRunRecorder

Db = Annotated[Session, Depends(get_db)]


def provider_dep() -> LLMProvider:
    try:
        return get_provider(get_settings())
    except LLMUnavailableError as exc:
        raise llm_http_error(exc) from exc


class TokenBucketLimiter:
    """Simple in-process token bucket per key (client host)."""

    def __init__(self, per_minute: int, *, max_keys: int = 10_000) -> None:
        self._rate = max(per_minute, 1) / 60.0
        self._capacity = float(max(per_minute, 1))
        self._max_keys = max_keys
        self._buckets: dict[str, tuple[float, float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        with self._lock:
            tokens, last = self._buckets.get(key, (self._capacity, now))
            tokens = min(self._capacity, tokens + (now - last) * self._rate)
            allowed = tokens >= 1.0
            if allowed:
                tokens -= 1.0
            if key not in self._buckets and len(self._buckets) >= self._max_keys:
                self._buckets.pop(next(iter(self._buckets)))
            self._buckets[key] = (tokens, now)
            return allowed


@lru_cache
def _default_limiter() -> TokenBucketLimiter:
    return TokenBucketLimiter(get_settings().jd_rate_limit_per_minute)


def rate_limit_dep(request: Request) -> None:
    host = request.client.host if request.client else "unknown"
    if not _default_limiter().allow(host):
        raise ApiError(429, "Too many requests. Try again shortly.", code="rate_limited")


def recorder_dep(db: Db) -> RunRecorder:
    return DbRunRecorder(db)
