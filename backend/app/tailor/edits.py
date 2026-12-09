"""User free-text edits of tailored bullets, as pure functions.

The stored tailored resume is immutable. An edit replaces one bullet's text with what the user
typed; it is applied AFTER accept/reject decisions (:func:`app.tailor.decisions.apply_decisions`)
so the latest explicit user text always wins, and before :func:`app.verify.policy.export_view`.

Edits are never silently reverted. An edit whose numbers, skills or number relations are not
backed by the cited source bullet is kept, marked ``flagged`` with the warnings as flags, and
``accepted=True``: the user typed it, which is the explicit override that lets it through
:func:`export_view` (NFR Accuracy: "without an explicit user override"). The UI shows the
warnings next to the bullet.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from app.schemas.tailored import TailoredBullet, TailoredResume
from app.verify.verifier import CheckName, Verdict

WARNING_CHECKS: tuple[CheckName, ...] = ("numbers", "skills", "relations")
"""Verifier checks whose failure on a user edit is a grounding warning: a number or skill that
the source does not back, or a changed number direction / negation. The ``rephrase`` and lexical
``entailment`` checks are not warnings here: a user's own wording is expected to differ."""

_MAX_FLAGS = 20
_MAX_FLAG_LEN = 300
_SPACE_RE = re.compile(r"\s+")


@dataclass(frozen=True)
class BulletEdit:
    text: str
    warnings: list[str] = field(default_factory=list)


def normalize_edit_text(text: str) -> str:
    """One line, single spaces, trimmed (bullets are rendered as one paragraph)."""
    return _SPACE_RE.sub(" ", text).strip()


def edit_warnings(verdict: Verdict) -> list[str]:
    """Grounding warnings for a user edit (see :data:`WARNING_CHECKS`), prefixed with the check."""
    return [
        f"{c.name}: {p}"
        for c in verdict.checks
        if c.name in WARNING_CHECKS and not c.passed
        for p in c.problems
    ]


def _flags(problems: list[str]) -> list[str]:
    clipped = [p if len(p) <= _MAX_FLAG_LEN else p[: _MAX_FLAG_LEN - 1] + "…" for p in problems]
    return clipped[:_MAX_FLAGS]


def edited_bullet(bullet: TailoredBullet, edit: BulletEdit) -> TailoredBullet:
    """``bullet`` showing the user's text (see module docstring)."""
    if edit.text == bullet.original_text:
        return bullet.model_copy(
            update={"text": edit.text, "status": "unchanged", "flags": [], "accepted": True}
        )
    if edit.warnings:
        return bullet.model_copy(
            update={
                "text": edit.text,
                "status": "flagged",
                "flags": _flags(edit.warnings),
                "accepted": True,
            }
        )
    return bullet.model_copy(
        update={"text": edit.text, "status": "rephrased", "flags": [], "accepted": True}
    )


def apply_edits(resume: TailoredResume, edits: Mapping[str, BulletEdit]) -> TailoredResume:
    """``resume`` with the active ``edits`` (bullet ID -> edit) applied. Pure; unknown IDs are
    ignored."""
    if not edits:
        return resume
    sections = []
    for section in resume.sections:
        entries = []
        for entry in section.entries:
            bullets = [
                edited_bullet(b, edits[b.source_bullet_id]) if b.source_bullet_id in edits else b
                for b in entry.bullets
            ]
            entries.append(entry.model_copy(update={"bullets": bullets}))
        sections.append(section.model_copy(update={"entries": entries}))
    return resume.model_copy(update={"sections": sections})
