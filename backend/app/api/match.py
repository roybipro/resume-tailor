"""Match report (FR-8): coverage of a profile or tailored resume against a job."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.schemas.common import RequiredId
from app.schemas.match import MatchReport
from app.services import match as service
from app.services.profiles import ProfileNotFoundError, VersionNotFoundError
from app.services.tailoring import JobNotAnalyzedError, JobNotFoundError, TailoredNotFoundError

router = APIRouter(tags=["match"])
Db = Annotated[Session, Depends(get_db)]

NOT_ANALYZED = "The job has no analysis yet. Analyze the job first."


@router.get("/jobs/{job_id}/match", response_model=MatchReport)
def job_match(job_id: str, profile_id: Annotated[RequiredId, Query()], db: Db) -> MatchReport:
    try:
        return service.match_for_job(db, job_id=job_id, profile_id=profile_id)
    except (ProfileNotFoundError, VersionNotFoundError) as exc:
        raise HTTPException(status_code=404, detail="Profile not found.") from exc
    except JobNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Job not found.") from exc
    except JobNotAnalyzedError as exc:
        raise HTTPException(status_code=409, detail=NOT_ANALYZED) from exc


@router.get("/tailored/{tailored_id}/match", response_model=MatchReport)
def tailored_match(tailored_id: str, db: Db) -> MatchReport:
    try:
        return service.match_for_tailored(db, tailored_id)
    except TailoredNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Tailored resume not found.") from exc
    except JobNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Job not found.") from exc
    except JobNotAnalyzedError as exc:
        raise HTTPException(status_code=409, detail=NOT_ANALYZED) from exc
