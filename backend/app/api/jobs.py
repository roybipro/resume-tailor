"""``POST /jobs/analyze``: extract structured requirements from pasted JD text."""

from functools import lru_cache
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.core.config import get_settings
from app.core.telemetry import LoggingRunRecorder, RunRecorder
from app.jd.sanitize import JDTooShortError, hash_jd, sanitize_jd
from app.jd.service import InMemoryJDCache, JDCache, analyze_jd
from app.llm.base import LLMOutputError, LLMProvider, LLMUnavailableError
from app.llm.registry import get_provider
from app.schemas.common import OptionalShortText, OptionalUrl
from app.schemas.jd import JDAnalysis

router = APIRouter(prefix="/jobs", tags=["jobs"])

MAX_REQUEST_JD_CHARS = 200_000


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
        raise HTTPException(status_code=503, detail=str(exc)) from exc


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


@router.post("/analyze", response_model=AnalyzeResponse)
def analyze(
    body: AnalyzeRequest,
    provider: Annotated[LLMProvider, Depends(provider_dep)],
    cache: Annotated[JDCache, Depends(cache_dep)],
    recorder: Annotated[RunRecorder, Depends(recorder_dep)],
) -> AnalyzeResponse:
    try:
        jd_hash = hash_jd(sanitize_jd(body.jd_text).text)
        analysis = analyze_jd(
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
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except LLMOutputError as exc:
        raise HTTPException(
            status_code=502, detail="The model did not return a usable analysis. Try again."
        ) from exc
    return AnalyzeResponse(jd_hash=jd_hash, analysis=analysis)
