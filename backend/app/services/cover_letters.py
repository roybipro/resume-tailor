"""Cover letter service (FR-13): load a stored tailored resume's EXPORTABLE view, its profile
version and job analysis, run the cover engine, store the result as an immutable row.

Functions flush but never commit: the caller (API layer) owns the transaction. Loading, the
LLM run and storing are separate steps so the API can end its transaction between them.
"""

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.telemetry import RunRecorder
from app.cover.engine import CoverResult, generate_cover_letter
from app.cover.schemas import CoverLetter, CoverReport
from app.db.models import LOCAL_USER_ID, ProfileVersion
from app.db.models import CoverLetter as CoverLetterRow
from app.llm.base import LLMProvider
from app.schemas.jd import JDAnalysis
from app.schemas.profile import MasterProfile
from app.schemas.tailored import TailoredResume
from app.services.decisions import exportable_resume
from app.services.tailoring import JobNotAnalyzedError, get_job, get_tailored
from app.verify.verifier import Verifier


class CoverLetterNotFoundError(Exception):
    """No cover letter with that ID."""


@dataclass(frozen=True)
class CoverInputs:
    """Plain data (no ORM objects) so the DB transaction can end before the LLM work."""

    tailored_id: str
    profile: MasterProfile
    resume: TailoredResume
    analysis: JDAnalysis
    job_id: str
    job_title: str
    company: str


def load_cover_inputs(db: Session, tailored_id: str) -> CoverInputs:
    """Raises ``TailoredNotFoundError``, ``JobNotFoundError`` or ``JobNotAnalyzedError``."""
    tailored = get_tailored(db, tailored_id)
    job = get_job(db, tailored.job_id)
    if not job.analysis:
        raise JobNotAnalyzedError(job.id)
    version = db.get(ProfileVersion, tailored.profile_version_id)
    if version is None:  # FK cascade makes this unreachable; keep the type checker honest
        raise CoverLetterNotFoundError(tailored_id)
    analysis = JDAnalysis.model_validate(job.analysis)
    return CoverInputs(
        tailored_id=tailored.id,
        profile=MasterProfile.model_validate(version.data),
        resume=exportable_resume(db, tailored),
        analysis=analysis,
        job_id=job.id,
        job_title=job.title or analysis.title,
        company=job.company or analysis.company,
    )


def run_cover_letter(
    inputs: CoverInputs,
    *,
    provider: LLMProvider,
    recorder: RunRecorder,
    verifier: Verifier | None = None,
) -> CoverResult:
    """The slow part (LLM calls): touches no database.

    Raises ``CoverInvariantError`` (a bug: the grounding invariant failed).
    """
    return generate_cover_letter(
        inputs.profile,
        inputs.resume,
        inputs.analysis,
        provider=provider,
        recorder=recorder,
        verifier=verifier,
        job_title=inputs.job_title,
        company=inputs.company,
        job_id=inputs.job_id,
    )


def store_cover_letter(db: Session, tailored_id: str, result: CoverResult) -> CoverLetterRow:
    row = CoverLetterRow(
        user_id=LOCAL_USER_ID,
        tailored_resume_id=tailored_id,
        data=result.letter.model_dump(mode="json"),
        report=result.report.model_dump(mode="json"),
        created_at=datetime.now(UTC),
    )
    db.add(row)
    db.flush()
    return row


def get_cover_letter(db: Session, cover_id: str) -> CoverLetterRow:
    row = db.scalars(
        select(CoverLetterRow).where(
            CoverLetterRow.id == cover_id, CoverLetterRow.user_id == LOCAL_USER_ID
        )
    ).first()
    if row is None:
        raise CoverLetterNotFoundError(cover_id)
    return row


def list_cover_letters(db: Session, tailored_id: str) -> list[CoverLetterRow]:
    stmt = (
        select(CoverLetterRow)
        .where(
            CoverLetterRow.user_id == LOCAL_USER_ID,
            CoverLetterRow.tailored_resume_id == tailored_id,
        )
        .order_by(CoverLetterRow.created_at.desc(), CoverLetterRow.id.desc())
    )
    return list(db.scalars(stmt).all())


def stored_letter(row: CoverLetterRow) -> CoverLetter:
    return CoverLetter.model_validate(row.data)


def stored_report(row: CoverLetterRow) -> CoverReport:
    return CoverReport.model_validate(row.report)
