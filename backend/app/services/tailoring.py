"""Tailoring service: load the current profile version and the job analysis, run the engine,
store the result as an immutable ``tailored_resumes`` row.

Functions flush but never commit: the caller (API layer) owns the transaction. Loading, the
slow engine run and storing are separate steps so the API can end its transaction between them.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.orm import Session, defer

from app.core.telemetry import RunRecorder
from app.db.models import LOCAL_USER_ID, Job
from app.db.models import TailoredResume as TailoredResumeRow
from app.llm.base import LLMProvider
from app.schemas.jd import JDAnalysis
from app.schemas.profile import MasterProfile
from app.schemas.tailored import TailoredResume
from app.services.profiles import get_current
from app.tailor.budget import PageBudget, PageCounter
from app.tailor.engine import TailorResult, tailor_resume
from app.tailor.retrieval import DenseReranker
from app.verify.policy import VerificationPolicy
from app.verify.verifier import Verifier


class JobNotFoundError(Exception):
    """No job with that ID."""


class JobNotAnalyzedError(Exception):
    """The job exists but has no JD analysis to tailor against."""


class TailoredNotFoundError(Exception):
    """No tailored resume with that ID."""


@dataclass(frozen=True)
class TailoringOutcome:
    row: TailoredResumeRow
    result: TailorResult


@dataclass(frozen=True)
class TailorInputs:
    """Plain data (no ORM objects) so the DB transaction can end before the slow LLM work."""

    profile: MasterProfile
    analysis: JDAnalysis
    profile_version_id: str
    job_id: str


def get_job(db: Session, job_id: str) -> Job:
    job = db.scalars(select(Job).where(Job.id == job_id, Job.user_id == LOCAL_USER_ID)).first()
    if job is None:
        raise JobNotFoundError(job_id)
    return job


def load_tailor_inputs(db: Session, *, profile_id: str, job_id: str) -> TailorInputs:
    """Read the CURRENT version of ``profile_id`` and the analysis of ``job_id``.

    Raises ``ProfileNotFoundError``, ``VersionNotFoundError``, :class:`JobNotFoundError` or
    :class:`JobNotAnalyzedError`.
    """
    _, version = get_current(db, profile_id)
    job = get_job(db, job_id)
    if not job.analysis:
        raise JobNotAnalyzedError(job_id)
    return TailorInputs(
        profile=MasterProfile.model_validate(version.data),
        analysis=JDAnalysis.model_validate(job.analysis),
        profile_version_id=version.id,
        job_id=job.id,
    )


def run_tailoring(
    inputs: TailorInputs,
    *,
    max_pages: Literal[1, 2],
    provider: LLMProvider,
    recorder: RunRecorder,
    page_counter: PageCounter | None = None,
    reranker: DenseReranker | None = None,
    verifier: Verifier | None = None,
    policy: VerificationPolicy = "revert",
) -> TailorResult:
    """The slow part (LLM calls, page counting): touches no database.

    Raises ``TailorInvariantError`` (a bug: the grounding invariant failed).
    """
    return tailor_resume(
        inputs.profile,
        inputs.analysis,
        provider=provider,
        recorder=recorder,
        budget=PageBudget(max_pages=max_pages),
        profile_version_id=inputs.profile_version_id,
        job_id=inputs.job_id,
        page_counter=page_counter,
        reranker=reranker,
        verifier=verifier,
        policy=policy,
    )


def store_tailored(db: Session, inputs: TailorInputs, result: TailorResult) -> TailoredResumeRow:
    row = TailoredResumeRow(
        user_id=LOCAL_USER_ID,
        job_id=inputs.job_id,
        profile_version_id=inputs.profile_version_id,
        data=result.resume.model_dump(mode="json"),
        # Written on INSERT: the row (report included) is immutable afterwards.
        report=result.report.to_json(result.status),
        # Explicit (not the server's transaction time) so rows made in one transaction still
        # list newest first.
        created_at=datetime.now(UTC),
    )
    db.add(row)
    db.flush()
    return row


def get_tailored(db: Session, tailored_id: str) -> TailoredResumeRow:
    row = db.scalars(
        select(TailoredResumeRow).where(
            TailoredResumeRow.id == tailored_id, TailoredResumeRow.user_id == LOCAL_USER_ID
        )
    ).first()
    if row is None:
        raise TailoredNotFoundError(tailored_id)
    return row


def _tailored_filter(job_id: str | None) -> list[ColumnElement[bool]]:
    clauses = [TailoredResumeRow.user_id == LOCAL_USER_ID]
    if job_id is not None:
        clauses.append(TailoredResumeRow.job_id == job_id)
    return clauses


def count_tailored(db: Session, job_id: str | None = None) -> int:
    stmt = select(func.count()).select_from(TailoredResumeRow).where(*_tailored_filter(job_id))
    return db.scalar(stmt) or 0


def list_tailored(
    db: Session, job_id: str | None = None, *, limit: int | None = None, offset: int = 0
) -> list[TailoredResumeRow]:
    """Newest first; the (large, encrypted) ``data`` / ``report`` columns are not loaded."""
    stmt = (
        select(TailoredResumeRow)
        .options(defer(TailoredResumeRow.data), defer(TailoredResumeRow.report))
        .where(*_tailored_filter(job_id))
        .order_by(TailoredResumeRow.created_at.desc(), TailoredResumeRow.id.desc())
        .offset(offset)
        .limit(limit)
    )
    return list(db.scalars(stmt).all())


def stored_resume(row: TailoredResumeRow) -> TailoredResume:
    return TailoredResume.model_validate(row.data)
