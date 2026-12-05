"""Tailor Review (FR-9): word-level diff per bullet and accept/reject decisions."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.db.models import TailoredResume as TailoredResumeRow
from app.db.session import get_db
from app.schemas.common import StrictModel
from app.schemas.tailored import BulletStatus, SectionKind, TailoredResume
from app.services import decisions as service
from app.services import tailoring
from app.tailor.decisions import SUMMARY_TARGET, Decision, apply_decisions
from app.tailor.diff import DiffOp, diff_words
from app.verify.policy import export_view

router = APIRouter(tags=["review"])
Db = Annotated[Session, Depends(get_db)]


class DiffItem(BaseModel):
    """One bullet (or the summary) with the original-vs-tailored diff and the user's decision.

    ``effective_text`` is what a downloaded PDF shows right now (decisions applied, flagged
    text hidden unless accepted); ``None`` only for a summary that would be left out."""

    bullet_id: str
    source_bullet_id: str
    original_text: str
    tailored_text: str
    ops: list[DiffOp]
    status: BulletStatus
    flags: list[str]
    decision: Decision | None
    effective_text: str | None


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
    """Changed (rephrased or flagged) items without a decision yet."""


class DiffOut(BaseModel):
    tailored_id: str
    summary: DiffItem | None
    sections: list[DiffSection]
    counts: DiffCounts


class DecisionIn(StrictModel):
    target_id: Annotated[str, Field(min_length=1, max_length=100)]
    decision: Literal["accept", "reject"]


class DecisionsIn(StrictModel):
    decisions: Annotated[list[DecisionIn], Field(min_length=1, max_length=500)]


def _item(
    bullet_id: str,
    original: str,
    tailored: str,
    status: BulletStatus,
    flags: list[str],
    decision: Decision | None,
    effective: str | None,
) -> DiffItem:
    return DiffItem(
        bullet_id=bullet_id,
        source_bullet_id=bullet_id,
        original_text=original,
        tailored_text=tailored,
        ops=diff_words(original, tailored),
        status=status,
        flags=flags,
        decision=decision,
        effective_text=effective,
    )


def build_diff(
    tailored_id: str,
    stored: TailoredResume,
    decisions: dict[str, Decision],
    effective: TailoredResume,
    original_summary: str | None,
) -> DiffOut:
    counts = dict.fromkeys(DiffCounts.model_fields, 0)
    sections: list[DiffSection] = []
    for section, eff_section in zip(stored.sections, effective.sections, strict=True):
        entries: list[DiffEntry] = []
        for entry, eff_entry in zip(section.entries, eff_section.entries, strict=True):
            items: list[DiffItem] = []
            for b, eff in zip(entry.bullets, eff_entry.bullets, strict=True):
                decision = decisions.get(b.source_bullet_id)
                items.append(
                    _item(
                        b.source_bullet_id,
                        b.original_text,
                        b.text,
                        b.status,
                        b.flags,
                        decision,
                        eff.text,
                    )
                )
                counts["bullets"] += 1
                counts[b.status] += 1
                counts["accepted"] += decision == "accept" and b.status in ("rephrased", "flagged")
                counts["rejected"] += decision == "reject" and b.status in ("rephrased", "flagged")
                counts["undecided"] += decision is None and b.status in ("rephrased", "flagged")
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
    )


def _diff(db: Session, row: TailoredResumeRow) -> DiffOut:
    decisions = service.latest_decisions(db, row.id)
    stored = tailoring.stored_resume(row)
    original_summary = service.original_summary(db, row)
    decided = apply_decisions(stored, decisions, original_summary=original_summary)
    return build_diff(row.id, stored, decisions, export_view(decided), original_summary)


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
