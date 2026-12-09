"""``POST /jobs/analyze``: extract structured requirements from pasted JD text."""

from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.orm import defer

from app.api.deps import Db, provider_dep, rate_limit_dep, recorder_dep
from app.api.errors import ApiError, llm_http_error
from app.api.pagination import PageParams, set_total_count
from app.core.telemetry import InMemoryRunRecorder, RunRecorder
from app.db.models import LOCAL_USER_ID, JdDraft, Job
from app.jd.sanitize import JDTooShortError, hash_jd, sanitize_jd
from app.jd.service import JDCache, analyze_jd_result, cache_key
from app.llm.base import LLMError, LLMProvider, LLMUnavailableError
from app.schemas.common import OptionalShortText, OptionalUrl
from app.schemas.jd import JDAnalysis
from app.services.jobs import DbJDCache, create_job, find_cached_job
from app.services.telemetry import flush_runs

router = APIRouter(prefix="/jobs", tags=["jobs"])

MAX_REQUEST_JD_CHARS = 200_000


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


def cache_dep(db: Db) -> JDCache:
    return DbJDCache(db, end_read=True)  # don't hold a transaction open across the LLM call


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
    except (JDTooShortError, LLMError) as exc:
        flush_runs(buffer.records, recorder, db)
        if isinstance(exc, JDTooShortError):
            raise ApiError(422, str(exc), code="jd_too_short") from exc
        if isinstance(exc, LLMUnavailableError):
            raise llm_http_error(exc) from exc
        # LLMOutputError: the model answered, but not with a usable analysis
        raise ApiError(
            502,
            "The model did not return a usable analysis. Try again.",
            code="llm_bad_output",
        ) from exc
    except Exception:
        flush_runs(buffer.records, recorder, db)  # unexpected: keep the telemetry, then propagate
        raise
    key = cache_key(jd.text, provider, body.title, body.company)
    cache_hit = any(run.status == "cache_hit" for run in buffer.records)
    # A cache hit for the same JD (and URL) returns the job it came from instead of a duplicate.
    job = find_cached_job(db, key, body.url) if cache_hit else None
    if job is None:
        job = create_job(
            db,
            title=body.title or result.analysis.title,
            company=body.company or result.analysis.company,
            url=body.url,
            jd_text=jd.text,
            jd_hash=hash_jd(jd.text),
            analysis=result.analysis,
            cache_key=key,
        )
    db.commit()
    flush_runs(buffer.records, recorder, db, job_id=job.id)
    return AnalyzeResponse(job_id=job.id, jd_hash=result.jd_hash, analysis=result.analysis)


@router.post("/drafts", response_model=DraftCreated, dependencies=[Depends(rate_limit_dep)])
def create_draft(body: DraftRequest, db: Db) -> DraftCreated:
    """Store a JD captured by the browser extension; the web app imports it by id."""
    # Raw size is bounded by DraftRequest.jd_text max_length (422) before sanitising runs.
    try:
        jd = sanitize_jd(body.jd_text)
    except JDTooShortError as exc:
        raise ApiError(422, str(exc), code="jd_too_short") from exc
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
        raise ApiError(404, "Draft not found or expired.", code="draft_not_found")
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
def list_jobs(db: Db, page: PageParams, response: Response) -> list[JobSummary]:
    where = Job.user_id == LOCAL_USER_ID
    set_total_count(response, db.scalar(select(func.count()).select_from(Job).where(where)) or 0)
    rows = db.scalars(
        select(Job)
        .options(defer(Job.jd_text), defer(Job.analysis))  # the summary needs neither
        .where(where)
        .order_by(Job.created_at.desc(), Job.id.desc())
        .limit(page.limit)
        .offset(page.offset)
    ).all()
    return [_summary(j) for j in rows]


@router.get("/{job_id}", response_model=JobOut)
def get_job(job_id: str, db: Db) -> JobOut:
    job = db.scalars(select(Job).where(Job.id == job_id, Job.user_id == LOCAL_USER_ID)).first()
    if job is None:
        raise ApiError(404, "Job not found.", code="job_not_found")
    return JobOut(
        **_summary(job).model_dump(),
        jd_text=job.jd_text,
        analysis=JDAnalysis.model_validate(job.analysis) if job.analysis else None,
    )
