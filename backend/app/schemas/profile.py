"""Master profile: the user's verified source of truth that every tailored line must cite.

IDs: every entry and every bullet carries a stable ``id``. A blank ID means "not assigned yet"
and is only valid transiently (parser output, new editor rows); persist only profiles that went
through :func:`app.grounding.ids.assign_missing_ids`. Non-blank IDs must be unique across the
whole profile, and they never change once assigned (editing text keeps the ID).
"""

from collections.abc import Iterator
from typing import Annotated, Literal

from pydantic import ConfigDict, Field, field_validator, model_validator

from app.schemas.common import (
    EntityId,
    NonEmptyShortText,
    OptionalEmail,
    OptionalLongText,
    OptionalShortText,
    OptionalUrl,
    ShortText,
    SkillName,
    StrictModel,
    Url,
    dedupe_casefold,
)

SectionName = Literal["experience", "projects", "skills", "education", "publications"]
BulletSection = Literal["experience", "projects", "education"]

MAX_BULLETS_PER_ENTRY = 40
MAX_ENTRIES_PER_SECTION = 100


class Metric(StrictModel):
    """A number mentioned in a bullet, as found by ``grounding.facts.extract_metrics``.

    ``value`` is scaled (``$1.2M`` -> 1200000). ``unit`` is ``"%"``, ``"x"`` (multiplier), a
    currency symbol (``"$"``, ``"€"``...) or a currency code, else ``None``. Ranges such as
    ``20-30%`` set ``max_value``; ``10+`` sets ``at_least``.
    """

    model_config = ConfigDict(allow_inf_nan=False)

    raw: Annotated[str, Field(min_length=1, max_length=100)]
    value: float
    unit: Annotated[str, Field(max_length=10)] | None = None
    max_value: float | None = None
    at_least: bool = False


class Bullet(StrictModel):
    """One achievement line. ``skills`` holds canonical skill names (see ``SkillVocab``)."""

    id: EntityId = ""
    text: Annotated[str, Field(min_length=1, max_length=1000)]
    skills: Annotated[list[SkillName], Field(max_length=50)] = Field(default_factory=list)
    metrics: Annotated[list[Metric], Field(max_length=50)] = Field(default_factory=list)
    confidence: Annotated[float, Field(ge=0.0, le=1.0)] = 1.0
    """Parser confidence that this bullet was extracted correctly (1.0 for user-typed text)."""
    needs_review: bool = False

    @field_validator("skills")
    @classmethod
    def _dedupe_skills(cls, value: list[str]) -> list[str]:
        return dedupe_casefold(value)


Bullets = Annotated[list[Bullet], Field(max_length=MAX_BULLETS_PER_ENTRY)]


class Link(StrictModel):
    label: NonEmptyShortText
    url: Url


class Basics(StrictModel):
    """Contact header. Copied verbatim into tailored resumes; the LLM never writes it."""

    name: ShortText = ""
    email: OptionalEmail = None
    phone: Annotated[str, Field(max_length=50)] | None = None
    location: OptionalShortText = None
    links: Annotated[list[Link], Field(max_length=20)] = Field(default_factory=list)


class ExperienceEntry(StrictModel):
    id: EntityId = ""
    company: ShortText = ""
    title: ShortText = ""
    location: OptionalShortText = None
    start: OptionalShortText = None
    """Free text, e.g. "Jan 2024"."""
    end: OptionalShortText = None
    """Free text, e.g. "Present"."""
    bullets: Bullets = Field(default_factory=list)
    needs_review: bool = False


class ProjectEntry(StrictModel):
    id: EntityId = ""
    name: ShortText = ""
    role: OptionalShortText = None
    url: OptionalUrl = None
    start: OptionalShortText = None
    end: OptionalShortText = None
    technologies: Annotated[list[SkillName], Field(max_length=50)] = Field(default_factory=list)
    bullets: Bullets = Field(default_factory=list)
    needs_review: bool = False

    @field_validator("technologies")
    @classmethod
    def _dedupe_technologies(cls, value: list[str]) -> list[str]:
        return dedupe_casefold(value)


class SkillGroup(StrictModel):
    id: EntityId = ""
    category: ShortText = ""
    items: Annotated[list[SkillName], Field(max_length=200)] = Field(default_factory=list)
    needs_review: bool = False

    @field_validator("items")
    @classmethod
    def _dedupe_items(cls, value: list[str]) -> list[str]:
        return dedupe_casefold(value)


class EducationEntry(StrictModel):
    id: EntityId = ""
    institution: ShortText = ""
    degree: OptionalShortText = None
    field: OptionalShortText = None
    start: OptionalShortText = None
    end: OptionalShortText = None
    gpa: Annotated[str, Field(max_length=30)] | None = None
    bullets: Bullets = Field(default_factory=list)
    needs_review: bool = False


class PublicationEntry(StrictModel):
    id: EntityId = ""
    title: ShortText = ""
    authors: Annotated[list[NonEmptyShortText], Field(max_length=100)] = Field(default_factory=list)
    venue: OptionalShortText = None
    year: Annotated[str, Field(max_length=20)] | None = None
    url: OptionalUrl = None
    needs_review: bool = False


BulletEntry = ExperienceEntry | ProjectEntry | EducationEntry
Entry = ExperienceEntry | ProjectEntry | SkillGroup | EducationEntry | PublicationEntry


class MasterProfile(StrictModel):
    """The full master profile. See module docstring for the ID rules."""

    schema_version: Literal[1] = 1
    basics: Basics = Field(default_factory=Basics)
    summary: OptionalLongText = None
    experience: Annotated[list[ExperienceEntry], Field(max_length=MAX_ENTRIES_PER_SECTION)] = Field(
        default_factory=list
    )
    projects: Annotated[list[ProjectEntry], Field(max_length=MAX_ENTRIES_PER_SECTION)] = Field(
        default_factory=list
    )
    skills: Annotated[list[SkillGroup], Field(max_length=50)] = Field(default_factory=list)
    education: Annotated[list[EducationEntry], Field(max_length=MAX_ENTRIES_PER_SECTION)] = Field(
        default_factory=list
    )
    publications: Annotated[list[PublicationEntry], Field(max_length=MAX_ENTRIES_PER_SECTION)] = (
        Field(default_factory=list)
    )

    @model_validator(mode="after")
    def _ids_unique(self) -> "MasterProfile":
        seen: set[str] = set()
        duplicates: list[str] = []
        for item_id in self._all_ids():
            if not item_id:
                continue
            if item_id in seen and item_id not in duplicates:
                duplicates.append(item_id)
            seen.add(item_id)
        if duplicates:
            raise ValueError(f"duplicate IDs in profile: {', '.join(duplicates)}")
        return self

    def _all_ids(self) -> Iterator[str]:
        for _, entry in self.iter_entries():
            yield entry.id
        for _, _, bullet in self.iter_bullets():
            yield bullet.id

    def iter_entries(self) -> Iterator[tuple[SectionName, Entry]]:
        """Yield ``(section, entry)`` for every entry, in document order."""
        for exp in self.experience:
            yield "experience", exp
        for proj in self.projects:
            yield "projects", proj
        for group in self.skills:
            yield "skills", group
        for edu in self.education:
            yield "education", edu
        for pub in self.publications:
            yield "publications", pub

    def iter_bullets(self) -> Iterator[tuple[BulletSection, BulletEntry, Bullet]]:
        """Yield ``(section, entry, bullet)`` for every bullet, in document order."""
        for exp in self.experience:
            for bullet in exp.bullets:
                yield "experience", exp, bullet
        for proj in self.projects:
            for bullet in proj.bullets:
                yield "projects", proj, bullet
        for edu in self.education:
            for bullet in edu.bullets:
                yield "education", edu, bullet

    def bullet_index(self) -> dict[str, Bullet]:
        """Map bullet ID -> bullet. Bullets with a blank (unassigned) ID are skipped."""
        return {b.id: b for _, _, b in self.iter_bullets() if b.id}

    def entry_index(self) -> dict[str, tuple[SectionName, Entry]]:
        """Map entry ID -> ``(section, entry)``. Blank IDs are skipped."""
        return {e.id: (s, e) for s, e in self.iter_entries() if e.id}

    def bullet_owner_index(self) -> dict[str, str]:
        """Map bullet ID -> ID of the entry that contains it. Blank IDs are skipped."""
        return {b.id: e.id for _, e, b in self.iter_bullets() if b.id}

    def skill_names(self) -> list[str]:
        """All skills the profile claims: skill-group items, project technologies, bullet tags.

        Deduplicated case-insensitively, first spelling wins, document order.
        """
        names: list[str] = []
        for group in self.skills:
            names.extend(group.items)
        for proj in self.projects:
            names.extend(proj.technologies)
        for _, _, bullet in self.iter_bullets():
            names.extend(bullet.skills)
        return dedupe_casefold(names)

    def missing_ids(self) -> list[str]:
        """Paths of entries/bullets whose ID is still blank, e.g. ``experience[0].bullets[2]``."""
        missing: list[str] = []
        counters: dict[str, int] = {}
        for section, entry in self.iter_entries():
            index = counters.get(section, 0)
            counters[section] = index + 1
            if not entry.id:
                missing.append(f"{section}[{index}]")
            if isinstance(entry, ExperienceEntry | ProjectEntry | EducationEntry):
                missing.extend(
                    f"{section}[{index}].bullets[{i}]"
                    for i, b in enumerate(entry.bullets)
                    if not b.id
                )
        return missing


__all__ = [
    "Basics",
    "Bullet",
    "BulletEntry",
    "BulletSection",
    "EducationEntry",
    "Entry",
    "ExperienceEntry",
    "Link",
    "MasterProfile",
    "Metric",
    "ProjectEntry",
    "PublicationEntry",
    "SectionName",
    "SkillGroup",
]
