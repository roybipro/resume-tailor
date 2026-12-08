"""One mapping from failures to HTTP errors, plus the single error body shape.

Every error response is ``{"detail": <human message string>, "code": <snake_case code>}``;
validation errors also carry ``"errors"`` (a list of ``{"loc", "msg", "type"}``). ``detail`` is
always a string so clients can show it as is.
"""

from typing import Any

from fastapi import HTTPException
from pydantic import BaseModel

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


class ErrorItem(BaseModel):
    loc: list[str | int]
    msg: str
    type: str


class ErrorResponse(BaseModel):
    """The body of every error response."""

    detail: str
    code: str
    errors: list[ErrorItem] | None = None


STATUS_CODES: dict[int, str] = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    413: "payload_too_large",
    415: "unsupported_media_type",
    422: "validation_error",
    429: "rate_limited",
    500: "internal_error",
    502: "bad_gateway",
    503: "service_unavailable",
    504: "gateway_timeout",
}


class ApiError(HTTPException):
    """An :class:`HTTPException` with a stable machine-readable ``code`` and optional ``errors``."""

    def __init__(
        self,
        status_code: int,
        detail: str,
        *,
        code: str | None = None,
        errors: list[dict[str, Any]] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(status_code=status_code, detail=detail, headers=headers)
        self.code = code
        self.errors = errors


def error_body(
    status_code: int,
    detail: str,
    *,
    code: str | None = None,
    errors: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "detail": detail,
        "code": code or STATUS_CODES.get(status_code, "error"),
    }
    if errors is not None:
        body["errors"] = errors
    return body


def clean_errors(raw: Any) -> list[dict[str, Any]]:
    """Pydantic error dicts reduced to ``loc`` / ``msg`` / ``type`` (never the offending input,
    which could be resume text)."""
    return [
        {
            "loc": list(e.get("loc", ())),
            "msg": str(e.get("msg", "")),
            "type": str(e.get("type", "")),
        }
        for e in raw
    ]


def summarize_errors(errors: list[dict[str, Any]], *, limit: int = 3) -> str:
    """One human line for a validation error list, e.g. ``Invalid request: body.x: Field
    required (and 2 more)``."""
    parts = []
    for e in errors[:limit]:
        where = ".".join(str(p) for p in e["loc"])
        parts.append(f"{where}: {e['msg']}" if where else str(e["msg"]))
    extra = len(errors) - limit
    text = "Invalid request: " + "; ".join(parts) if parts else "Invalid request."
    return f"{text} (and {extra} more)" if extra > 0 else text


def validation_error(raw: Any, *, subject: str = "request") -> ApiError:
    errors = clean_errors(raw)
    summary = summarize_errors(errors).replace("Invalid request", f"Invalid {subject}", 1)
    return ApiError(422, summary, code="validation_error", errors=errors)


def llm_http_error(exc: LLMUnavailableError) -> ApiError:
    """429 (+``Retry-After`` when known) / 504 / 502 / 503 for the provider failure ``exc``."""
    if isinstance(exc, LLMRateLimitedError):
        headers = None
        if exc.retry_after is not None:
            headers = {"Retry-After": str(max(1, int(-(-exc.retry_after // 1))))}
        return ApiError(429, LLM_RATE_LIMITED_DETAIL, code="llm_rate_limited", headers=headers)
    if isinstance(exc, LLMTimeoutError):
        return ApiError(504, LLM_TIMEOUT_DETAIL, code="llm_timeout")
    if isinstance(exc, LLMAuthError):
        return ApiError(502, LLM_AUTH_DETAIL, code="llm_auth_failed")
    return ApiError(503, LLM_UNAVAILABLE_DETAIL, code="llm_unavailable")
