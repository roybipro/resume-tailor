"""The PRD success metrics the app itself can measure (PRD "Success metrics"):

- user edits per tailored resume (target: fewer than 3 on average), from ``tailored_edits``;
- interview callback rate (self-reported), from ``applications.callback``.

Read-only; never commits.
"""

from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import LOCAL_USER_ID, Application, TailoredEdit, TailoredResume

EDITS_TARGET = 3.0
"""PRD: fewer than 3 user edits per tailored resume on average."""


@dataclass(frozen=True)
class EditMetrics:
    tailored_resumes: int
    edited_resumes: int
    total_edits: int
    avg_edits_per_resume: float | None
    target_avg_below: float = EDITS_TARGET


@dataclass(frozen=True)
class CallbackMetrics:
    applications_sent: int
    callbacks: int
    callback_rate: float | None


@dataclass(frozen=True)
class SuccessMetrics:
    edits: EditMetrics
    callbacks: CallbackMetrics


def edit_metrics(db: Session) -> EditMetrics:
    """Edits count as in :func:`app.services.edits.edit_count`: each saved edit, not reverts."""
    resumes = db.scalar(
        select(func.count())
        .select_from(TailoredResume)
        .where(TailoredResume.user_id == LOCAL_USER_ID)
    )
    total, edited = db.execute(
        select(func.count(), func.count(func.distinct(TailoredEdit.tailored_resume_id))).where(
            TailoredEdit.user_id == LOCAL_USER_ID, TailoredEdit.text.is_not(None)
        )
    ).one()
    resumes, total, edited = int(resumes or 0), int(total or 0), int(edited or 0)
    return EditMetrics(
        tailored_resumes=resumes,
        edited_resumes=edited,
        total_edits=total,
        avg_edits_per_resume=round(total / resumes, 3) if resumes else None,
    )


def callback_metrics(db: Session) -> CallbackMetrics:
    """Sent applications are those past ``draft``; the rate is callbacks over sent."""
    sent, callbacks = db.execute(
        select(func.count(), func.count().filter(Application.callback.is_(True))).where(
            Application.user_id == LOCAL_USER_ID, Application.status != "draft"
        )
    ).one()
    sent, callbacks = int(sent or 0), int(callbacks or 0)
    return CallbackMetrics(
        applications_sent=sent,
        callbacks=callbacks,
        callback_rate=round(callbacks / sent, 3) if sent else None,
    )


def success_metrics(db: Session) -> SuccessMetrics:
    return SuccessMetrics(edits=edit_metrics(db), callbacks=callback_metrics(db))
