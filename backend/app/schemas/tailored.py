"""Tailored-resume contracts.

Flow: the LLM returns only :class:`LLMTailorOutput` (which IDs to use, in which order, and the
rephrased bullet text). The tailoring engine assembles a :class:`TailoredResume` itself -
copying ``basics`` and display fields from the profile - so the LLM can never inject contact
details, links, entries or skills. :func:`check_citations` then verifies every reference
against the profile.
"""

from typing import Annotated, Literal

from pydantic import Field, model_validator

from app.schemas.common import (
    PROFILE_SUMMARY_ID,
    MediumText,
    NonEmptyShortText,
    OptionalShortText,
    OptionalUrl,
    RequiredId,
    SkillName,
    StrictModel,
)
from app.schemas.profile import Basics, MasterProfile, SectionName

SectionKind = SectionName
BulletStatus = Literal["unchanged", "rephrased", "reverted", "flagged"]

_NO_BULLET_KINDS: frozenset[str] = frozenset({"skills", "publications"})
_SKILL_KINDS: frozenset[str] = frozenset({"skills", "projects"})

BulletText = Annotated[str, Field(min_length=1, max_length=1000)]


class TailoredBullet(StrictModel):
    """A bullet as shown on the tailored resume. Always cites exactly one profile bullet."""

    source_bullet_id: RequiredId
    text: BulletText
    original_text: BulletText
    """The profile bullet's text at tailoring time (shown in the diff view)."""
    status: BulletStatus = "unchanged"
    flags: Annotated[list[Annotated[str, Field(max_length=300)]], Field(max_length=20)] = Field(
        default_factory=list
    )
    """Human-readable verifier findings, e.g. "number 45% not in source"."""
    accepted: bool | None = None
    """User decision in the diff view; ``None`` = not reviewed yet."""

    @model_validator(mode="after")
    def _status_matches_text(self) -> "TailoredBullet":
        if self.status in ("unchanged", "reverted") and self.text != self.original_text:
            raise ValueError(f"status '{self.status}' requires text == original_text")
        return self


class TailoredEntry(StrictModel):
    """One entry (job, project, degree, skill group, publication) on the tailored resume.

    Display fields are copied from the cited profile entry by the engine:
    ``title`` = company / project name / institution / skill category / publication title;
    ``subtitle`` = job title / role / degree and field / venue; ``details`` = e.g. GPA or authors.
    ``skills`` lists skill names (skills-section items or project technologies) and is only
    allowed in ``skills`` and ``projects`` sections.
    """

    source_entry_id: RequiredId
    title: Annotated[str, Field(max_length=200)] = ""
    subtitle: OptionalShortText = None
    location: OptionalShortText = None
    start: OptionalShortText = None
    end: OptionalShortText = None
    url: OptionalUrl = None
    details: MediumText | None = None
    skills: Annotated[list[SkillName], Field(max_length=100)] = Field(default_factory=list)
    bullets: Annotated[list[TailoredBullet], Field(max_length=20)] = Field(default_factory=list)


class TailoredSection(StrictModel):
    kind: SectionKind
    title: NonEmptyShortText
    entries: Annotated[list[TailoredEntry], Field(max_length=50)] = Field(default_factory=list)

    @model_validator(mode="after")
    def _shape_matches_kind(self) -> "TailoredSection":
        for entry in self.entries:
            if self.kind in _NO_BULLET_KINDS and entry.bullets:
                raise ValueError(f"'{self.kind}' entries cannot have bullets")
            if self.kind not in _SKILL_KINDS and entry.skills:
                raise ValueError(f"'{self.kind}' entries cannot list skills")
        return self


class TailoredSummary(StrictModel):
    text: Annotated[str, Field(min_length=1, max_length=1000)]
    source_ids: Annotated[list[RequiredId], Field(min_length=1, max_length=20)]
    """Bullet or entry IDs backing the summary, or ``"summary"`` for the profile summary."""


class TailoredResume(StrictModel):
    schema_version: Literal[1] = 1
    profile_version_id: Annotated[str, Field(max_length=64)] | None = None
    job_id: Annotated[str, Field(max_length=64)] | None = None
    basics: Basics
    summary: TailoredSummary | None = None
    sections: Annotated[list[TailoredSection], Field(max_length=5)] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_section_kinds(self) -> "TailoredResume":
        kinds = [s.kind for s in self.sections]
        if len(kinds) != len(set(kinds)):
            raise ValueError("each section kind may appear at most once")
        return self

    def iter_bullets(self) -> list[tuple[TailoredSection, TailoredEntry, TailoredBullet]]:
        return [(s, e, b) for s in self.sections for e in s.entries for b in e.bullets]


def check_citations(tailored: TailoredResume, profile: MasterProfile) -> list[str]:
    """Return human-readable grounding problems; an empty list means every citation is valid.

    Checks: basics copied unchanged; summary sources exist; every ``source_entry_id`` exists
    and belongs to the section it appears in; every ``source_bullet_id`` exists, belongs to
    the cited entry, and ``original_text`` equals the profile text; no entry or bullet is used
    twice; every listed skill exists in the profile (case-insensitive, see
    ``MasterProfile.skill_names``).
    """
    problems: list[str] = []
    entries = profile.entry_index()
    bullets = profile.bullet_index()
    owners = profile.bullet_owner_index()
    profile_skills = {s.casefold() for s in profile.skill_names()}

    if tailored.basics != profile.basics:
        problems.append("basics differ from the profile (they must be copied verbatim)")

    if tailored.summary is not None:
        for sid in tailored.summary.source_ids:
            if sid == PROFILE_SUMMARY_ID:
                if not profile.summary:
                    problems.append("summary cites the profile summary, but the profile has none")
            elif sid not in bullets and sid not in entries:
                problems.append(f"summary cites unknown source id '{sid}'")

    seen_entries: set[str] = set()
    seen_bullets: set[str] = set()
    for section in tailored.sections:
        for entry in section.entries:
            eid = entry.source_entry_id
            where = f"{section.kind} entry '{eid}'"
            if eid in seen_entries:
                problems.append(f"duplicate entry: '{eid}' is used more than once")
            seen_entries.add(eid)
            if eid not in entries:
                problems.append(f"unknown source_entry_id '{eid}' in section '{section.kind}'")
            elif entries[eid][0] != section.kind:
                problems.append(
                    f"entry '{eid}' belongs to section '{entries[eid][0]}' but appears in "
                    f"section '{section.kind}'"
                )
            for skill in entry.skills:
                if skill.casefold() not in profile_skills:
                    problems.append(f"skill '{skill}' in {where} is not in the profile")
            for bullet in entry.bullets:
                bid = bullet.source_bullet_id
                if bid in seen_bullets:
                    problems.append(f"duplicate bullet: '{bid}' is used more than once")
                seen_bullets.add(bid)
                if bid not in bullets:
                    problems.append(f"unknown source_bullet_id '{bid}' in {where}")
                    continue
                if owners[bid] != eid:
                    problems.append(
                        f"bullet '{bid}' belongs to entry '{owners[bid]}' but is cited "
                        f"under {where}"
                    )
                if bullet.original_text != bullets[bid].text:
                    problems.append(f"bullet '{bid}' original_text does not match the profile")
    return problems


# --- What the LLM may return -------------------------------------------------------------

LLMBulletText = Annotated[str, Field(min_length=1, max_length=500)]


class LLMBulletChoice(StrictModel):
    """A selected bullet: which profile bullet, and its (possibly rephrased) text."""

    source_bullet_id: RequiredId
    text: LLMBulletText


class LLMEntryChoice(StrictModel):
    """A selected entry. List order is display order. ``skills`` only for skill groups."""

    source_entry_id: RequiredId
    bullets: Annotated[list[LLMBulletChoice], Field(max_length=12)] = Field(default_factory=list)
    skills: Annotated[list[SkillName], Field(max_length=60)] = Field(default_factory=list)


class LLMSectionChoice(StrictModel):
    kind: SectionKind
    entries: Annotated[list[LLMEntryChoice], Field(max_length=20)] = Field(default_factory=list)


class LLMSummaryChoice(StrictModel):
    text: Annotated[str, Field(min_length=1, max_length=600)]
    source_ids: Annotated[list[RequiredId], Field(min_length=1, max_length=20)]


class LLMTailorOutput(StrictModel):
    """The only shape the LLM may return: IDs, order and bullet text. No basics, links,
    titles or dates - the engine copies those from the profile. Extra keys are rejected."""

    sections: Annotated[list[LLMSectionChoice], Field(max_length=5)]
    summary: LLMSummaryChoice | None = None

    @model_validator(mode="after")
    def _unique_section_kinds(self) -> "LLMTailorOutput":
        kinds = [s.kind for s in self.sections]
        if len(kinds) != len(set(kinds)):
            raise ValueError("each section kind may appear at most once")
        return self
