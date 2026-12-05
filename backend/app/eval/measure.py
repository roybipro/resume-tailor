"""Must-have coverage as the evaluation measures it (measurement only; no effect on tailoring).

One scorer for the original resume, the tailored resume and the master profile, each given as
a :class:`TailoredResume` (the original and the master profile via
:func:`app.eval.unchanged.resume_from_profile`):

* evidence is what the resume shows - bullet text, the skills section and project
  technologies (:func:`app.match.coverage.source_from_tailored`) - **plus the skill tags of
  the profile bullets the resume's bullets cite**. A tag counts only when its bullet is in that
  resume: for a tailored resume, the source bullet of a bullet present in the output; for the
  original and the master profile, their own bullets. Tags of bullets left out never count.
* one vocabulary for all three: the built-in one extended with every skill the master profile
  names (skill groups, project technologies, bullet tags), so requirement skills are extracted
  the same way whichever resume is scored.

This changes nothing the user sees: tailored resumes still only state skills their bullet text
or the profile's skills section shows (the grounding policy); tags are evidence for the metric.
"""

from dataclasses import replace

from app.grounding.skills_vocab import SkillVocab
from app.match.coverage import CoverageSource, score_source, source_from_tailored
from app.schemas.jd import JDAnalysis
from app.schemas.match import MatchReport
from app.schemas.profile import MasterProfile
from app.schemas.tailored import TailoredResume


def tagged_source(resume: TailoredResume, profile: MasterProfile) -> CoverageSource:
    """``resume``'s evidence with each present bullet's profile tags (looked up in ``profile``
    by the bullet's ``source_bullet_id``) attached; unknown IDs get no tags."""
    tags = {b.id: tuple(b.skills) for _, _, b in profile.iter_bullets() if b.id}
    base = source_from_tailored(resume)
    bullets = [replace(b, skills=tags.get(b.bullet_id, ())) for b in base.bullets]
    return CoverageSource(bullets, list(base.listed_skills))


def bullets_only(resume: TailoredResume) -> TailoredResume:
    """``resume`` without listed skills: no skills section and no project technologies."""
    sections = [
        s.model_copy(update={"entries": [e.model_copy(update={"skills": []}) for e in s.entries]})
        for s in resume.sections
        if s.kind != "skills"
    ]
    return resume.model_copy(update={"sections": sections})


def unresolved_sources(resume: TailoredResume, master: MasterProfile) -> list[str]:
    """``source_bullet_id`` values of ``resume`` that name no bullet of ``master`` (their tags
    cannot be looked up)."""
    known = master.bullet_index()
    return [
        b.source_bullet_id for _, _, b in resume.iter_bullets() if b.source_bullet_id not in known
    ]


def measurement_vocab(master: MasterProfile) -> SkillVocab:
    """The vocabulary every resume of one evaluation is scored with."""
    return SkillVocab.from_profile(master)


def measure_report(
    resume: TailoredResume,
    analysis: JDAnalysis,
    master: MasterProfile,
    *,
    tags: bool = True,
) -> MatchReport:
    """The coverage report of ``resume``. ``tags=False`` scores bullet text and listed skills
    only, with the same vocabulary (an ablation)."""
    source = tagged_source(resume, master) if tags else source_from_tailored(resume)
    return score_source(source, analysis, measurement_vocab(master))


def must_have_coverage(
    resume: TailoredResume,
    analysis: JDAnalysis,
    master: MasterProfile,
    *,
    tags: bool = True,
) -> float | None:
    """Must-have coverage of ``resume`` (``None`` when the JD has no must-have)."""
    return measure_report(resume, analysis, master, tags=tags).must_have_coverage


def uncovered_must_haves(report: MatchReport) -> list[str]:
    """Texts of the must-haves ``report`` does not fully cover."""
    return [r.text for r in report.requirements if r.priority == "must" and r.status != "covered"]
