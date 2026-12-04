"""Tailored-resume contracts.

Flow: the LLM returns only :class:`LLMTailorOutput` (which IDs to use, in which order, and the
rephrased bullet text). The tailoring engine assembles a :class:`TailoredResume` itself -
copying ``basics`` and display fields from the profile - so the LLM can never inject contact
details, links, entries or skills. :func:`check_citations` then verifies every reference
against the profile, and that rephrased text is grounded in what it cites.
"""

from typing import Annotated, Literal, TypedDict

from pydantic import Field, model_validator

from app.grounding.check import check_text_grounded
from app.grounding.rephrase import rephrase_problems, summary_problems
from app.grounding.skills_vocab import SkillVocab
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
from app.schemas.profile import (
    Basics,
    EducationEntry,
    Entry,
    ExperienceEntry,
    MasterProfile,
    ProjectEntry,
    SectionName,
    SkillGroup,
)

SectionKind = SectionName
BulletStatus = Literal["unchanged", "rephrased", "reverted", "flagged"]

_NO_BULLET_KINDS: frozenset[str] = frozenset({"skills", "publications"})
_SKILL_KINDS: frozenset[str] = frozenset({"skills", "projects"})

_SHORT_MAX = 200
_DETAILS_MAX = 1000


def _check_entry_shape(kind: str, has_bullets: bool, has_skills: bool) -> None:
    if kind in _NO_BULLET_KINDS and has_bullets:
        raise ValueError(f"'{kind}' entries cannot have bullets")
    if kind not in _SKILL_KINDS and has_skills:
        raise ValueError(f"'{kind}' entries cannot list skills")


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
            _check_entry_shape(self.kind, bool(entry.bullets), bool(entry.skills))
        return self


class TailoredSummary(StrictModel):
    text: Annotated[str, Field(min_length=1, max_length=1000)]
    source_ids: Annotated[list[RequiredId], Field(min_length=1, max_length=20)]
    """Bullet or entry IDs backing the summary, or ``"summary"`` for the profile summary."""
    status: BulletStatus = "unchanged"
    """``unchanged`` = the profile summary verbatim; ``rephrased`` = a verified LLM summary;
    ``flagged`` = an LLM summary that failed verification and was kept for review (it is
    never exported unless ``accepted``; see :func:`app.verify.policy.export_view`)."""
    original_text: Annotated[str, Field(max_length=1000)] | None = None
    """What to show instead of a flagged summary (the profile summary; ``None`` = none)."""
    flags: Annotated[list[Annotated[str, Field(max_length=300)]], Field(max_length=20)] = Field(
        default_factory=list
    )
    accepted: bool | None = None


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


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _join(parts: list[str | None], limit: int) -> str | None:
    text = ", ".join(p for p in parts if p)
    return _clip(text, limit) if text else None


def _authors(authors: list[str]) -> str | None:
    """Comma-joined authors, shortened to "A, B, et al." if over the ``details`` limit."""
    shown: list[str] = []
    for author in authors:
        if len(", ".join([*shown, author, "et al."])) > _DETAILS_MAX:
            return ", ".join([*shown, "et al."])
        shown.append(author)
    return ", ".join(shown) or None


class EntryDisplay(TypedDict):
    """The display fields of a :class:`TailoredEntry`, derived from one profile entry."""

    title: str
    subtitle: str | None
    location: str | None
    start: str | None
    end: str | None
    url: str | None
    details: str | None


DISPLAY_FIELDS: tuple[str, ...] = tuple(EntryDisplay.__annotations__)


def _display(
    title: str,
    *,
    subtitle: str | None = None,
    location: str | None = None,
    start: str | None = None,
    end: str | None = None,
    url: str | None = None,
    details: str | None = None,
) -> EntryDisplay:
    return EntryDisplay(
        title=title,
        subtitle=subtitle,
        location=location,
        start=start,
        end=end,
        url=url,
        details=details,
    )


def entry_display(entry: Entry) -> EntryDisplay:
    """Display fields the engine must copy onto the tailored entry for ``entry``.

    This is the single mapping used both to build and to verify tailored entries (see the
    :class:`TailoredEntry` docstring); :func:`check_citations` requires exact equality.
    """
    if isinstance(entry, ExperienceEntry):
        return _display(
            entry.company,
            subtitle=entry.title or None,
            location=entry.location,
            start=entry.start,
            end=entry.end,
        )
    if isinstance(entry, ProjectEntry):
        return _display(
            entry.name, subtitle=entry.role, start=entry.start, end=entry.end, url=entry.url
        )
    if isinstance(entry, SkillGroup):
        return _display(entry.category)
    if isinstance(entry, EducationEntry):
        return _display(
            entry.institution,
            subtitle=_join([entry.degree, entry.field], _SHORT_MAX),
            start=entry.start,
            end=entry.end,
            details=f"GPA: {entry.gpa}" if entry.gpa else None,
        )
    return _display(
        entry.title,
        subtitle=entry.venue,
        end=entry.year,
        url=entry.url,
        details=_authors(entry.authors),
    )


def entry_skill_names(entry: Entry) -> list[str]:
    """Skills a tailored entry citing ``entry`` may list: its own technologies or items."""
    if isinstance(entry, ProjectEntry):
        return list(entry.technologies)
    if isinstance(entry, SkillGroup):
        return list(entry.items)
    return []


def entry_source_texts(entry: Entry) -> list[str]:
    """Every text of a profile entry (fields, skills, bullets) that a citation may rely on."""
    texts: list[str] = []
    for value in entry.model_dump(exclude={"id", "needs_review", "bullets"}).values():
        if isinstance(value, str) and value:
            texts.append(value)
        elif isinstance(value, list):
            texts.extend(v for v in value if isinstance(v, str) and v)
    if isinstance(entry, ExperienceEntry | ProjectEntry | EducationEntry):
        texts.extend(b.text for b in entry.bullets)
    return texts


def summary_source_texts(source_ids: list[str], profile: MasterProfile) -> list[str]:
    """Every text a summary citing ``source_ids`` may rely on (unknown IDs contribute none)."""
    return _summary_sources(source_ids, profile)


def _summary_sources(source_ids: list[str], profile: MasterProfile) -> list[str]:
    bullets = profile.bullet_index()
    entries = profile.entry_index()
    texts: list[str] = []
    for sid in source_ids:
        if sid == PROFILE_SUMMARY_ID:
            texts.extend([profile.summary] if profile.summary else [])
        elif sid in bullets:
            texts.append(bullets[sid].text)
        elif sid in entries:
            texts.extend(entry_source_texts(entries[sid][1]))
    return texts


def check_citations(
    tailored: TailoredResume, profile: MasterProfile, vocab: SkillVocab | None = None
) -> list[str]:
    """Return human-readable grounding problems; an empty list means every citation is valid.

    Checks:

    * basics copied unchanged;
    * summary sources exist; a summary equal to the profile summary always passes, any other
      summary must be grounded (numbers and skills) and extractive: every sentence a
      closed-allowlist rephrase of one sentence of a cited source or of the profile summary
      (:func:`app.grounding.rephrase.summary_problems`);
    * every ``source_entry_id`` exists, belongs to the section it appears in, and the
      entry's display fields equal :func:`entry_display` of the cited profile entry;
    * skills appear only on ``skills``/``projects`` entries and come from the cited entry's
      own items/technologies (case-insensitive), not from elsewhere in the profile;
    * every ``source_bullet_id`` exists, belongs to the cited entry, and ``original_text``
      equals the profile text; ``rephrased`` bullets are closed-allowlist rephrases of their
      source bullet (:func:`app.grounding.rephrase.rephrase_problems`; dropping a number is
      allowed here, inventing one is not);
    * ``flagged`` bullets and summaries are unverified by definition (verifier ``flag``
      policy): their text is not checked here, and :func:`app.verify.policy.export_view`
      never exports it unless the user accepted it;
    * no entry or bullet is used twice.

    ``vocab`` (default: built-in + the profile's own skills) drives skill detection.
    """
    vocab = vocab or SkillVocab.from_profile(profile)
    problems: list[str] = []
    entries = profile.entry_index()
    bullets = profile.bullet_index()
    owners = profile.bullet_owner_index()

    if tailored.basics != profile.basics:
        problems.append("basics differ from the profile (they must be copied verbatim)")

    if tailored.summary is not None:
        for sid in tailored.summary.source_ids:
            if sid == PROFILE_SUMMARY_ID:
                if not profile.summary:
                    problems.append("summary cites the profile summary, but the profile has none")
            elif sid not in bullets and sid not in entries:
                problems.append(f"summary cites unknown source id '{sid}'")
        text = tailored.summary.text
        if tailored.summary.status == "flagged":
            # Unverified by definition: never exported unless the user accepts it. What is
            # exported instead must be the profile's own summary (or nothing).
            fallback = tailored.summary.original_text
            if fallback is not None and fallback != profile.summary:
                problems.append("flagged summary: original_text is not the profile summary")
        elif not (profile.summary and " ".join(text.split()) == " ".join(profile.summary.split())):
            sources = _summary_sources(tailored.summary.source_ids, profile)
            if profile.summary and profile.summary not in sources:
                sources.append(profile.summary)
            problems.extend(f"summary: {p}" for p in check_text_grounded(text, sources, vocab))
            problems.extend(f"summary: {p}" for p in summary_problems(text, sources, vocab))

    seen_entries: set[str] = set()
    seen_bullets: set[str] = set()
    for section in tailored.sections:
        for entry in section.entries:
            eid = entry.source_entry_id
            where = f"{section.kind} entry '{eid}'"
            if eid in seen_entries:
                problems.append(f"duplicate entry: '{eid}' is used more than once")
            seen_entries.add(eid)
            if section.kind not in _SKILL_KINDS and entry.skills:
                problems.append(f"{where} lists skills, but '{section.kind}' entries cannot")
            if eid not in entries:
                problems.append(f"unknown source_entry_id '{eid}' in section '{section.kind}'")
            elif entries[eid][0] != section.kind:
                problems.append(
                    f"entry '{eid}' belongs to section '{entries[eid][0]}' but appears in "
                    f"section '{section.kind}'"
                )
            else:
                source_entry = entries[eid][1]
                expected = entry_display(source_entry)
                problems.extend(
                    f"{where} field '{name}' does not match the profile"
                    for name in DISPLAY_FIELDS
                    if getattr(entry, name) != expected[name]  # type: ignore[literal-required]
                )
                own = {s.casefold() for s in entry_skill_names(source_entry)}
                problems.extend(
                    f"skill '{skill}' in {where} is not one of that entry's own skills"
                    for skill in entry.skills
                    if skill.casefold() not in own
                )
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
                if bullet.status == "rephrased":
                    problems.extend(
                        f"bullet '{bid}': {p}"
                        for p in rephrase_problems(
                            bullet.text, bullets[bid].text, vocab, keep_numbers=False
                        )
                    )
    return problems


# --- What the LLM may return -------------------------------------------------------------

LLMBulletText = Annotated[str, Field(min_length=1, max_length=500)]


class LLMBulletChoice(StrictModel):
    """A selected bullet: which profile bullet, and its (possibly rephrased) text."""

    source_bullet_id: RequiredId
    text: LLMBulletText


class LLMEntryChoice(StrictModel):
    """A selected entry. List order is display order.

    ``skills`` only for skill groups and projects (chosen from that entry's own items or
    technologies); bullets never for skill groups or publications.
    """

    source_entry_id: RequiredId
    bullets: Annotated[list[LLMBulletChoice], Field(max_length=12)] = Field(default_factory=list)
    skills: Annotated[list[SkillName], Field(max_length=60)] = Field(default_factory=list)

    @model_validator(mode="after")
    def _no_repeats(self) -> "LLMEntryChoice":
        skills = [s.casefold() for s in self.skills]
        if len(skills) != len(set(skills)):
            raise ValueError("an entry may list each skill at most once")
        return self


class LLMSectionChoice(StrictModel):
    kind: SectionKind
    entries: Annotated[list[LLMEntryChoice], Field(max_length=20)] = Field(default_factory=list)

    @model_validator(mode="after")
    def _shape_matches_kind(self) -> "LLMSectionChoice":
        for entry in self.entries:
            _check_entry_shape(self.kind, bool(entry.bullets), bool(entry.skills))
        return self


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
        entry_ids = [e.source_entry_id for s in self.sections for e in s.entries]
        if len(entry_ids) != len(set(entry_ids)):
            raise ValueError("each entry may be selected at most once")
        bullet_ids = [
            b.source_bullet_id for s in self.sections for e in s.entries for b in e.bullets
        ]
        if len(bullet_ids) != len(set(bullet_ids)):
            raise ValueError("each bullet may be selected at most once")
        return self
