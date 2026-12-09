"""Accept/reject decisions on stored tailored resumes (FR-9), and the exportable view that also
applies the user's bullet edits (:mod:`app.services.edits`).

Decisions are append-only rows; the latest per target wins. Functions flush but never commit.
"""

from collections.abc import Sequence
from typing import cast

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import LOCAL_USER_ID, ProfileVersion, TailoredDecision
from app.db.models import TailoredResume as TailoredResumeRow
from app.schemas.tailored import TailoredResume
from app.services.edits import latest_edits
from app.services.tailoring import stored_resume
from app.tailor.decisions import Decision, apply_decisions, target_ids
from app.tailor.edits import apply_edits
from app.verify.policy import export_view


class UnknownTargetError(Exception):
    """A decision names a bullet (or the summary) that is not in the tailored resume."""

    def __init__(self, unknown: list[str]) -> None:
        super().__init__(", ".join(unknown))
        self.unknown = unknown


def latest_decisions(db: Session, tailored_id: str) -> dict[str, Decision]:
    rows = db.execute(
        select(TailoredDecision.target_id, TailoredDecision.decision)
        .where(
            TailoredDecision.tailored_resume_id == tailored_id,
            TailoredDecision.user_id == LOCAL_USER_ID,
        )
        .order_by(TailoredDecision.id)
    ).all()
    return {target: cast(Decision, decision) for target, decision in rows}


def record_decisions(
    db: Session, row: TailoredResumeRow, items: Sequence[tuple[str, Decision]]
) -> None:
    """Append ``items`` after checking every target exists in the stored resume."""
    valid = target_ids(stored_resume(row))
    unknown = sorted({target for target, _ in items if target not in valid})
    if unknown:
        raise UnknownTargetError(unknown)
    for target, decision in items:
        db.add(
            TailoredDecision(
                user_id=LOCAL_USER_ID,
                tailored_resume_id=row.id,
                target_id=target,
                decision=decision,
            )
        )
    db.flush()


def original_summary(db: Session, row: TailoredResumeRow) -> str | None:
    version = db.get(ProfileVersion, row.profile_version_id)
    summary = version.data.get("summary") if version is not None else None
    return summary if isinstance(summary, str) and summary.strip() else None


def decided_resume(db: Session, row: TailoredResumeRow) -> TailoredResume:
    """The stored resume with the user's latest decisions, then their bullet edits, applied
    (may still hold unaccepted flagged text; user edits are always accepted)."""
    decided = apply_decisions(
        stored_resume(row),
        latest_decisions(db, row.id),
        original_summary=original_summary(db, row),
    )
    return apply_edits(decided, latest_edits(db, row.id))


def exportable_resume(db: Session, row: TailoredResumeRow) -> TailoredResume:
    """What a download may show: decisions applied, then :func:`export_view`."""
    return export_view(decided_resume(db, row))
