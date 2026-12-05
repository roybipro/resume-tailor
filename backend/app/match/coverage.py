"""Deterministic, explainable JD coverage (FR-8).

Pure functions over ``(MasterProfile | TailoredResume, JDAnalysis)``; nothing here touches the
database or an LLM, so the same code scores the full profile, the original resume or a
tailored one.

Per requirement (must-have or nice-to-have):

* **Skill evidence.** The requirement's canonical skills are its ``skills`` plus vocabulary
  skills found in its text. A skill counts as present when a bullet is tagged with it or
  mentions it, or when the skills section or a project's technologies list it. A more specific
  skill that implies it (``scikit-learn`` -> ``Machine Learning``, see
  ``retrieval.IMPLIED_SKILLS``) counts as weaker, "implied" evidence.
* **Text evidence.** Each bullet is scored with BM25 (``retrieval.BM25``) against the
  requirement text and normalized to [0, 1] by the score of an ideal bullet containing every
  query term once (terms unseen in the resume count with the maximum IDF, so they cannot be
  ignored). A bullet also needs at least ``MIN_TEXT_TERMS`` distinct query terms.

Status:

* ``covered``: at least half of the requirement's skills are shown directly, or the best bullet
  reaches ``TEXT_COVERED`` similarity.
* ``partial``: some skills shown directly but fewer than half, skills only implied by a more
  specific skill, or the best bullet reaches ``TEXT_PARTIAL``.
* ``missing``: otherwise.

``match_score = 100 * sum(w * s) / sum(w)`` with ``w`` = 2 (must-have) or 1 (nice-to-have)
and ``s`` = 1 (covered), 0.5 (partial), 0 (missing). Keyword coverage is the percentage of
JD keywords present as a skill or as terms of a bullet.
"""

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from app.grounding.facts import extract_skills
from app.grounding.skills_vocab import SkillVocab
from app.schemas.jd import JDAnalysis, Requirement
from app.schemas.match import (
    CoverageStatus,
    Gap,
    MatchReport,
    MatchSource,
    Priority,
    RequirementCoverage,
    SupportingBullet,
)
from app.schemas.profile import MasterProfile
from app.schemas.tailored import TailoredResume
from app.tailor.retrieval import BM25, canonical_skills, implied_skills, tokenize

WEIGHT_MUST = 2.0
WEIGHT_NICE = 1.0
STATUS_CREDIT: dict[CoverageStatus, float] = {"covered": 1.0, "partial": 0.5, "missing": 0.0}

TEXT_COVERED = 0.5
"""Normalized BM25 similarity at which text alone counts as covered."""
TEXT_PARTIAL = 0.3
"""Similarity at which text alone counts as partial; also the floor for a supporting bullet."""
MIN_TEXT_TERMS = 2
"""Distinct requirement terms a bullet must contain to count as a text match."""
MAX_SUPPORTING = 3


@dataclass(frozen=True)
class SourceBullet:
    bullet_id: str
    entry_id: str
    text: str
    skills: tuple[str, ...]
    """Tagged skills (any spelling); mentions in ``text`` are found with the vocabulary."""


@dataclass(frozen=True)
class CoverageSource:
    """What a resume claims: its bullets plus skills listed outside bullets."""

    bullets: list[SourceBullet]
    listed_skills: list[tuple[str, str]] = field(default_factory=list)
    """``(skill, label)`` from the skills section and project technologies."""


def source_from_profile(profile: MasterProfile) -> CoverageSource:
    bullets = [
        SourceBullet(b.id, e.id, b.text, tuple(b.skills))
        for _, e, b in profile.iter_bullets()
        if b.id and e.id
    ]
    listed: list[tuple[str, str]] = []
    for group in profile.skills:
        listed.extend((item, f"Skills: {item}") for item in group.items)
    for proj in profile.projects:
        listed.extend(
            (tech, f"Project {proj.name or proj.id}: {tech}") for tech in proj.technologies
        )
    return CoverageSource(bullets, listed)


def source_from_tailored(resume: TailoredResume) -> CoverageSource:
    bullets: list[SourceBullet] = []
    listed: list[tuple[str, str]] = []
    for _, entry, bullet in resume.iter_bullets():
        bullets.append(
            SourceBullet(bullet.source_bullet_id, entry.source_entry_id, bullet.text, ())
        )
    for section in resume.sections:
        for entry in section.entries:
            if section.kind == "skills":
                label = "Skills"
            elif section.kind == "projects":
                label = f"Project {entry.title}"
            else:
                continue
            listed.extend((skill, f"{label}: {skill}") for skill in entry.skills)
    return CoverageSource(bullets, listed)


def _canon(name: str, vocab: SkillVocab) -> str:
    return vocab.canonical(name) or " ".join(name.split())


def _requirement_skills(req: Requirement, vocab: SkillVocab) -> list[str]:
    out: list[str] = []
    for name in [*req.skills, *extract_skills(req.text, vocab)]:
        canonical = _canon(name, vocab)
        if canonical and canonical.casefold() not in {s.casefold() for s in out}:
            out.append(canonical)
    return out


def _idf_ceiling(bm25: BM25) -> float:
    n = len(bm25)
    return math.log(1.0 + (n + 0.5) / 0.5)


def _similarity(bm25: BM25, index: int, terms: Sequence[str], doc_terms: set[str]) -> float:
    """Normalized BM25 of document ``index`` against distinct query ``terms``, in [0, 1]."""
    if len(doc_terms.intersection(terms)) < MIN_TEXT_TERMS:
        return 0.0
    ceiling = _idf_ceiling(bm25)
    ideal = sum(bm25.idf(t) if bm25.idf(t) > 0 else ceiling for t in terms)
    if ideal <= 0:
        return 0.0
    return min(1.0, bm25.score(dict.fromkeys(terms, 1.0), index) / ideal)


def _status(
    skills: Sequence[str], direct: Sequence[str], implied: Sequence[str], similarity: float
) -> CoverageStatus:
    """Skills decide first (implied-only evidence is at most partial); text can only upgrade."""
    by_skill: CoverageStatus = "missing"
    if skills and direct:
        by_skill = "covered" if 2 * len(direct) >= len(skills) else "partial"
    elif implied:
        by_skill = "partial"
    by_text: CoverageStatus = "missing"
    if similarity >= TEXT_COVERED:
        by_text = "covered"
    elif similarity >= TEXT_PARTIAL:
        by_text = "partial"
    return max(by_skill, by_text, key=lambda s: STATUS_CREDIT[s])


def _score_requirements(
    source: CoverageSource, analysis: JDAnalysis, vocab: SkillVocab
) -> tuple[list[RequirementCoverage], set[str], list[set[str]]]:
    bullet_skills = [canonical_skills(b.skills, b.text, vocab) for b in source.bullets]
    bullet_terms = [set(tokenize(" ".join([b.text, *b.skills]))) for b in source.bullets]
    bm25 = BM25([tokenize(" ".join([b.text, *b.skills])) for b in source.bullets])

    listed: dict[str, str] = {}
    listed_names: dict[str, str] = {}
    for name, label in source.listed_skills:
        canonical = _canon(name, vocab)
        listed.setdefault(canonical.casefold(), label)
        listed_names.setdefault(canonical.casefold(), canonical)
    all_direct = {s for skills in bullet_skills for s in skills} | set(listed_names.values())
    claimed = {s.casefold() for s in all_direct}
    claimed.update(s.casefold() for s in implied_skills(sorted(all_direct)))

    results: list[RequirementCoverage] = []
    for priority, req in analysis.requirements():
        results.append(
            _cover(
                req,
                priority,
                source,
                vocab,
                bm25,
                bullet_skills,
                bullet_terms,
                listed,
                listed_names,
            )
        )
    return results, claimed, bullet_terms


@dataclass(frozen=True)
class Evidence:
    """What one piece of content (a bullet, or a list of skills) shows for one requirement."""

    direct: frozenset[str] = frozenset()
    """Requirement skills it shows directly."""
    implied: frozenset[str] = frozenset()
    """Requirement skills it only implies (via a more specific skill it shows)."""
    similarity: float = 0.0
    """Normalized BM25 similarity to the requirement text (bullets only)."""


def _skill_evidence(
    skills: Sequence[str], shown: Sequence[str], similarity: float = 0.0
) -> Evidence:
    """Evidence of content showing the canonical skills ``shown`` for requirement ``skills``."""
    direct_keys = {s.casefold() for s in shown}
    implied_keys = {s.casefold() for s in implied_skills(list(shown))}
    direct = frozenset(s for s in skills if s.casefold() in direct_keys)
    implied = frozenset(s for s in skills if s not in direct and s.casefold() in implied_keys)
    return Evidence(direct, implied, similarity)


def skill_list_evidence(
    req_skills: Sequence[str], names: Iterable[str], vocab: SkillVocab
) -> Evidence:
    """Evidence of a listed-skills block (skills section, project technologies)."""
    shown = list(dict.fromkeys(_canon(n, vocab) for n in names))
    return _skill_evidence(req_skills, shown)


def shown_skills(
    skills: Sequence[str], evidence: Iterable[Evidence]
) -> tuple[list[str], list[str]]:
    """``(matched, implied_only)``: requirement skills shown directly / only implied."""
    items = list(evidence)
    direct = set().union(*(e.direct for e in items))
    implied = set().union(*(e.implied for e in items)) - direct
    return [s for s in skills if s in direct], [s for s in skills if s in implied]


def evidence_status(skills: Sequence[str], evidence: Iterable[Evidence]) -> CoverageStatus:
    """Status of a requirement given every piece of content shown (see module doc)."""
    items = list(evidence)
    matched, implied_only = shown_skills(skills, items)
    best = max((e.similarity for e in items), default=0.0)
    return _status(skills, matched, implied_only, best)


@dataclass(frozen=True)
class RequirementEvidence:
    """Per-content evidence for one requirement: the decomposed form of its coverage status.

    ``status(bullets, extra)`` is the requirement's status when only the bullets at indexes
    ``bullets`` of the source are shown, plus ``extra`` evidence (e.g. listed skills).
    """

    requirement_id: str
    priority: Priority
    skills: tuple[str, ...]
    listed: Evidence
    bullets: tuple[Evidence, ...]

    def status(
        self, bullets: Iterable[int] | None = None, extra: Iterable[Evidence] = ()
    ) -> CoverageStatus:
        chosen = range(len(self.bullets)) if bullets is None else bullets
        return evidence_status(self.skills, [*extra, *(self.bullets[i] for i in chosen)])


def requirement_evidence(
    source: CoverageSource, analysis: JDAnalysis, vocab: SkillVocab
) -> list[RequirementEvidence]:
    """Per-bullet and listed-skill evidence for every requirement, scored as the source shows
    it (bullet similarities use BM25 statistics of the whole ``source``)."""
    bullet_skills = [canonical_skills(b.skills, b.text, vocab) for b in source.bullets]
    bullet_terms = [set(tokenize(" ".join([b.text, *b.skills]))) for b in source.bullets]
    bm25 = BM25([tokenize(" ".join([b.text, *b.skills])) for b in source.bullets])
    listed_names = [name for name, _ in source.listed_skills]
    out: list[RequirementEvidence] = []
    for priority, req in analysis.requirements():
        skills = _requirement_skills(req, vocab)
        terms = sorted(set(tokenize(req.text)))
        out.append(
            RequirementEvidence(
                requirement_id=req.id,
                priority=priority,
                skills=tuple(skills),
                listed=skill_list_evidence(skills, listed_names, vocab),
                bullets=tuple(
                    _skill_evidence(
                        skills,
                        bullet_skills[i],
                        _similarity(bm25, i, terms, bullet_terms[i]) if terms else 0.0,
                    )
                    for i in range(len(source.bullets))
                ),
            )
        )
    return out


def _cover(
    req: Requirement,
    priority: Priority,
    source: CoverageSource,
    vocab: SkillVocab,
    bm25: BM25,
    bullet_skills: list[list[str]],
    bullet_terms: list[set[str]],
    listed: dict[str, str],
    listed_names: dict[str, str],
) -> RequirementCoverage:
    skills = _requirement_skills(req, vocab)
    terms = sorted(set(tokenize(req.text)))
    sims = [
        _similarity(bm25, i, terms, bullet_terms[i]) if terms else 0.0
        for i in range(len(source.bullets))
    ]
    listed_ev = _skill_evidence(skills, list(listed_names.values()))
    bullet_evs = [_skill_evidence(skills, bullet_skills[i], sims[i]) for i in range(len(sims))]

    sources: list[str] = []
    # Per bullet: (rank, skill, reason); direct mentions (rank 0) beat implied ones (rank 1).
    hits: dict[int, list[tuple[int, str, str]]] = {}
    for skill in skills:
        key = skill.casefold()
        if skill in listed_ev.direct:
            sources.append(listed[key])
        elif skill in listed_ev.implied:
            sources.append(f"Skills list implies {skill}")
        for i, ev in enumerate(bullet_evs):
            if skill in ev.direct:
                hits.setdefault(i, []).append((0, skill, f"skill: {skill}"))
            elif skill in ev.implied:
                direct = bullet_skills[i]
                via = next(d for d in direct if key in {x.casefold() for x in implied_skills([d])})
                hits.setdefault(i, []).append((1, skill, f"skill: {skill} (implied by {via})"))
    evidence = [listed_ev, *bullet_evs]
    matched, implied_only = shown_skills(skills, evidence)
    best_similarity = max(sims, default=0.0)
    status = evidence_status(skills, evidence)

    ranked: list[tuple[int, int, float, int, str]] = []
    for i in range(len(source.bullets)):
        if i in hits:
            best = min(hits[i])
            ranked.append((0, best[0], -len(hits[i]) - sims[i], i, best[2]))
        elif sims[i] >= TEXT_PARTIAL:
            ranked.append((1, 0, -sims[i], i, "text match"))
    ranked.sort()
    supporting = [
        SupportingBullet(
            bullet_id=source.bullets[i].bullet_id,
            entry_id=source.bullets[i].entry_id,
            text=source.bullets[i].text,
            reason=reason,
        )
        for _, _, _, i, reason in ranked[:MAX_SUPPORTING]
    ]
    return RequirementCoverage(
        requirement_id=req.id,
        text=req.text,
        priority=priority,
        status=status,
        skills=skills,
        matched_skills=matched,
        implied_skills=implied_only,
        missing_skills=[s for s in skills if s not in matched and s not in implied_only],
        skill_sources=list(dict.fromkeys(sources)),
        text_similarity=round(best_similarity, 4),
        supporting=supporting,
    )


def _keyword_coverage(
    keywords: Iterable[str], claimed: set[str], bullet_terms: list[set[str]], vocab: SkillVocab
) -> tuple[list[str], list[str]]:
    covered: list[str] = []
    missing: list[str] = []
    for keyword in keywords:
        terms = set(tokenize(keyword))
        if _canon(keyword, vocab).casefold() in claimed or (
            terms and any(terms <= doc for doc in bullet_terms)
        ):
            covered.append(keyword)
        else:
            missing.append(keyword)
    return covered, missing


def _build_report(
    source: CoverageSource, analysis: JDAnalysis, vocab: SkillVocab, report_source: MatchSource
) -> MatchReport:
    reqs, claimed, bullet_terms = _score_requirements(source, analysis, vocab)
    weights = [WEIGHT_MUST if r.priority == "must" else WEIGHT_NICE for r in reqs]
    total = sum(weights)
    earned = sum(w * STATUS_CREDIT[r.status] for w, r in zip(weights, reqs, strict=True))
    score = round(100.0 * earned / total, 1) if total else 0.0

    musts = [r for r in reqs if r.priority == "must"]
    must_cov = (
        round(100.0 * sum(STATUS_CREDIT[r.status] for r in musts) / len(musts), 1)
        if musts
        else None
    )
    kw_covered, kw_missing = _keyword_coverage(analysis.keywords, claimed, bullet_terms, vocab)
    kw_total = len(kw_covered) + len(kw_missing)
    keyword_cov = round(100.0 * len(kw_covered) / kw_total, 1) if kw_total else None

    missing = [r for r in reqs if r.status == "missing"]
    gaps = [
        Gap(
            requirement_id=r.requirement_id,
            text=r.text,
            priority=r.priority,
            missing_skills=r.missing_skills,
        )
        for r in [
            *(m for m in missing if m.priority == "must"),
            *(m for m in missing if m.priority == "nice"),
        ]
    ]
    return MatchReport(
        source=report_source,
        match_score=score,
        keyword_coverage=keyword_cov,
        keywords_covered=kw_covered,
        keywords_missing=kw_missing,
        must_have_coverage=must_cov,
        covered_count=sum(r.status == "covered" for r in reqs),
        partial_count=sum(r.status == "partial" for r in reqs),
        missing_count=len(missing),
        requirements=reqs,
        gaps=gaps,
    )


def score_profile(
    profile: MasterProfile, analysis: JDAnalysis, *, vocab: SkillVocab | None = None
) -> MatchReport:
    """Coverage of the whole master profile (or the original resume) against ``analysis``."""
    return _build_report(
        source_from_profile(profile),
        analysis,
        vocab or SkillVocab.from_profile(profile),
        "profile",
    )


def score_source(
    source: CoverageSource,
    analysis: JDAnalysis,
    vocab: SkillVocab,
    report_source: MatchSource = "tailored",
) -> MatchReport:
    """Coverage of an arbitrary :class:`CoverageSource` (used by the evaluation harness)."""
    return _build_report(source, analysis, vocab, report_source)


def tailored_vocab(source: CoverageSource) -> SkillVocab:
    """The vocabulary a tailored resume is scored with: built-in plus the skills it lists."""
    return SkillVocab.default().extend(name for name, _ in source.listed_skills)


def score_tailored(
    resume: TailoredResume, analysis: JDAnalysis, *, vocab: SkillVocab | None = None
) -> MatchReport:
    """Coverage of a tailored resume (the bullets and skills it actually shows)."""
    source = source_from_tailored(resume)
    base = vocab or tailored_vocab(source)
    return _build_report(source, analysis, base, "tailored")


__all__ = [
    "CoverageSource",
    "Evidence",
    "RequirementEvidence",
    "evidence_status",
    "requirement_evidence",
    "skill_list_evidence",
    "tailored_vocab",
    "SourceBullet",
    "score_profile",
    "score_source",
    "score_tailored",
    "source_from_profile",
    "source_from_tailored",
]
