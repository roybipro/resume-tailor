"""Application tracker API (FR-14): log and follow applications against tailored resumes."""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, field_validator
from sqlalchemy.orm import Session

from app.api.errors import ApiError
from app.api.pagination import PageParams, set_total_count
from app.db.session import get_db
from app.schemas.common import LongText, RequiredId, StrictModel
from app.schemas.tailored import TailoredResume
from app.services import applications as service
from app.services.tailoring import TailoredNotFoundError, stored_resume

router = APIRouter(prefix="/applications", tags=["applications"])
Db = Annotated[Session, Depends(get_db)]

ApplicationStatus = Literal["draft", "applied", "interviewing", "offer", "rejected", "withdrawn"]

MAX_FUTURE = timedelta(days=31)
"""``applied_at`` may be a little ahead (timezones, planned dates) but not far in the future."""


def _check_applied_at(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    if value > datetime.now(UTC) + MAX_FUTURE:
        raise ValueError("applied_at cannot be more than a month in the future")
    return value


class ApplicationCreate(StrictModel):
    tailored_resume_id: RequiredId
    status: ApplicationStatus = "applied"
    applied_at: datetime | None = None
    callback: bool | None = None
    """Got a screen or interview. Defaults to false; ``interviewing`` and ``offer`` imply it."""
    notes: LongText = ""

    _check = field_validator("applied_at")(_check_applied_at)


class ApplicationUpdate(StrictModel):
    """Only these fields can change; the linked resume (and job) never can."""

    status: ApplicationStatus | None = None
    applied_at: datetime | None = None
    callback: bool | None = None
    notes: LongText | None = None

    _check = field_validator("applied_at")(_check_applied_at)

    @field_validator("status", "callback", "notes", mode="before")
    @classmethod
    def _not_null(cls, value: object) -> object:
        if value is None:
            raise ValueError("must not be null")
        return value


class ApplicationOut(BaseModel):
    id: str
    job_id: str
    job_title: str
    job_company: str
    tailored_resume_id: str | None
    profile_version_number: int | None
    status: ApplicationStatus
    applied_at: datetime | None
    callback: bool
    notes: str
    created_at: datetime


class ApplicationDetail(ApplicationOut):
    resume: TailoredResume | None
    """The exact, immutable tailored resume that was sent."""


def _out(view: service.ApplicationView) -> ApplicationOut:
    row = view.application
    return ApplicationOut(
        id=row.id,
        job_id=row.job_id,
        job_title=view.job.title,
        job_company=view.job.company,
        tailored_resume_id=row.tailored_resume_id,
        profile_version_number=view.profile_version_number,
        status=row.status,
        applied_at=row.applied_at,
        callback=row.callback,
        notes=row.notes,
        created_at=row.created_at,
    )


def _detail(view: service.ApplicationView) -> ApplicationDetail:
    return ApplicationDetail(
        **_out(view).model_dump(),
        resume=stored_resume(view.resume) if view.resume else None,
    )


def _not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="Application not found.")


def _callback_conflict(exc: service.CallbackConflictError) -> ApiError:
    return ApiError(
        422,
        f"An application with status '{exc}' got a callback; callback cannot be false.",
        code="callback_conflict",
    )


@router.post("", response_model=ApplicationDetail, status_code=201)
def create_application(body: ApplicationCreate, db: Db) -> ApplicationDetail:
    try:
        view = service.create_application(
            db,
            tailored_resume_id=body.tailored_resume_id,
            status=body.status,
            applied_at=body.applied_at,
            notes=body.notes,
            callback=body.callback,
        )
    except TailoredNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Tailored resume not found.") from exc
    except service.CallbackConflictError as exc:
        raise _callback_conflict(exc) from exc
    db.commit()
    return _detail(view)


@router.get("", response_model=list[ApplicationOut])
def list_applications(
    db: Db,
    page: PageParams,
    response: Response,
    status: Annotated[ApplicationStatus | None, Query()] = None,
) -> list[ApplicationOut]:
    set_total_count(response, service.count_applications(db, status))
    return [
        _out(v) for v in service.list_applications(db, status, limit=page.limit, offset=page.offset)
    ]


@router.get("/{application_id}", response_model=ApplicationDetail)
def get_application(application_id: str, db: Db) -> ApplicationDetail:
    try:
        return _detail(service.get_application(db, application_id))
    except service.ApplicationNotFoundError as exc:
        raise _not_found() from exc


@router.patch("/{application_id}", response_model=ApplicationDetail)
def update_application(application_id: str, body: ApplicationUpdate, db: Db) -> ApplicationDetail:
    changes = {k: getattr(body, k) for k in body.model_fields_set}
    try:
        view = service.update_application(db, application_id, changes)
    except service.ApplicationNotFoundError as exc:
        raise _not_found() from exc
    except service.CallbackConflictError as exc:
        db.rollback()
        raise _callback_conflict(exc) from exc
    db.commit()
    return _detail(view)


@router.delete("/{application_id}", status_code=204)
def delete_application(application_id: str, db: Db) -> Response:
    try:
        service.delete_application(db, application_id)
    except service.ApplicationNotFoundError as exc:
        raise _not_found() from exc
    db.commit()
    return Response(status_code=204)
