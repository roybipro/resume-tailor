"""Deterministic content selection: which sections, entries, bullets and skills to show.

Given a :class:`~app.tailor.retrieval.Ranking`, :func:`select_content` keeps the most relevant
content that fits the page budget (with some slack, so the LLM still has a choice), without
giving up JD coverage:

* **coverage reservation** first: a greedy set cover over the JD's must-have requirements,
  then its nice-to-haves, scored with the evidence rules of :mod:`app.match.coverage` (as a
  tailored resume shows it: bullet text and listed skills). For each requirement the whole
  profile could cover better than the content reserved so far, the bullet (with its entry)
  that improves it most is reserved - ties go to the one helping more other requirements,
  then the shorter, then the more relevant one. Reserved bullets and entries are always
  selected and the page budget drops them only after everything else
  (:meth:`~app.tailor.budget.PageBudget.fit` ``protected``);
* sections in a fixed order (education first for intern/junior roles or when there is no
  experience);
* entries ordered by relevance, then recency (stable), capped per section;
* bullets ordered by relevance, capped per entry;
* skills: the profile's own skill-group items that are evidence for a JD requirement first,
  then other JD-matched ones, then the rest (exact profile spelling), capped overall; project
  technologies likewise.

:func:`build_resume` turns a selection into a :class:`TailoredResume` with every bullet's
original text (status ``unchanged``): the deterministic fallback when the LLM is unavailable.
"""

import re
from collections.abc import Iterable, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field

from app.grounding.skills_vocab import SkillVocab
from app.match.coverage import (
    STATUS_CREDIT,
    CoverageSource,
    RequirementEvidence,
    SourceBullet,
    requirement_evidence,
    score_tailored,
    skill_list_evidence,
    tailored_vocab,
)
from app.schemas.common import PROFILE_SUMMARY_ID
from app.schemas.jd import JDAnalysis
from app.schemas.match import CoverageStatus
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
from app.tailor.budget import (
    BULLET_CHARS_PER_LINE,
    ENTRY_GAP_LINES,
    ENTRY_HEADER_LINES,
    ENTRY_SUBTITLE_LINES,
    PageBudget,
    wrapped_lines,
)
from app.tailor.retrieval import Ranking, implied_skills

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
    reserved: frozenset[str] = frozenset()
    """Bullet and entry IDs reserved as JD-requirement evidence (see :func:`reserve_coverage`);
    the page budget drops them only as a last resort."""
    reserved_dropped: tuple[str, ...] = ()
    """Reserved IDs the slack page budget still had to drop (reported by the engine)."""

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


def _required(name: str, required: AbstractSet[str], vocab: SkillVocab) -> bool:
    """``name`` shows (or implies) one of the ``required`` skills (casefolded canonical names)."""
    if not required:
        return False
    canonical = vocab.canonical(name) or " ".join(name.split())
    return any(s.casefold() in required for s in [canonical, *implied_skills([canonical])])


def _skill_rank(
    name: str, jd_skills: Mapping[str, float], vocab: SkillVocab, required: AbstractSet[str]
) -> int:
    """0: evidence for a requirement, 1: other JD match, 2: unmatched."""
    if _required(name, required, vocab):
        return 0
    return 1 if _matches(name, jd_skills, vocab) > 0 else 2


def order_skills(
    names: list[str],
    jd_skills: Mapping[str, float],
    vocab: SkillVocab,
    required: AbstractSet[str] = frozenset(),
) -> list[str]:
    """``names`` with requirement evidence first, then other JD-matched ones (stable)."""
    indexed = sorted(
        enumerate(names), key=lambda p: (_skill_rank(p[1], jd_skills, vocab, required), p[0])
    )
    return [n for _, n in indexed]


def select_skill_groups(
    groups: list[SkillGroup],
    jd_skills: Mapping[str, float],
    vocab: SkillVocab,
    cap: int = MAX_SKILL_ITEMS,
    required: AbstractSet[str] = frozenset(),
) -> list[SelectedEntry]:
    """Skill groups with JD-matched items first, capped at ``cap`` items in total.

    Items that are evidence for a JD requirement (``required``: casefolded canonical skills)
    are kept first, then other matched items, then unmatched ones; groups holding requirement
    evidence come first, then groups with more JD weight. Spelling is the profile's own.
    """
    usable = [g for g in groups if g.id and g.items]
    weights = {g.id: sum(_matches(i, jd_skills, vocab) for i in g.items) for g in usable}
    needed = {g.id: any(_required(i, required, vocab) for i in g.items) for g in usable}
    ordered = sorted(
        enumerate(usable), key=lambda p: (not needed[p[1].id], -weights[p[1].id], p[0])
    )[: MAX_ENTRIES["skills"]]
    keep: set[tuple[str, str]] = set()
    for rank in (0, 1, 2):
        for _, group in ordered:
            for item in group.items:
                if _skill_rank(item, jd_skills, vocab, required) == rank and len(keep) < cap:
                    keep.add((group.id, item))
    out: list[SelectedEntry] = []
    for _, group in ordered:
        items = [
            i
            for i in order_skills(group.items, jd_skills, vocab, required)
            if (group.id, i) in keep
        ]
        if items:
            out.append(SelectedEntry(group.id, (), tuple(items)))
    return out


def _bullet_entry(
    kind: SectionName,
    entry: ExperienceEntry | ProjectEntry | EducationEntry,
    ranking: Ranking,
    jd_skills: Mapping[str, float],
    vocab: SkillVocab,
    reserved: AbstractSet[str] = frozenset(),
    required: AbstractSet[str] = frozenset(),
) -> SelectedEntry:
    """Reserved bullets plus the most relevant others, capped per entry; relevance order."""
    scored = [
        (ranking.bullets[b.id].score if b.id in ranking.bullets else 0.0, i, b.id)
        for i, b in enumerate(entry.bullets)
        if b.id
    ]
    scored.sort(key=lambda t: (-t[0], t[1]))
    must = {bid for _, _, bid in scored if bid in reserved}
    room = max(MAX_BULLETS[kind] - len(must), 0)
    others = [bid for _, _, bid in scored if bid not in must][:room]
    chosen = must.union(others)
    bullet_ids = tuple(bid for _, _, bid in scored if bid in chosen)
    skills: tuple[str, ...] = ()
    if isinstance(entry, ProjectEntry):
        skills = tuple(project_skills(entry, jd_skills, vocab, required))
    return SelectedEntry(entry.id, bullet_ids, skills)


def project_skills(
    entry: ProjectEntry,
    jd_skills: Mapping[str, float],
    vocab: SkillVocab,
    required: AbstractSet[str] = frozenset(),
) -> list[str]:
    """The technologies a selected project shows: requirement evidence / JD matches first."""
    return order_skills(entry.technologies, jd_skills, vocab, required)[:MAX_PROJECT_SKILLS]


_BULLET_KINDS: tuple[SectionName, ...] = ("experience", "projects", "education")


def _section_entries(
    profile: MasterProfile, kind: SectionName
) -> list[ExperienceEntry] | list[ProjectEntry] | list[EducationEntry]:
    if kind == "experience":
        return profile.experience
    if kind == "projects":
        return profile.projects
    return profile.education


def _initial_selection(
    profile: MasterProfile,
    analysis: JDAnalysis,
    ranking: Ranking,
    vocab: SkillVocab,
    reservation: "Reservation | None" = None,
) -> Selection:
    jd_skills = ranking.jd_skills
    reserved = reservation.ids if reservation else frozenset()
    required = reservation.required_skills if reservation else frozenset()
    sections: list[SelectedSection] = []
    for kind in section_order(profile, analysis):
        entries: list[SelectedEntry] = []
        if kind == "skills":
            entries = select_skill_groups(profile.skills, jd_skills, vocab, required=required)
        elif kind == "publications":
            pubs = _order_entries([p for p in profile.publications if p.id], ranking.entries)
            entries = [SelectedEntry(p.id) for p in pubs[: MAX_ENTRIES[kind]]]
        else:
            source = [e for e in _section_entries(profile, kind) if e.id]
            ordered = _order_entries(source, ranking.entries)
            must = {e.id for e in ordered if e.id in reserved}
            room = max(MAX_ENTRIES[kind] - len(must), 0)
            chosen = must | {e.id for e in [e for e in ordered if e.id not in must][:room]}
            entries = [
                _bullet_entry(kind, e, ranking, jd_skills, vocab, reserved, required)
                for e in ordered
                if e.id in chosen
            ]
        if entries:
            sections.append(SelectedSection(kind, tuple(entries)))
    include_summary = bool(profile.summary) and len(profile.summary or "") <= SUMMARY_MAX_CHARS
    return Selection(tuple(sections), include_summary, reserved)


# --- Coverage reservation -----------------------------------------------------------------


@dataclass(frozen=True)
class Reservation:
    """Content reserved as JD-requirement evidence, and what it is expected to achieve."""

    bullets: tuple[str, ...] = ()
    """Reserved bullet IDs, in the order the greedy cover picked them."""
    entries: tuple[str, ...] = ()
    """Entries owning reserved bullets."""
    required_skills: frozenset[str] = frozenset()
    """Casefolded requirement skills (kept first in the skills section / project lists)."""
    target: dict[str, CoverageStatus] = field(default_factory=dict)
    """Requirement ID -> best status the whole profile can show (as a tailored resume)."""
    reached: dict[str, CoverageStatus] = field(default_factory=dict)
    """Requirement ID -> status the reserved content (plus listed skills) shows."""

    @property
    def ids(self) -> frozenset[str]:
        return frozenset(self.bullets) | frozenset(self.entries)


@dataclass(frozen=True)
class _Unit:
    """A candidate for reservation: one bullet (index into the evidence source) and its entry."""

    index: int
    bullet_id: str
    entry_id: str
    lines: float
    """Bullet lines; an entry's header lines are added while the entry is not yet reserved."""
    entry_lines: float
    relevance: float
    order: int


def _entry_header_lines(entry: Entry) -> float:
    """Header lines of ``entry`` as the page estimate counts them (see ``budget``)."""
    shown = entry_display(entry)
    second = shown.get("subtitle") or shown.get("location")
    return ENTRY_HEADER_LINES + ENTRY_GAP_LINES + (ENTRY_SUBTITLE_LINES if second else 0.0)


def _credit(status: CoverageStatus) -> float:
    return STATUS_CREDIT[status]


def reserve_coverage(
    profile: MasterProfile,
    analysis: JDAnalysis,
    ranking: Ranking,
    vocab: SkillVocab,
) -> Reservation:
    """Greedy set cover: reserve, per requirement (must-haves first), the bullets whose
    evidence lifts it to the best status the whole profile can show as a tailored resume.

    Evidence is :func:`app.match.coverage.requirement_evidence` over every selectable bullet
    as a tailored resume shows it (bullet text, no tags), plus the skills section and the
    technologies of reserved projects. Deterministic: ties break on how many other
    requirements a bullet helps, then fewer lines, then relevance, then profile order.
    """
    jd_skills = ranking.jd_skills
    entry_of: dict[str, ExperienceEntry | ProjectEntry | EducationEntry] = {}
    pool: list[tuple[str, str, str]] = []  # (bullet id, entry id, text)
    for kind in _BULLET_KINDS:
        for entry in _section_entries(profile, kind):
            if not entry.id:
                continue
            entry_of[entry.id] = entry
            pool.extend((b.id, entry.id, b.text) for b in entry.bullets if b.id)

    # Requirement skills, to rank the listed skills (needs the requirements' skill lists).
    probe = requirement_evidence(CoverageSource([]), analysis, vocab)
    required = frozenset(s.casefold() for r in probe for s in r.skills)

    skills_section = select_skill_groups(profile.skills, jd_skills, vocab, required=required)
    section_items = [i for e in skills_section for i in e.skills]
    techs = {
        eid: project_skills(e, jd_skills, vocab, required)
        for eid, e in entry_of.items()
        if isinstance(e, ProjectEntry)
    }
    listed = [(n, "Skills") for n in section_items]
    listed += [(t, "Project") for names in techs.values() for t in names]
    source = CoverageSource([SourceBullet(bid, eid, text, ()) for bid, eid, text in pool], listed)
    evocab = tailored_vocab(source)
    evidence = requirement_evidence(source, analysis, evocab)
    section_ev = {
        r.requirement_id: skill_list_evidence(r.skills, section_items, evocab) for r in evidence
    }
    tech_ev = {
        (r.requirement_id, eid): skill_list_evidence(r.skills, names, evocab)
        for r in evidence
        for eid, names in techs.items()
    }
    relevance = ranking.relevance()
    units = [
        _Unit(
            index=i,
            bullet_id=bid,
            entry_id=eid,
            lines=float(wrapped_lines(text, BULLET_CHARS_PER_LINE)),
            entry_lines=_entry_header_lines(entry_of[eid]),
            relevance=relevance.get(bid, 0.0),
            order=i,
        )
        for i, (bid, eid, text) in enumerate(pool)
    ]

    chosen: list[_Unit] = []

    def status(req: RequirementEvidence, extra: Iterable[_Unit] = ()) -> CoverageStatus:
        picked = [*chosen, *extra]
        listed_ev = [section_ev[req.requirement_id]]
        listed_ev += [
            tech_ev[(req.requirement_id, eid)]
            for eid in dict.fromkeys(u.entry_id for u in picked)
            if (req.requirement_id, eid) in tech_ev
        ]
        return req.status([u.index for u in picked], listed_ev)

    target = {
        r.requirement_id: req_best
        for r in evidence
        for req_best in [
            r.status(
                None,
                [section_ev[r.requirement_id]]
                + [ev for (rid, _), ev in tech_ev.items() if rid == r.requirement_id],
            )
        ]
    }
    for priority in ("must", "nice"):
        group = [r for r in evidence if r.priority == priority]
        for req in group:
            while _credit(status(req)) < _credit(target[req.requirement_id]):
                current = _credit(status(req))
                taken = {u.bullet_id for u in chosen}
                entries = {u.entry_id for u in chosen}
                best: tuple[tuple[float, float, float, float, int], _Unit] | None = None
                for unit in units:
                    if unit.bullet_id in taken:
                        continue
                    gain = _credit(status(req, [unit])) - current
                    if gain <= 0:
                        continue
                    others = sum(
                        _credit(status(o, [unit])) - _credit(status(o))
                        for o in group
                        if o is not req and _credit(status(o)) < _credit(target[o.requirement_id])
                    )
                    cost = unit.lines + (0.0 if unit.entry_id in entries else unit.entry_lines)
                    key = (-gain, -others, cost, -unit.relevance, unit.order)
                    if best is None or key < best[0]:
                        best = (key, unit)
                if best is None:
                    break
                chosen.append(best[1])
    return Reservation(
        bullets=tuple(u.bullet_id for u in chosen),
        entries=tuple(dict.fromkeys(u.entry_id for u in chosen)),
        required_skills=required,
        target=target,
        reached={r.requirement_id: status(r) for r in evidence},
    )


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


MAX_REPAIRS = 4
"""Single add/remove steps tried when the fitted selection still falls short of a target."""


def _coverage_credit(
    resume: TailoredResume, analysis: JDAnalysis, target: Mapping[str, CoverageStatus]
) -> tuple[float, float, bool]:
    """``(must credit, nice credit, every target reached)`` as the coverage scorer sees it."""
    report = score_tailored(resume, analysis)
    must = sum(_credit(r.status) for r in report.requirements if r.priority == "must")
    nice = sum(_credit(r.status) for r in report.requirements if r.priority == "nice")
    reached = all(
        _credit(r.status) >= _credit(target.get(r.requirement_id, "missing"))
        for r in report.requirements
    )
    return must, nice, reached


def _bullet_order(entry: Entry, ranking: Ranking) -> dict[str, tuple[float, int]]:
    return {
        b.id: (-(ranking.bullets[b.id].score if b.id in ranking.bullets else 0.0), i)
        for i, b in enumerate(getattr(entry, "bullets", ()))
        if b.id
    }


def _with_bullet(
    selection: Selection,
    profile: MasterProfile,
    ranking: Ranking,
    bullet_id: str,
    skills_for: Mapping[str, tuple[str, ...]],
) -> Selection | None:
    """``selection`` plus ``bullet_id`` (and its entry), in relevance order; ``None`` if its
    section is not selected."""
    owners = profile.bullet_owner_index()
    entries = profile.entry_index()
    entry_id = owners[bullet_id]
    kind, entry = entries[entry_id]
    order = _bullet_order(entry, ranking)
    sections: list[SelectedSection] = []
    placed = False
    for section in selection.sections:
        if section.kind != kind:
            sections.append(section)
            continue
        chosen = list(section.entries)
        found = next((e for e in chosen if e.entry_id == entry_id), None)
        if found is None:
            chosen.append(SelectedEntry(entry_id, (bullet_id,), skills_for.get(entry_id, ())))
            ranked = [
                e.id
                for e in _order_entries([entries[c.entry_id][1] for c in chosen], ranking.entries)
            ]
            chosen.sort(key=lambda c: ranked.index(c.entry_id))
        else:
            bullets = sorted([*found.bullet_ids, bullet_id], key=lambda b: order[b])
            chosen[chosen.index(found)] = SelectedEntry(entry_id, tuple(bullets), found.skills)
        sections.append(SelectedSection(kind, tuple(chosen)))
        placed = True
    if not placed:
        return None
    return Selection(
        tuple(sections),
        selection.include_summary,
        selection.reserved | {bullet_id, entry_id},
        selection.reserved_dropped,
    )


def _without_bullet(selection: Selection, bullet_id: str) -> Selection:
    sections = tuple(
        SelectedSection(
            s.kind,
            tuple(
                SelectedEntry(
                    e.entry_id, tuple(b for b in e.bullet_ids if b != bullet_id), e.skills
                )
                for e in s.entries
            ),
        )
        for s in selection.sections
    )
    return Selection(
        sections, selection.include_summary, selection.reserved, selection.reserved_dropped
    )


def _fit(
    profile: MasterProfile,
    selection: Selection,
    ranking: Ranking,
    budget: PageBudget,
    slack: float,
) -> Selection:
    fitted = budget.fit(
        build_resume(profile, selection),
        None,
        relevance=ranking.relevance(),
        slack=slack,
        protected=selection.reserved,
    )
    kept = selection_from_resume(fitted.resume)
    dropped = tuple(step.id for step in fitted.dropped if step.protected)
    return Selection(
        kept.sections,
        kept.include_summary,
        selection.reserved - frozenset(dropped),
        tuple(dict.fromkeys([*selection.reserved_dropped, *dropped])),
    )


def _repair(
    profile: MasterProfile,
    analysis: JDAnalysis,
    ranking: Ranking,
    budget: PageBudget,
    slack: float,
    selection: Selection,
    reservation: Reservation,
    skills_for: Mapping[str, tuple[str, ...]],
) -> Selection:
    """Close gaps the per-bullet reservation cannot see.

    Text evidence is BM25 similarity normalized over the bullets actually shown, so the
    relevance fill can push a reserved bullet just under a threshold. While the fitted
    selection misses a target, try every single step - add an unselected bullet (reserved
    from then on) or remove an unreserved one - refit, and keep the step that raises
    must-have, then nice-to-have, credit the most (adds before removals, then shorter /
    less relevant, then profile order). Stops when targets are met or no step helps.
    """
    texts = {b.id: b.text for _, _, b in profile.iter_bullets() if b.id}
    order = {bid: i for i, bid in enumerate(texts)}
    relevance = ranking.relevance()
    for _ in range(MAX_REPAIRS):
        must, nice, reached = _coverage_credit(
            build_resume(profile, selection), analysis, reservation.target
        )
        if reached:
            break
        shown = set(selection.bullet_ids())
        best: tuple[tuple[float, float, int, float, int], Selection] | None = None
        for bid in texts:
            if bid in shown:
                entry = next(
                    e for s in selection.sections for e in s.entries if bid in e.bullet_ids
                )
                if bid in selection.reserved or len(entry.bullet_ids) <= 1:
                    continue
                candidate: Selection | None = _without_bullet(selection, bid)
                tie: tuple[int, float] = (1, relevance.get(bid, 0.0))
            else:
                candidate = _with_bullet(selection, profile, ranking, bid, skills_for)
                tie = (0, float(wrapped_lines(texts[bid], BULLET_CHARS_PER_LINE)))
            if candidate is None:
                continue
            candidate = _fit(profile, candidate, ranking, budget, slack)
            c_must, c_nice, _ = _coverage_credit(
                build_resume(profile, candidate), analysis, reservation.target
            )
            if (c_must, c_nice) <= (must, nice):
                continue
            key = (-c_must, -c_nice, *tie, order[bid])
            if best is None or key < best[0]:
                best = (key, candidate)
        if best is None:
            break
        selection = best[1]
    return selection


def select_content(
    profile: MasterProfile,
    analysis: JDAnalysis,
    ranking: Ranking,
    budget: PageBudget,
    *,
    vocab: SkillVocab | None = None,
    slack: float = SELECTION_SLACK,
) -> Selection:
    """Coverage-reserved content plus the most relevant rest that fits ``budget`` (by
    estimate, times ``slack``); reserved content is dropped only as a last resort."""
    vocab = vocab or SkillVocab.from_profile(profile)
    reservation = reserve_coverage(profile, analysis, ranking, vocab)
    full = _initial_selection(profile, analysis, ranking, vocab, reservation)
    fitted = _fit(profile, full, ranking, budget, slack)
    skills_for = {e.entry_id: e.skills for s in full.sections for e in s.entries}
    for kind in _BULLET_KINDS:
        for entry in _section_entries(profile, kind):
            if isinstance(entry, ProjectEntry) and entry.id not in skills_for:
                skills_for[entry.id] = tuple(
                    project_skills(entry, ranking.jd_skills, vocab, reservation.required_skills)
                )
    return _repair(profile, analysis, ranking, budget, slack, fitted, reservation, skills_for)
