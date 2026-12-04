"""Shared helpers for the render tests."""

import json
from pathlib import Path
from typing import Any

from app.grounding.ids import assign_missing_ids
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

FIXTURES = Path(__file__).parent / "fixtures"
SECTION_TITLES = {
    "experience": "Experience",
    "projects": "Projects",
    "skills": "Skills",
    "education": "Education",
    "publications": "Publications",
}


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


def sample_resume() -> TailoredResume:
    data: dict[str, Any] = json.loads((FIXTURES / "profile_sample.json").read_text("utf-8"))
    return resume_from_profile(assign_missing_ids(MasterProfile.model_validate(data)))
