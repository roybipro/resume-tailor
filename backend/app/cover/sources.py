"""What a cover letter may cite: only content present in the tailored resume's exportable view.

* each bullet of the exportable view (non-skill sections) -> its PROFILE text (the ground
  truth; a user-accepted rephrase never widens what may be claimed);
* each such entry -> its display fields (title, organisation, location, ...) plus the profile
  texts of its exportable bullets;
* ``"summary"`` -> the profile summary, if the exportable view shows a summary.

Order follows the tailored resume (relevance order), bullets before entries.
"""

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel

from app.schemas.common import PROFILE_SUMMARY_ID
from app.schemas.profile import MasterProfile
from app.schemas.tailored import TailoredResume

SourceKind = Literal["bullet", "entry", "summary"]


@dataclass(frozen=True)
class CoverSource:
    id: str
    kind: SourceKind
    texts: tuple[str, ...]


def _entry_fields(entry: BaseModel) -> list[str]:
    dump = entry.model_dump(exclude={"id", "needs_review", "bullets"})
    texts: list[str] = []
    for value in dump.values():
        if isinstance(value, str) and value.strip():
            texts.append(value)
        elif isinstance(value, list):
            texts.extend(v for v in value if isinstance(v, str) and v.strip())
    return texts


def cover_sources(profile: MasterProfile, resume: TailoredResume) -> list[CoverSource]:
    """Every source the letter may cite, keyed by its ID (see module docstring)."""
    bullets = profile.bullet_index()
    entries = profile.entry_index()
    bullet_sources: list[CoverSource] = []
    entry_sources: list[CoverSource] = []
    seen: set[str] = set()
    for section in resume.sections:
        if section.kind == "skills":
            continue
        for entry in section.entries:
            texts: list[str] = []
            for bullet in entry.bullets:
                source = bullets.get(bullet.source_bullet_id)
                if source is None or source.id in seen:
                    continue
                seen.add(source.id)
                texts.append(source.text)
                bullet_sources.append(CoverSource(source.id, "bullet", (source.text,)))
            found = entries.get(entry.source_entry_id)
            if found is None or entry.source_entry_id in seen:
                continue
            seen.add(entry.source_entry_id)
            entry_texts = _entry_fields(found[1]) + texts
            if entry_texts:
                entry_sources.append(
                    CoverSource(entry.source_entry_id, "entry", tuple(entry_texts))
                )
    out = bullet_sources + entry_sources
    if resume.summary is not None and profile.summary and PROFILE_SUMMARY_ID not in seen:
        out.append(CoverSource(PROFILE_SUMMARY_ID, "summary", (profile.summary,)))
    return out
