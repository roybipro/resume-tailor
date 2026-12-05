"""A master profile shown as an unchanged :class:`TailoredResume`.

Lets the evaluation score the original resume and the master profile with the same scorer
(:func:`app.match.coverage.score_tailored`) as a tailored resume.
"""

from app.schemas.profile import MasterProfile
from app.schemas.tailored import (
    TailoredBullet,
    TailoredEntry,
    TailoredResume,
    TailoredSection,
    TailoredSummary,
    entry_display,
    entry_skill_names,
)
from app.tailor.selection import SECTION_TITLES


def resume_from_profile(profile: MasterProfile) -> TailoredResume:
    """All entries and bullets, unchanged, in the profile's own section order."""
    sections: list[TailoredSection] = []
    for kind in ("experience", "projects", "skills", "education", "publications"):
        entries = []
        for entry in getattr(profile, kind):
            bullets = [
                TailoredBullet(source_bullet_id=b.id, text=b.text, original_text=b.text)
                for b in getattr(entry, "bullets", [])
            ]
            entries.append(
                TailoredEntry(
                    source_entry_id=entry.id,
                    **entry_display(entry),
                    skills=entry_skill_names(entry),
                    bullets=bullets,
                )
            )
        if entries:
            sections.append(TailoredSection(kind=kind, title=SECTION_TITLES[kind], entries=entries))
    summary = (
        TailoredSummary(text=profile.summary, source_ids=["summary"]) if profile.summary else None
    )
    return TailoredResume(basics=profile.basics, summary=summary, sections=sections)
