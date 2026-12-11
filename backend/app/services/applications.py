"""Application tracker (FR-14): log which tailored resume version was sent for which job.

The linked tailored resume is immutable, so an application always resolves to the exact resume
that was sent, however the profile is edited afterwards. Functions flush but never commit.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import LOCAL_USER_ID, Application, Job, ProfileVersion, TailoredResume
from app.services.tailoring import get_tailored


class ApplicationNotFoundError(Exception):
    """No application with that ID."""


class CallbackConflictError(ValueError):
    """``callback: false`` was asked for an application whose status implies a callback."""


CALLBACK_STATUSES = frozenset({"interviewing", "offer"})
"""Statuses that can only follow a callback (screen or interview), so they set ``callback``."""


def _settle_callback(row: Application, explicit: bool | None) -> None:
    if row.status in CALLBACK_STATUSES:
        if explicit is False:
            raise CallbackConflictError(row.status)
        row.callback = True


@dataclass
class ApplicationView:
    application: Application
    job: Job
    resume: TailoredResume | None
    profile_version_number: int | None


def create_application(
    db: Session,
    *,
    tailored_resume_id: str,
    status: str,
    applied_at: datetime | None,
    notes: str,
    callback: bool | None = None,
) -> ApplicationView:
    """Raises :class:`TailoredNotFoundError`; ``job_id`` comes from the tailored resume.

    ``applied_at`` semantics: with status ``applied``, omitting ``applied_at`` backfills the
    current time, while an explicit ``applied_at: null`` leaves the date empty (on update too).
    ``callback`` defaults to false, and to true for :data:`CALLBACK_STATUSES` (an explicit
    ``false`` with those raises :class:`CallbackConflictError`).
    """
    resume = get_tailored(db, tailored_resume_id)
    if applied_at is None and status == "applied":
        applied_at = datetime.now(UTC)
    row = Application(
        user_id=LOCAL_USER_ID,
        job_id=resume.job_id,
        tailored_resume_id=resume.id,
        status=status,
        applied_at=applied_at,
        callback=bool(callback),
        notes=notes,
        created_at=datetime.now(UTC),
    )
    _settle_callback(row, callback)
    db.add(row)
    db.flush()
    return get_application(db, row.id)


def _views(db: Session, stmt: Any) -> list[ApplicationView]:
    rows = db.execute(stmt).all()
    return [ApplicationView(app, job, resume, number) for app, job, resume, number in rows]


def _base_select() -> Any:
    return (
        select(Application, Job, TailoredResume, ProfileVersion.version_number)
        .join(Job, Job.id == Application.job_id)
        .outerjoin(TailoredResume, TailoredResume.id == Application.tailored_resume_id)
        .outerjoin(ProfileVersion, ProfileVersion.id == TailoredResume.profile_version_id)
        .where(Application.user_id == LOCAL_USER_ID)
    )


def count_applications(db: Session, status: str | None = None) -> int:
    stmt = select(func.count()).select_from(Application).where(Application.user_id == LOCAL_USER_ID)
    if status is not None:
        stmt = stmt.where(Application.status == status)
    return db.scalar(stmt) or 0


def list_applications(
    db: Session, status: str | None = None, *, limit: int | None = None, offset: int = 0
) -> list[ApplicationView]:
    stmt = _base_select()
    if status is not None:
        stmt = stmt.where(Application.status == status)
    stmt = stmt.order_by(Application.created_at.desc(), Application.id.desc())
    return _views(db, stmt.offset(offset).limit(limit))


def get_application(db: Session, application_id: str) -> ApplicationView:
    views = _views(db, _base_select().where(Application.id == application_id))
    if not views:
        raise ApplicationNotFoundError(application_id)
    return views[0]


def update_application(
    db: Session, application_id: str, changes: dict[str, Any]
) -> ApplicationView:
    """Apply ``changes`` (any of ``status``, ``applied_at``, ``callback``, ``notes``).

    Moving to a status in :data:`CALLBACK_STATUSES` sets ``callback``; a later status (say
    ``rejected``) keeps it, so the callback rate survives the outcome.

    If status is ``applied`` and ``applied_at`` is omitted from ``changes``, an empty date is
    backfilled with now; an explicit ``applied_at: null`` leaves the date empty.
    """
    view = get_application(db, application_id)
    row = view.application
    for key, value in changes.items():
        setattr(row, key, value)
    if "applied_at" not in changes and row.status == "applied" and row.applied_at is None:
        row.applied_at = datetime.now(UTC)
    _settle_callback(row, changes.get("callback"))
    db.flush()
    return view


def delete_application(db: Session, application_id: str) -> None:
    row = get_application(db, application_id).application
    db.delete(row)
    db.flush()
