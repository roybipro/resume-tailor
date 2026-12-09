"""Tailor Review (FR-9): word-level diff per bullet, accept/reject decisions, and free-text
bullet edits (re-verified against the cited source; never silently reverted)."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import rate_limit_dep
from app.api.tailor import verifier_dep
from app.db.models import TailoredResume as TailoredResumeRow
from app.db.session import get_db
from app.schemas.common import StrictModel
from app.schemas.tailored import BulletStatus, SectionKind, TailoredResume
from app.services import decisions as service
from app.services import edits as edits_service
from app.services import tailoring
from app.tailor.decisions import SUMMARY_TARGET, Decision, apply_decisions
from app.tailor.diff import DiffOp, diff_words
from app.tailor.edits import BulletEdit, apply_edits
from app.verify.policy import export_view
from app.verify.verifier import Verifier

router = APIRouter(tags=["review"])
Db = Annotated[Session, Depends(get_db)]


class DiffItem(BaseModel):
    """One bullet (or the summary) with the original-vs-tailored diff and the user's decision.

    ``effective_text`` is what a downloaded PDF shows right now (decisions and edits applied,
    flagged text hidden unless accepted); ``None`` only for a summary that would be left out.

    ``tailored_text`` and ``status`` describe the GENERATED text. When the user edited the
    bullet, ``edited`` is true, ``edited_text`` is their text (always exported), ``ops`` diff the
    original against it, and ``edit_warnings`` lists numbers / skills / number relations in the
    edit that the cited source does not back (empty = grounded)."""

    bullet_id: str
    source_bullet_id: str
    original_text: str
    tailored_text: str
    ops: list[DiffOp]
    status: BulletStatus
    flags: list[str]
    decision: Decision | None
    effective_text: str | None
    edited: bool = False
    edited_text: str | None = None
    edit_warnings: list[str] = Field(default_factory=list)


class DiffEntry(BaseModel):
    source_entry_id: str
    title: str
    subtitle: str | None
    bullets: list[DiffItem]


class DiffSection(BaseModel):
    kind: SectionKind
    title: str
    entries: list[DiffEntry]


class DiffCounts(BaseModel):
    bullets: int
    unchanged: int
    rephrased: int
    flagged: int
    reverted: int
    accepted: int
    rejected: int
    undecided: int
    """Changed (rephrased or flagged), unedited items without a decision yet."""
    edited: int = 0
    """Bullets currently showing the user's own text."""
    edit_warnings: int = 0
    """Edited bullets whose text has grounding warnings."""


class DiffOut(BaseModel):
    tailored_id: str
    summary: DiffItem | None
    sections: list[DiffSection]
    counts: DiffCounts
    edit_count: int = 0
    """Edits the user has saved on this resume so far (reverts not counted; PRD metric)."""


class DecisionIn(StrictModel):
    target_id: Annotated[str, Field(min_length=1, max_length=100)]
    decision: Literal["accept", "reject"]


class DecisionsIn(StrictModel):
    decisions: Annotated[list[DecisionIn], Field(min_length=1, max_length=500)]


class BulletEditIn(StrictModel):
    text: Annotated[str, Field(min_length=1, max_length=1000)]
    """The user's text for the bullet; whitespace runs are collapsed to single spaces."""


def _item(
    bullet_id: str,
    original: str,
    tailored: str,
    status: BulletStatus,
    flags: list[str],
    decision: Decision | None,
    effective: str | None,
    edit: BulletEdit | None = None,
) -> DiffItem:
    return DiffItem(
        bullet_id=bullet_id,
        source_bullet_id=bullet_id,
        original_text=original,
        tailored_text=tailored,
        ops=diff_words(original, edit.text if edit is not None else tailored),
        status=status,
        flags=flags,
        decision=decision,
        effective_text=effective,
        edited=edit is not None,
        edited_text=edit.text if edit is not None else None,
        edit_warnings=list(edit.warnings) if edit is not None else [],
    )


def build_diff(
    tailored_id: str,
    stored: TailoredResume,
    decisions: dict[str, Decision],
    effective: TailoredResume,
    original_summary: str | None,
    edits: dict[str, BulletEdit] | None = None,
    edit_count: int = 0,
) -> DiffOut:
    edits = edits or {}
    counts = dict.fromkeys(DiffCounts.model_fields, 0)
    sections: list[DiffSection] = []
    for section, eff_section in zip(stored.sections, effective.sections, strict=True):
        entries: list[DiffEntry] = []
        for entry, eff_entry in zip(section.entries, eff_section.entries, strict=True):
            items: list[DiffItem] = []
            for b, eff in zip(entry.bullets, eff_entry.bullets, strict=True):
                decision = decisions.get(b.source_bullet_id)
                edit = edits.get(b.source_bullet_id)
                items.append(
                    _item(
                        b.source_bullet_id,
                        b.original_text,
                        b.text,
                        b.status,
                        b.flags,
                        decision,
                        eff.text,
                        edit,
                    )
                )
                counts["bullets"] += 1
                counts[b.status] += 1
                if edit is not None:
                    counts["edited"] += 1
                    counts["edit_warnings"] += bool(edit.warnings)
                    continue
                changed = b.status in ("rephrased", "flagged")
                counts["accepted"] += decision == "accept" and changed
                counts["rejected"] += decision == "reject" and changed
                counts["undecided"] += decision is None and changed
            entries.append(
                DiffEntry(
                    source_entry_id=entry.source_entry_id,
                    title=entry.title,
                    subtitle=entry.subtitle,
                    bullets=items,
                )
            )
        sections.append(DiffSection(kind=section.kind, title=section.title, entries=entries))
    summary: DiffItem | None = None
    if stored.summary is not None:
        s = stored.summary
        decision = decisions.get(SUMMARY_TARGET)
        eff_summary = effective.summary
        summary = _item(
            SUMMARY_TARGET,
            s.original_text or original_summary or "",
            s.text,
            s.status,
            s.flags,
            decision,
            eff_summary.text if eff_summary is not None else None,
        )
    return DiffOut(
        tailored_id=tailored_id,
        summary=summary,
        sections=sections,
        counts=DiffCounts(**counts),
        edit_count=edit_count,
    )


def _diff(db: Session, row: TailoredResumeRow) -> DiffOut:
    decisions = service.latest_decisions(db, row.id)
    stored = tailoring.stored_resume(row)
    original_summary = service.original_summary(db, row)
    edits = edits_service.latest_edits(db, row.id)
    decided = apply_edits(
        apply_decisions(stored, decisions, original_summary=original_summary), edits
    )
    return build_diff(
        row.id,
        stored,
        decisions,
        export_view(decided),
        original_summary,
        edits,
        edits_service.edit_count(db, row.id),
    )


def _get_row(db: Session, tailored_id: str) -> TailoredResumeRow:
    try:
        return tailoring.get_tailored(db, tailored_id)
    except tailoring.TailoredNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Tailored resume not found.") from exc


@router.get("/tailored/{tailored_id}/diff", response_model=DiffOut)
def get_diff(tailored_id: str, db: Db) -> DiffOut:
    return _diff(db, _get_row(db, tailored_id))


@router.post("/tailored/{tailored_id}/decisions", response_model=DiffOut)
def post_decisions(tailored_id: str, body: DecisionsIn, db: Db) -> DiffOut:
    """Append accept/reject decisions (latest per target wins) and return the updated diff."""
    row = _get_row(db, tailored_id)
    try:
        service.record_decisions(db, row, [(d.target_id, d.decision) for d in body.decisions])
    except service.UnknownTargetError as exc:
        db.rollback()
        raise HTTPException(
            status_code=422,
            detail=f"Unknown decision target(s): {', '.join(exc.unknown)}.",
        ) from exc
    db.commit()
    return _diff(db, row)


_BULLET_NOT_FOUND = "Bullet not found in this resume."


@router.put(
    "/tailored/{tailored_id}/bullets/{bullet_id}/edit",
    response_model=DiffOut,
    dependencies=[Depends(rate_limit_dep)],
)
def put_bullet_edit(
    tailored_id: str,
    bullet_id: str,
    body: BulletEditIn,
    verifier: Annotated[Verifier, Depends(verifier_dep)],
    db: Db,
) -> DiffOut:
    """Replace one bullet's text with the user's own text and return the updated diff.

    The text is re-verified against the bullet's cited profile bullet; numbers, skills or number
    relations it does not back become ``edit_warnings`` on the item. The edit is stored either
    way and is what exports show (the user's explicit override). Saving the generated text
    clears the edit; saving the current text again changes nothing (and is not counted)."""
    row = _get_row(db, tailored_id)
    try:
        edits_service.record_edit(db, row, bullet_id, body.text, verifier)
    except edits_service.UnknownBulletError as exc:
        db.rollback()
        raise HTTPException(status_code=404, detail=_BULLET_NOT_FOUND) from exc
    except edits_service.EmptyEditError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail="The bullet text cannot be empty.") from exc
    db.commit()
    return _diff(db, row)


@router.delete("/tailored/{tailored_id}/bullets/{bullet_id}/edit", response_model=DiffOut)
def delete_bullet_edit(tailored_id: str, bullet_id: str, db: Db) -> DiffOut:
    """Revert a bullet to its generated text (append-only: the edit history is kept)."""
    row = _get_row(db, tailored_id)
    try:
        edits_service.revert_edit(db, row, bullet_id)
    except edits_service.UnknownBulletError as exc:
        db.rollback()
        raise HTTPException(status_code=404, detail=_BULLET_NOT_FOUND) from exc
    db.commit()
    return _diff(db, row)
