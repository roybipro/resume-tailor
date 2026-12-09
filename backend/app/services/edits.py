"""Free-text edits of tailored bullets by the user (append-only; the latest per bullet wins).

Saving an edit re-runs the grounding verifier on the new text against the bullet's cited
profile bullet and stores the warnings with the edit (see :mod:`app.tailor.edits`). Functions
flush but never commit: the caller (API layer) owns the transaction.
"""

from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import LOCAL_USER_ID, ProfileVersion, TailoredEdit
from app.db.models import TailoredResume as TailoredResumeRow
from app.grounding.skills_vocab import SkillVocab
from app.schemas.profile import MasterProfile
from app.schemas.tailored import TailoredBullet
from app.services.tailoring import stored_resume
from app.tailor.edits import BulletEdit, edit_warnings, normalize_edit_text
from app.verify.verifier import Verifier

EditOutcome = Literal["saved", "reverted", "unchanged"]


class UnknownBulletError(Exception):
    """The bullet is not in the tailored resume."""


class EmptyEditError(Exception):
    """The edit has no text after normalization."""


def _rows(db: Session, tailored_id: str) -> list[TailoredEdit]:
    return list(
        db.scalars(
            select(TailoredEdit)
            .where(
                TailoredEdit.tailored_resume_id == tailored_id,
                TailoredEdit.user_id == LOCAL_USER_ID,
            )
            .order_by(TailoredEdit.id)
        ).all()
    )


def latest_edits(db: Session, tailored_id: str) -> dict[str, BulletEdit]:
    """Active edits per bullet ID (a later revert removes an earlier edit)."""
    active: dict[str, BulletEdit] = {}
    for row in _rows(db, tailored_id):
        if row.text is None:
            active.pop(row.target_id, None)
        else:
            active[row.target_id] = BulletEdit(row.text, list(row.warnings or []))
    return active


def edit_count(db: Session, tailored_id: str) -> int:
    """How many edits the user saved on this tailored resume (reverts are not counted)."""
    count = db.scalar(
        select(func.count())
        .select_from(TailoredEdit)
        .where(
            TailoredEdit.tailored_resume_id == tailored_id,
            TailoredEdit.user_id == LOCAL_USER_ID,
            TailoredEdit.text.is_not(None),
        )
    )
    return int(count or 0)


def _bullet(row: TailoredResumeRow, bullet_id: str) -> TailoredBullet:
    for _, _, bullet in stored_resume(row).iter_bullets():
        if bullet.source_bullet_id == bullet_id:
            return bullet
    raise UnknownBulletError(bullet_id)


def _profile(db: Session, row: TailoredResumeRow) -> MasterProfile | None:
    version = db.get(ProfileVersion, row.profile_version_id)
    return MasterProfile.model_validate(version.data) if version is not None else None


def record_edit(
    db: Session, row: TailoredResumeRow, bullet_id: str, text: str, verifier: Verifier
) -> EditOutcome:
    """Store the user's ``text`` for ``bullet_id`` after verifying it against the cited source.

    The text is never reverted: grounding problems are stored as warnings. Saving the current
    text again is a no-op (``"unchanged"``, not counted); saving the generated text clears an
    active edit (``"reverted"``). Raises :class:`UnknownBulletError` or :class:`EmptyEditError`.
    """
    bullet = _bullet(row, bullet_id)
    text = normalize_edit_text(text)
    if not text:
        raise EmptyEditError(bullet_id)
    active = latest_edits(db, row.id).get(bullet_id)
    if active is not None and active.text == text:
        return "unchanged"
    if text == bullet.text:
        return revert_edit(db, row, bullet_id)

    profile = _profile(db, row)
    source = profile.bullet_index().get(bullet_id) if profile is not None else None
    source_text = source.text if source is not None else bullet.original_text
    vocab = SkillVocab.from_profile(profile) if profile is not None else SkillVocab.default()
    verdict = verifier.verify(text, [source_text], vocab=vocab, mode="rephrase")
    db.add(
        TailoredEdit(
            user_id=LOCAL_USER_ID,
            tailored_resume_id=row.id,
            target_id=bullet_id,
            text=text,
            warnings=edit_warnings(verdict),
            verdict=verdict.model_dump(mode="json"),
        )
    )
    db.flush()
    return "saved"


def revert_edit(db: Session, row: TailoredResumeRow, bullet_id: str) -> EditOutcome:
    """Go back to the generated text of ``bullet_id`` (no-op without an active edit)."""
    _bullet(row, bullet_id)
    if bullet_id not in latest_edits(db, row.id):
        return "unchanged"
    db.add(
        TailoredEdit(
            user_id=LOCAL_USER_ID,
            tailored_resume_id=row.id,
            target_id=bullet_id,
            text=None,
            warnings=[],
        )
    )
    db.flush()
    return "reverted"
