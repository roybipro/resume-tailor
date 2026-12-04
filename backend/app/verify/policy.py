"""What happens to text that fails verification (FR-11), and what may be exported (NFR Accuracy).

:func:`apply_verification` verifies every ``rephrased`` bullet and the summary of a tailored
resume. Under the ``revert`` policy (default) a failing bullet goes back to its original text
(status ``reverted``) and a failing summary is replaced by the profile summary (or removed);
under ``flag`` the text is kept with status ``flagged`` and the failed checks as flags, for
the user to review. ``unchanged`` bullets are checked against the profile text (a cheap
invariant); a mismatch is always reverted.

:func:`export_view` is the only view a downloadable file (PDF, later DOCX) may be rendered
from: a ``flagged`` bullet or summary shows its original text unless the user accepted it, so
no unverified claim reaches a download without an explicit override.
"""

from typing import Literal

from pydantic import BaseModel, Field

from app.grounding.skills_vocab import SkillVocab
from app.schemas.common import PROFILE_SUMMARY_ID
from app.schemas.profile import MasterProfile
from app.schemas.tailored import (
    TailoredBullet,
    TailoredResume,
    TailoredSummary,
    summary_source_texts,
)
from app.tailor.selection import profile_summary
from app.verify.nli import EntailmentMethod
from app.verify.verifier import Verdict, Verifier

VerificationPolicy = Literal["revert", "flag"]
ItemOutcome = Literal["passed", "reverted", "flagged"]

_MAX_FLAGS = 20
_MAX_FLAG_LEN = 300
_INVARIANT = "invariant: unchanged text does not match the profile bullet"


class VerifiedItem(BaseModel):
    id: str
    """Bullet ID, or ``"summary"``."""
    kind: Literal["bullet", "summary"]
    outcome: ItemOutcome
    problems: list[str] = Field(default_factory=list)


class VerificationReport(BaseModel):
    method: EntailmentMethod
    policy: VerificationPolicy
    checked: int = 0
    passed: int = 0
    reverted: int = 0
    flagged: int = 0
    invariant_violations: int = 0
    items: list[VerifiedItem] = Field(default_factory=list)
    """Every verified item that did not pass, with its problems."""

    def counts(self) -> dict[str, int | str]:
        return {
            "verified": self.checked,
            "verified_passed": self.passed,
            "verified_reverted": self.reverted,
            "verified_flagged": self.flagged,
            "invariant_violations": self.invariant_violations,
            "method": self.method,
            "policy": self.policy,
        }


def _flags(problems: list[str]) -> list[str]:
    clipped = [p if len(p) <= _MAX_FLAG_LEN else p[: _MAX_FLAG_LEN - 1] + "…" for p in problems]
    return clipped[:_MAX_FLAGS]


def _same_text(a: str, b: str) -> bool:
    return " ".join(a.split()) == " ".join(b.split())


def verify_bullet(
    bullet: TailoredBullet,
    source_text: str,
    verifier: Verifier,
    vocab: SkillVocab,
    policy: VerificationPolicy = "revert",
) -> tuple[TailoredBullet, VerifiedItem | None]:
    """Verify one bullet against its profile text. Returns the bullet to show and, if the
    bullet was checked, its outcome (``None`` for bullets that need no check)."""
    bid = bullet.source_bullet_id
    if bullet.status == "unchanged":
        if bullet.text == source_text:
            return bullet, None
        reverted = TailoredBullet(
            source_bullet_id=bid,
            text=source_text,
            original_text=source_text,
            status="reverted",
            flags=[_INVARIANT],
        )
        return reverted, VerifiedItem(
            id=bid, kind="bullet", outcome="reverted", problems=[_INVARIANT]
        )
    if bullet.status != "rephrased":
        return bullet, None
    verdict = verifier.verify(bullet.text, [source_text], vocab=vocab, keep_numbers=True)
    if verdict.ok:
        return bullet, VerifiedItem(id=bid, kind="bullet", outcome="passed")
    problems = verdict.problems
    if policy == "flag":
        flagged = bullet.model_copy(update={"status": "flagged", "flags": _flags(problems)})
        return flagged, VerifiedItem(id=bid, kind="bullet", outcome="flagged", problems=problems)
    reverted = TailoredBullet(
        source_bullet_id=bid,
        text=source_text,
        original_text=source_text,
        status="reverted",
        flags=_flags(problems),
    )
    return reverted, VerifiedItem(id=bid, kind="bullet", outcome="reverted", problems=problems)


def verify_summary_text(
    summary: TailoredSummary, profile: MasterProfile, verifier: Verifier, vocab: SkillVocab
) -> Verdict | None:
    """``None`` if ``summary`` is the profile summary verbatim (nothing to verify)."""
    if profile.summary and _same_text(summary.text, profile.summary):
        return None
    sources = summary_source_texts(summary.source_ids, profile)
    if profile.summary and profile.summary not in sources:
        sources.append(profile.summary)
    return verifier.verify(summary.text, sources, vocab=vocab, mode="extractive")


def verify_summary(
    summary: TailoredSummary,
    profile: MasterProfile,
    verifier: Verifier,
    vocab: SkillVocab,
    policy: VerificationPolicy,
    fallback: TailoredSummary | None,
) -> tuple[TailoredSummary | None, VerifiedItem | None]:
    """Verify a summary; on failure use ``fallback`` (revert) or flag it."""
    if summary.status == "flagged":
        return summary, None
    verdict = verify_summary_text(summary, profile, verifier, vocab)
    if verdict is None:
        return summary.model_copy(update={"status": "unchanged"}), None
    if verdict.ok:
        passed = summary.model_copy(update={"status": "rephrased"})
        return passed, VerifiedItem(id=PROFILE_SUMMARY_ID, kind="summary", outcome="passed")
    problems = verdict.problems
    if policy == "flag":
        flagged = summary.model_copy(
            update={
                "status": "flagged",
                "flags": _flags(problems),
                "original_text": fallback.text if fallback is not None else None,
            }
        )
        item = VerifiedItem(
            id=PROFILE_SUMMARY_ID, kind="summary", outcome="flagged", problems=problems
        )
        return flagged, item
    item = VerifiedItem(
        id=PROFILE_SUMMARY_ID, kind="summary", outcome="reverted", problems=problems
    )
    return fallback, item


def apply_verification(
    resume: TailoredResume,
    profile: MasterProfile,
    verifier: Verifier,
    policy: VerificationPolicy = "revert",
    *,
    vocab: SkillVocab | None = None,
) -> tuple[TailoredResume, VerificationReport]:
    """Verify every ``rephrased`` bullet and the summary of ``resume`` (see module docstring).

    Bullets citing an unknown profile bullet are left alone (the citation check reports them).
    A reverted summary becomes the profile summary if it has one that fits the summary contract
    (:func:`app.tailor.selection.profile_summary`), otherwise the summary is removed.
    """
    vocab = vocab or SkillVocab.from_profile(profile)
    sources = profile.bullet_index()
    report = VerificationReport(method=verifier.method, policy=policy)
    items: list[VerifiedItem] = []  # verified items (the invariant pass is counted apart)

    sections = []
    for section in resume.sections:
        entries = []
        for entry in section.entries:
            bullets: list[TailoredBullet] = []
            for bullet in entry.bullets:
                source = sources.get(bullet.source_bullet_id)
                if source is None:
                    bullets.append(bullet)
                    continue
                shown, item = verify_bullet(bullet, source.text, verifier, vocab, policy)
                bullets.append(shown)
                if item is None:
                    continue
                if bullet.status == "unchanged":
                    report.invariant_violations += 1
                    report.items.append(item)
                else:
                    items.append(item)
            entries.append(entry.model_copy(update={"bullets": bullets}))
        sections.append(section.model_copy(update={"entries": entries}))

    summary = resume.summary
    if summary is not None:
        fallback = profile_summary(profile)
        summary, item = verify_summary(summary, profile, verifier, vocab, policy, fallback)
        if item is not None:
            items.append(item)

    report.checked = len(items)
    report.passed = sum(i.outcome == "passed" for i in items)
    report.reverted = sum(i.outcome == "reverted" for i in items)
    report.flagged = sum(i.outcome == "flagged" for i in items)
    report.items += [i for i in items if i.outcome != "passed"]
    verified = resume.model_copy(update={"sections": sections, "summary": summary})
    return verified, report


def export_view(resume: TailoredResume) -> TailoredResume:
    """What a downloaded file may show: flagged text only if the user accepted it.

    A ``flagged`` bullet that is not ``accepted`` shows its ``original_text`` (status
    ``reverted``, flags kept); a flagged, unaccepted summary shows the profile summary it
    replaced, or is left out. Everything else is unchanged. Pure: ``resume`` is not modified.
    """
    sections = []
    for section in resume.sections:
        entries = []
        for entry in section.entries:
            bullets = [
                b.model_copy(update={"text": b.original_text, "status": "reverted"})
                if b.status == "flagged" and b.accepted is not True
                else b
                for b in entry.bullets
            ]
            entries.append(entry.model_copy(update={"bullets": bullets}))
        sections.append(section.model_copy(update={"entries": entries}))
    summary = resume.summary
    if summary is not None and summary.status == "flagged" and summary.accepted is not True:
        if summary.original_text:
            summary = TailoredSummary(
                text=summary.original_text,
                source_ids=[PROFILE_SUMMARY_ID],
                status="reverted",
                flags=summary.flags,
            )
        else:
            summary = None
    return resume.model_copy(update={"sections": sections, "summary": summary})
