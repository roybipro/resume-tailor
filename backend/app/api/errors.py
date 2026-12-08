"""One mapping from LLM failures to HTTP errors, shared by every route that calls a model."""

from fastapi import HTTPException

from app.llm.base import (
    LLMAuthError,
    LLMRateLimitedError,
    LLMTimeoutError,
    LLMUnavailableError,
)

LLM_UNAVAILABLE_DETAIL = "The language model is currently unavailable."
LLM_RATE_LIMITED_DETAIL = "The language model is rate limited. Please try again shortly."
LLM_TIMEOUT_DETAIL = "The language model took too long to respond. Please try again."
LLM_AUTH_DETAIL = (
    "The language model rejected the API key. Operator: check RT_ANTHROPIC_API_KEY "
    "(it may be missing, invalid, or lack access)."
)


def llm_http_error(exc: LLMUnavailableError) -> HTTPException:
    """429 (+``Retry-After`` when known) / 504 / 502 / 503 for the provider failure ``exc``."""
    if isinstance(exc, LLMRateLimitedError):
        headers = None
        if exc.retry_after is not None:
            headers = {"Retry-After": str(max(1, int(-(-exc.retry_after // 1))))}
        return HTTPException(429, detail=LLM_RATE_LIMITED_DETAIL, headers=headers)
    if isinstance(exc, LLMTimeoutError):
        return HTTPException(504, detail=LLM_TIMEOUT_DETAIL)
    if isinstance(exc, LLMAuthError):
        return HTTPException(502, detail=LLM_AUTH_DETAIL)
    return HTTPException(503, detail=LLM_UNAVAILABLE_DETAIL)
