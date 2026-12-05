"""``POST /jobs/analyze``: extract structured requirements from pasted JD text."""

import threading
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.telemetry import InMemoryRunRecorder, RunRecorder
from app.db.models import LOCAL_USER_ID, JdDraft, Job
from app.db.session import get_db
from app.jd.sanitize import JDTooShortError, hash_jd, sanitize_jd
from app.jd.service import JDCache, analyze_jd_result, cache_key
from app.llm.base import LLMOutputError, LLMProvider, LLMUnavailableError
from app.llm.registry import get_provider
from app.schemas.common import OptionalShortText, OptionalUrl
from app.schemas.jd import JDAnalysis
from app.services.jobs import DbJDCache, create_job
from app.services.telemetry import DbRunRecorder

router = APIRouter(prefix="/jobs", tags=["jobs"])

MAX_REQUEST_JD_CHARS = 200_000
LLM_UNAVAILABLE_DETAIL = "The language model is currently unavailable."


class AnalyzeRequest(BaseModel):
    jd_text: Annotated[str, Field(max_length=MAX_REQUEST_JD_CHARS)]
    title: OptionalShortText = None
    company: OptionalShortText = None
    url: OptionalUrl = None  # stored by callers later; never fetched


DRAFT_TTL = timedelta(hours=24)
MAX_STORED_DRAFTS = 50


class DraftRequest(BaseModel):
    jd_text: Annotated[str, Field(max_length=MAX_REQUEST_JD_CHARS)]
    title: OptionalShortText = None
    company: OptionalShortText = None
    url: OptionalUrl = None  # stored for display only; never fetched


class DraftCreated(BaseModel):
    draft_id: str


class DraftOut(BaseModel):
    id: str
    jd_text: str
    title: str | None
    company: str | None
    url: str | None
    expires_at: datetime


class AnalyzeResponse(BaseModel):
    job_id: str
    jd_hash: str
    analysis: JDAnalysis


class JobSummary(BaseModel):
    id: str
    title: str
    company: str
    url: str | None
    jd_hash: str
    created_at: datetime


class JobOut(JobSummary):
    jd_text: str
    analysis: JDAnalysis | None


Db = Annotated[Session, Depends(get_db)]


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


def cache_dep(db: Db) -> JDCache:
    return DbJDCache(db)


def recorder_dep(db: Db) -> RunRecorder:
    return DbRunRecorder(db)


@router.post("/analyze", response_model=AnalyzeResponse, dependencies=[Depends(rate_limit_dep)])
def analyze(
    body: AnalyzeRequest,
    provider: Annotated[LLMProvider, Depends(provider_dep)],
    cache: Annotated[JDCache, Depends(cache_dep)],
    recorder: Annotated[RunRecorder, Depends(recorder_dep)],
    db: Db,
) -> AnalyzeResponse:
    # Runs are buffered so they can be written with the job id once the job row exists
    # (llm_runs rows are insert-only; on failure they are written without a job).
    buffer = InMemoryRunRecorder()
    try:
        jd = sanitize_jd(body.jd_text)
        result = analyze_jd_result(
            jd.text,
            title=body.title,
            company=body.company,
            provider=provider,
            cache=cache,
            recorder=buffer,
        )
    except Exception as exc:
        for run in buffer.records:
            recorder.record(run)
        if isinstance(exc, JDTooShortError):
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if isinstance(exc, LLMUnavailableError):
            raise HTTPException(status_code=503, detail=LLM_UNAVAILABLE_DETAIL) from exc
        if isinstance(exc, LLMOutputError):
            raise HTTPException(
                status_code=502, detail="The model did not return a usable analysis. Try again."
            ) from exc
        raise
    job = create_job(
        db,
        title=body.title or result.analysis.title,
        company=body.company or result.analysis.company,
        url=body.url,
        jd_text=jd.text,
        jd_hash=hash_jd(jd.text),
        analysis=result.analysis,
        cache_key=cache_key(jd.text, provider, body.title, body.company),
    )
    db.commit()
    for run in buffer.records:
        recorder.record(replace(run, job_id=job.id))
    return AnalyzeResponse(job_id=job.id, jd_hash=result.jd_hash, analysis=result.analysis)


@router.post("/drafts", response_model=DraftCreated, dependencies=[Depends(rate_limit_dep)])
def create_draft(body: DraftRequest, db: Db) -> DraftCreated:
    """Store a JD captured by the browser extension; the web app imports it by id."""
    # Raw size is bounded by DraftRequest.jd_text max_length (422) before sanitising runs.
    try:
        jd = sanitize_jd(body.jd_text)
    except JDTooShortError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    now = datetime.now(UTC)
    draft = JdDraft(
        user_id=LOCAL_USER_ID,
        jd_text=jd.text,
        title=body.title,
        company=body.company,
        url=body.url,
        expires_at=now + DRAFT_TTL,
    )
    db.add(draft)
    db.execute(delete(JdDraft).where(JdDraft.expires_at < now))  # opportunistic cleanup
    db.flush()
    # Per-user cap: keep only the newest MAX_STORED_DRAFTS drafts (evict the oldest).
    keep = (
        select(JdDraft.id)
        .where(JdDraft.user_id == LOCAL_USER_ID)
        .order_by(JdDraft.expires_at.desc(), JdDraft.id.desc())  # TTL is fixed: newest first
        .limit(MAX_STORED_DRAFTS)
    )
    db.execute(delete(JdDraft).where(JdDraft.user_id == LOCAL_USER_ID, JdDraft.id.not_in(keep)))
    db.commit()
    return DraftCreated(draft_id=draft.id)


@router.get("/drafts/{draft_id}", response_model=DraftOut, dependencies=[Depends(rate_limit_dep)])
def get_draft(draft_id: str, db: Db) -> DraftOut:
    draft = db.scalars(
        select(JdDraft).where(
            JdDraft.id == draft_id,
            JdDraft.user_id == LOCAL_USER_ID,
            JdDraft.expires_at > datetime.now(UTC),
        )
    ).first()
    if draft is None:
        raise HTTPException(status_code=404, detail="Draft not found or expired.")
    out = DraftOut(
        id=draft.id,
        jd_text=draft.jd_text,
        title=draft.title,
        company=draft.company,
        url=draft.url,
        expires_at=draft.expires_at,
    )
    db.delete(draft)  # one-time read: the draft is consumed by its first successful fetch
    db.commit()
    return out


def _summary(job: Job) -> JobSummary:
    return JobSummary(
        id=job.id,
        title=job.title,
        company=job.company,
        url=job.url,
        jd_hash=job.jd_hash,
        created_at=job.created_at,
    )


@router.get("", response_model=list[JobSummary])
def list_jobs(db: Db) -> list[JobSummary]:
    rows = db.scalars(
        select(Job)
        .where(Job.user_id == LOCAL_USER_ID)
        .order_by(Job.created_at.desc(), Job.id.desc())
    ).all()
    return [_summary(j) for j in rows]


@router.get("/{job_id}", response_model=JobOut)
def get_job(job_id: str, db: Db) -> JobOut:
    job = db.scalars(select(Job).where(Job.id == job_id, Job.user_id == LOCAL_USER_ID)).first()
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    return JobOut(
        **_summary(job).model_dump(),
        jd_text=job.jd_text,
        analysis=JDAnalysis.model_validate(job.analysis) if job.analysis else None,
    )
