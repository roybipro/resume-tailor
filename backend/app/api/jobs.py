"""``POST /jobs/analyze``: extract structured requirements from pasted JD text."""

import threading
import time
from functools import lru_cache
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.core.config import get_settings
from app.core.telemetry import LoggingRunRecorder, RunRecorder
from app.jd.sanitize import JDTooShortError
from app.jd.service import InMemoryJDCache, JDCache, analyze_jd_result
from app.llm.base import LLMOutputError, LLMProvider, LLMUnavailableError
from app.llm.registry import get_provider
from app.schemas.common import OptionalShortText, OptionalUrl
from app.schemas.jd import JDAnalysis

router = APIRouter(prefix="/jobs", tags=["jobs"])

MAX_REQUEST_JD_CHARS = 200_000
LLM_UNAVAILABLE_DETAIL = "The language model is currently unavailable."


class AnalyzeRequest(BaseModel):
    jd_text: Annotated[str, Field(max_length=MAX_REQUEST_JD_CHARS)]
    title: OptionalShortText = None
    company: OptionalShortText = None
    url: OptionalUrl = None  # stored by callers later; never fetched


class AnalyzeResponse(BaseModel):
    jd_hash: str
    analysis: JDAnalysis


def provider_dep() -> LLMProvider:
    try:
        return get_provider(get_settings())
    except LLMUnavailableError as exc:
        raise HTTPException(status_code=503, detail=LLM_UNAVAILABLE_DETAIL) from exc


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
        raise HTTPException(status_code=429, detail="Too many requests. Try again shortly.")


@lru_cache
def _default_cache() -> InMemoryJDCache:
    return InMemoryJDCache()


def cache_dep() -> JDCache:
    return _default_cache()


@lru_cache
def _default_recorder() -> LoggingRunRecorder:
    return LoggingRunRecorder()


def recorder_dep() -> RunRecorder:
    return _default_recorder()


@router.post("/analyze", response_model=AnalyzeResponse, dependencies=[Depends(rate_limit_dep)])
def analyze(
    body: AnalyzeRequest,
    provider: Annotated[LLMProvider, Depends(provider_dep)],
    cache: Annotated[JDCache, Depends(cache_dep)],
    recorder: Annotated[RunRecorder, Depends(recorder_dep)],
) -> AnalyzeResponse:
    try:
        result = analyze_jd_result(
            body.jd_text,
            title=body.title,
            company=body.company,
            provider=provider,
            cache=cache,
            recorder=recorder,
        )
    except JDTooShortError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except LLMUnavailableError as exc:
        raise HTTPException(status_code=503, detail=LLM_UNAVAILABLE_DETAIL) from exc
    except LLMOutputError as exc:
        raise HTTPException(
            status_code=502, detail="The model did not return a usable analysis. Try again."
        ) from exc
    return AnalyzeResponse(jd_hash=result.jd_hash, analysis=result.analysis)
