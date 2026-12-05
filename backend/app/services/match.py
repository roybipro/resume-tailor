"""Load stored data and score it (FR-8). Read-only: nothing is written."""

from sqlalchemy.orm import Session

from app.match.coverage import score_profile, score_tailored
from app.schemas.jd import JDAnalysis
from app.schemas.match import MatchReport
from app.schemas.profile import MasterProfile
from app.services.profiles import get_current
from app.services.tailoring import JobNotAnalyzedError, get_job, get_tailored, stored_resume


def match_for_job(db: Session, *, job_id: str, profile_id: str) -> MatchReport:
    """Coverage of the CURRENT version of ``profile_id`` against the job.

    Raises ``ProfileNotFoundError``, ``VersionNotFoundError``, ``JobNotFoundError`` or
    ``JobNotAnalyzedError``.
    """
    _, version = get_current(db, profile_id)
    job = get_job(db, job_id)
    if not job.analysis:
        raise JobNotAnalyzedError(job_id)
    report = score_profile(
        MasterProfile.model_validate(version.data), JDAnalysis.model_validate(job.analysis)
    )
    return report.model_copy(
        update={"job_id": job.id, "profile_id": profile_id, "profile_version_id": version.id}
    )


def match_for_tailored(db: Session, tailored_id: str) -> MatchReport:
    """Coverage of a stored tailored resume against its job."""
    row = get_tailored(db, tailored_id)
    job = get_job(db, row.job_id)
    if not job.analysis:
        raise JobNotAnalyzedError(job.id)
    report = score_tailored(stored_resume(row), JDAnalysis.model_validate(job.analysis))
    return report.model_copy(
        update={
            "job_id": job.id,
            "profile_version_id": row.profile_version_id,
            "tailored_id": row.id,
        }
    )
