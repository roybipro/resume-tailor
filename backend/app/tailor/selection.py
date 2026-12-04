"""Deterministic content selection: which sections, entries, bullets and skills to show.

Given a :class:`~app.tailor.retrieval.Ranking`, :func:`select_content` keeps the most relevant
content that fits the page budget (with some slack, so the LLM still has a choice):

* sections in a fixed order (education first for intern/junior roles or when there is no
  experience);
* entries ordered by relevance, then recency (stable), capped per section;
* bullets ordered by relevance, capped per entry;
* skills: the profile's own skill-group items that match the JD first (exact profile
  spelling), then the others, capped overall; project technologies likewise.

:func:`build_resume` turns a selection into a :class:`TailoredResume` with every bullet's
original text (status ``unchanged``): the deterministic fallback when the LLM is unavailable.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass

from app.grounding.skills_vocab import SkillVocab
from app.schemas.common import PROFILE_SUMMARY_ID
from app.schemas.jd import JDAnalysis
from app.schemas.profile import (
    EducationEntry,
    Entry,
    ExperienceEntry,
    MasterProfile,
    ProjectEntry,
    PublicationEntry,
    SectionName,
    SkillGroup,
)
from app.schemas.tailored import (
    TailoredBullet,
    TailoredEntry,
    TailoredResume,
    TailoredSection,
    TailoredSummary,
    entry_display,
)
from app.tailor.budget import PageBudget
from app.tailor.retrieval import Ranking

SECTION_TITLES: dict[SectionName, str] = {
    "experience": "Experience",
    "projects": "Projects",
    "skills": "Skills",
    "education": "Education",
    "publications": "Publications",
}

MAX_ENTRIES: dict[SectionName, int] = {
    "experience": 6,
    "projects": 4,
    "skills": 8,
    "education": 4,
    "publications": 6,
}
MAX_BULLETS: dict[SectionName, int] = {"experience": 5, "projects": 3, "education": 2}
MAX_SKILL_ITEMS = 30
"""Total skill-group items shown in the skills section."""
MAX_PROJECT_SKILLS = 8
SUMMARY_MAX_CHARS = 1000
"""``TailoredSummary.text`` limit; longer profile summaries are omitted, never cut."""
SELECTION_SLACK = 1.2
"""Candidates handed to the LLM may exceed the estimated page budget by this factor."""

_EARLY_CAREER = frozenset({"intern", "junior"})


@dataclass(frozen=True)
class SelectedEntry:
    entry_id: str
    bullet_ids: tuple[str, ...] = ()
    skills: tuple[str, ...] = ()


@dataclass(frozen=True)
class SelectedSection:
    kind: SectionName
    entries: tuple[SelectedEntry, ...]


@dataclass(frozen=True)
class Selection:
    sections: tuple[SelectedSection, ...]
    include_summary: bool = False

    def section(self, kind: str) -> SelectedSection | None:
        return next((s for s in self.sections if s.kind == kind), None)

    def entry(self, entry_id: str) -> tuple[SectionName, SelectedEntry] | None:
        for section in self.sections:
            for entry in section.entries:
                if entry.entry_id == entry_id:
                    return section.kind, entry
        return None

    def bullet_ids(self) -> list[str]:
        return [b for s in self.sections for e in s.entries for b in e.bullet_ids]


def section_order(profile: MasterProfile, analysis: JDAnalysis) -> list[SectionName]:
    if analysis.seniority in _EARLY_CAREER or not profile.experience:
        return ["education", "experience", "projects", "skills", "publications"]
    return ["experience", "projects", "skills", "education", "publications"]


_YEAR = re.compile(r"\b(19[5-9]\d|20\d\d)\b")
_MONTHS = {
    m: i + 1
    for i, m in enumerate(
        ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
    )
}
_ONGOING = re.compile(r"\b(present|current|now|ongoing|today)\b", re.IGNORECASE)


def _date_key(value: str | None) -> tuple[int, int]:
    if not value:
        return (0, 0)
    if _ONGOING.search(value):
        return (9999, 12)
    years = _YEAR.findall(value)
    if not years:
        return (0, 0)
    month = 0
    for word in re.findall(r"[A-Za-z]{3,}", value):
        month = _MONTHS.get(word[:3].lower(), month)
    return (int(years[-1]), month)


def recency_key(entry: Entry) -> tuple[int, int]:
    """(year, month) of the entry's end (or start); ongoing = newest; unknown = oldest."""
    if isinstance(entry, ExperienceEntry | ProjectEntry | EducationEntry):
        return max(_date_key(entry.end), _date_key(entry.start))
    if isinstance(entry, PublicationEntry):
        return _date_key(entry.year)
    return (0, 0)


def _order_entries[E: Entry](entries: list[E], relevance: Mapping[str, float]) -> list[E]:
    indexed = list(enumerate(entries))
    indexed.sort(
        key=lambda pair: (
            -relevance.get(pair[1].id, 0.0),
            tuple(-x for x in recency_key(pair[1])),
            pair[0],
        )
    )
    return [e for _, e in indexed]


def _matches(name: str, jd_skills: Mapping[str, float], vocab: SkillVocab) -> float:
    canonical = vocab.canonical(name)
    return jd_skills.get(canonical, 0.0) if canonical is not None else 0.0


def order_skills(names: list[str], jd_skills: Mapping[str, float], vocab: SkillVocab) -> list[str]:
    """``names`` with JD-matched ones first (stable within each group)."""
    matched = [n for n in names if _matches(n, jd_skills, vocab) > 0]
    return matched + [n for n in names if n not in matched]


def select_skill_groups(
    groups: list[SkillGroup],
    jd_skills: Mapping[str, float],
    vocab: SkillVocab,
    cap: int = MAX_SKILL_ITEMS,
) -> list[SelectedEntry]:
    """Skill groups with JD-matched items first, capped at ``cap`` items in total.

    Matched items are kept before any unmatched one; groups with more JD weight come first.
    Spelling is the profile's own.
    """
    usable = [g for g in groups if g.id and g.items]
    weights = {g.id: sum(_matches(i, jd_skills, vocab) for i in g.items) for g in usable}
    ordered = sorted(enumerate(usable), key=lambda p: (-weights[p[1].id], p[0]))
    keep: set[tuple[str, str]] = set()
    for matched_pass in (True, False):
        for _, group in ordered:
            for item in group.items:
                is_match = _matches(item, jd_skills, vocab) > 0
                if is_match == matched_pass and len(keep) < cap:
                    keep.add((group.id, item))
    out: list[SelectedEntry] = []
    for _, group in ordered[: MAX_ENTRIES["skills"]]:
        items = [i for i in order_skills(group.items, jd_skills, vocab) if (group.id, i) in keep]
        if items:
            out.append(SelectedEntry(group.id, (), tuple(items)))
    return out


def _bullet_entry(
    kind: SectionName,
    entry: ExperienceEntry | ProjectEntry | EducationEntry,
    ranking: Ranking,
    jd_skills: Mapping[str, float],
    vocab: SkillVocab,
) -> SelectedEntry:
    scored = [
        (ranking.bullets[b.id].score if b.id in ranking.bullets else 0.0, i, b.id)
        for i, b in enumerate(entry.bullets)
        if b.id
    ]
    scored.sort(key=lambda t: (-t[0], t[1]))
    bullet_ids = tuple(bid for _, _, bid in scored[: MAX_BULLETS[kind]])
    skills: tuple[str, ...] = ()
    if isinstance(entry, ProjectEntry):
        skills = tuple(order_skills(entry.technologies, jd_skills, vocab)[:MAX_PROJECT_SKILLS])
    return SelectedEntry(entry.id, bullet_ids, skills)


def _initial_selection(
    profile: MasterProfile, analysis: JDAnalysis, ranking: Ranking, vocab: SkillVocab
) -> Selection:
    jd_skills = ranking.jd_skills
    sections: list[SelectedSection] = []
    for kind in section_order(profile, analysis):
        entries: list[SelectedEntry] = []
        if kind == "skills":
            entries = select_skill_groups(profile.skills, jd_skills, vocab)
        elif kind == "publications":
            pubs = _order_entries([p for p in profile.publications if p.id], ranking.entries)
            entries = [SelectedEntry(p.id) for p in pubs[: MAX_ENTRIES[kind]]]
        else:
            source: list[ExperienceEntry] | list[ProjectEntry] | list[EducationEntry] = (
                profile.experience
                if kind == "experience"
                else profile.projects
                if kind == "projects"
                else profile.education
            )
            ordered = _order_entries([e for e in source if e.id], ranking.entries)
            entries = [
                _bullet_entry(kind, e, ranking, jd_skills, vocab)
                for e in ordered[: MAX_ENTRIES[kind]]
            ]
        if entries:
            sections.append(SelectedSection(kind, tuple(entries)))
    include_summary = bool(profile.summary) and len(profile.summary or "") <= SUMMARY_MAX_CHARS
    return Selection(tuple(sections), include_summary)


def profile_summary(profile: MasterProfile) -> TailoredSummary | None:
    """The profile's own summary as a tailored summary, if it fits the contract."""
    if not profile.summary or len(profile.summary) > SUMMARY_MAX_CHARS:
        return None
    return TailoredSummary(text=profile.summary, source_ids=[PROFILE_SUMMARY_ID])


def build_entry(
    entry: Entry, skills: tuple[str, ...] | list[str], bullets: list[TailoredBullet]
) -> TailoredEntry:
    return TailoredEntry(
        source_entry_id=entry.id, **entry_display(entry), skills=list(skills), bullets=bullets
    )


def build_resume(
    profile: MasterProfile,
    selection: Selection,
    *,
    profile_version_id: str | None = None,
    job_id: str | None = None,
) -> TailoredResume:
    """The selection as a resume with every bullet's original text (status ``unchanged``)."""
    entries = profile.entry_index()
    bullets = profile.bullet_index()
    sections: list[TailoredSection] = []
    for section in selection.sections:
        built = []
        for chosen in section.entries:
            source = entries[chosen.entry_id][1]
            tailored_bullets = [
                TailoredBullet(
                    source_bullet_id=bid, text=bullets[bid].text, original_text=bullets[bid].text
                )
                for bid in chosen.bullet_ids
            ]
            built.append(build_entry(source, chosen.skills, tailored_bullets))
        sections.append(
            TailoredSection(kind=section.kind, title=SECTION_TITLES[section.kind], entries=built)
        )
    return TailoredResume(
        profile_version_id=profile_version_id,
        job_id=job_id,
        basics=profile.basics.model_copy(deep=True),
        summary=profile_summary(profile) if selection.include_summary else None,
        sections=sections,
    )


def selection_from_resume(resume: TailoredResume) -> Selection:
    return Selection(
        sections=tuple(
            SelectedSection(
                s.kind,
                tuple(
                    SelectedEntry(
                        e.source_entry_id,
                        tuple(b.source_bullet_id for b in e.bullets),
                        tuple(e.skills),
                    )
                    for e in s.entries
                ),
            )
            for s in resume.sections
        ),
        include_summary=resume.summary is not None,
    )


def select_content(
    profile: MasterProfile,
    analysis: JDAnalysis,
    ranking: Ranking,
    budget: PageBudget,
    *,
    vocab: SkillVocab | None = None,
    slack: float = SELECTION_SLACK,
) -> Selection:
    """Most relevant content that fits ``budget`` (by estimate, times ``slack``)."""
    vocab = vocab or SkillVocab.from_profile(profile)
    initial = _initial_selection(profile, analysis, ranking, vocab)
    draft = build_resume(profile, initial)
    fitted = budget.fit(draft, None, relevance=ranking.relevance(), slack=slack)
    return selection_from_resume(fitted.resume)
