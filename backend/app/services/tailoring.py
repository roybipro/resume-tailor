"""Tailoring service: load the current profile version and the job analysis, run the engine,
store the result as an immutable ``tailored_resumes`` row.

Functions flush but never commit: the caller (API layer) owns the transaction.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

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


def get_job(db: Session, job_id: str) -> Job:
    job = db.scalars(select(Job).where(Job.id == job_id, Job.user_id == LOCAL_USER_ID)).first()
    if job is None:
        raise JobNotFoundError(job_id)
    return job


def tailor_for_job(
    db: Session,
    *,
    profile_id: str,
    job_id: str,
    max_pages: Literal[1, 2],
    provider: LLMProvider,
    recorder: RunRecorder,
    page_counter: PageCounter | None = None,
    reranker: DenseReranker | None = None,
    verifier: Verifier | None = None,
    policy: VerificationPolicy = "revert",
) -> TailoringOutcome:
    """Tailor the CURRENT version of ``profile_id`` to ``job_id`` and store the result.

    Raises ``ProfileNotFoundError``, :class:`JobNotFoundError`, :class:`JobNotAnalyzedError`,
    or ``TailorInvariantError`` (a bug: the grounding invariant failed).
    """
    _, version = get_current(db, profile_id)
    job = get_job(db, job_id)
    if not job.analysis:
        raise JobNotAnalyzedError(job_id)
    profile = MasterProfile.model_validate(version.data)
    analysis = JDAnalysis.model_validate(job.analysis)
    result = tailor_resume(
        profile,
        analysis,
        provider=provider,
        recorder=recorder,
        budget=PageBudget(max_pages=max_pages),
        profile_version_id=version.id,
        job_id=job.id,
        page_counter=page_counter,
        reranker=reranker,
        verifier=verifier,
        policy=policy,
    )
    row = TailoredResumeRow(
        user_id=LOCAL_USER_ID,
        job_id=job.id,
        profile_version_id=version.id,
        data=result.resume.model_dump(mode="json"),
        # Written on INSERT: the row (report included) is immutable afterwards.
        report=result.report.to_json(result.status),
        # Explicit (not the server's transaction time) so rows made in one transaction still
        # list newest first.
        created_at=datetime.now(UTC),
    )
    db.add(row)
    db.flush()
    return TailoringOutcome(row, result)


def get_tailored(db: Session, tailored_id: str) -> TailoredResumeRow:
    row = db.scalars(
        select(TailoredResumeRow).where(
            TailoredResumeRow.id == tailored_id, TailoredResumeRow.user_id == LOCAL_USER_ID
        )
    ).first()
    if row is None:
        raise TailoredNotFoundError(tailored_id)
    return row


def list_tailored(db: Session, job_id: str | None = None) -> list[TailoredResumeRow]:
    stmt = select(TailoredResumeRow).where(TailoredResumeRow.user_id == LOCAL_USER_ID)
    if job_id is not None:
        stmt = stmt.where(TailoredResumeRow.job_id == job_id)
    stmt = stmt.order_by(TailoredResumeRow.created_at.desc(), TailoredResumeRow.id.desc())
    return list(db.scalars(stmt).all())


def stored_resume(row: TailoredResumeRow) -> TailoredResume:
    return TailoredResume.model_validate(row.data)
