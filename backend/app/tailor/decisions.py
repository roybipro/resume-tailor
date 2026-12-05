"""User accept/reject decisions on a stored tailored resume (FR-9), as a pure function.

The stored resume is immutable and holds only candidate text. :func:`apply_decisions` never
introduces other text: a ``reject`` goes back to the stored original, an ``accept`` keeps the
stored candidate. Accepting a ``flagged`` bullet or summary sets ``accepted=True`` - the one
explicit user override that lets flagged text through :func:`app.verify.policy.export_view`.
"""

from collections.abc import Iterable, Mapping
from typing import Literal

from app.schemas.common import PROFILE_SUMMARY_ID
from app.schemas.tailored import TailoredBullet, TailoredResume, TailoredSummary

Decision = Literal["accept", "reject"]
SUMMARY_TARGET = PROFILE_SUMMARY_ID
REJECTED_FLAG = "rejected by user"


def latest_decisions(decisions: Iterable[tuple[str, Decision]]) -> dict[str, Decision]:
    """The last decision per target from ``(target_id, decision)`` pairs in time order."""
    return dict(decisions)


def target_ids(resume: TailoredResume) -> set[str]:
    ids = {bullet.source_bullet_id for _, _, bullet in resume.iter_bullets()}
    if resume.summary is not None:
        ids.add(SUMMARY_TARGET)
    return ids


def _bullet(bullet: TailoredBullet, decision: Decision | None) -> TailoredBullet:
    if decision is None or bullet.status in ("unchanged", "reverted"):
        return bullet
    if decision == "accept":
        return (
            bullet.model_copy(update={"accepted": True}) if bullet.status == "flagged" else bullet
        )
    return bullet.model_copy(
        update={
            "text": bullet.original_text,
            "status": "reverted",
            "flags": [*bullet.flags, REJECTED_FLAG][-20:],
            "accepted": False,
        }
    )


def _summary(
    summary: TailoredSummary, decision: Decision | None, original_summary: str | None
) -> TailoredSummary | None:
    if decision is None or summary.status in ("unchanged", "reverted"):
        return summary
    if decision == "accept":
        return (
            summary.model_copy(update={"accepted": True})
            if summary.status == "flagged"
            else summary
        )
    original = summary.original_text or original_summary
    if not original:
        return None
    return TailoredSummary(
        text=original,
        source_ids=[PROFILE_SUMMARY_ID],
        status="reverted",
        original_text=original,
        flags=[*summary.flags, REJECTED_FLAG][-20:],
        accepted=False,
    )


def apply_decisions(
    resume: TailoredResume,
    decisions: Mapping[str, Decision],
    *,
    original_summary: str | None = None,
) -> TailoredResume:
    """``resume`` with the latest ``decisions`` (target ID -> decision) applied. Pure.

    ``original_summary`` is the profile summary, used when a rephrased summary is rejected
    (the stored summary only remembers its original if it was flagged). Targets that do not
    exist in ``resume`` are ignored."""
    sections = []
    for section in resume.sections:
        entries = []
        for entry in section.entries:
            bullets = [_bullet(b, decisions.get(b.source_bullet_id)) for b in entry.bullets]
            entries.append(entry.model_copy(update={"bullets": bullets}))
        sections.append(section.model_copy(update={"entries": entries}))
    summary = resume.summary
    if summary is not None:
        summary = _summary(summary, decisions.get(SUMMARY_TARGET), original_summary)
    return resume.model_copy(update={"sections": sections, "summary": summary})
