"""The eval's generic one-page original resume and the tag-aware coverage measurement."""

import json
import shutil

import pytest

from app.eval import measure
from app.eval.original import (
    ORIGINAL_EDUCATION_BULLETS,
    ORIGINAL_EXPERIENCE,
    ORIGINAL_EXPERIENCE_BULLETS,
    ORIGINAL_PROJECT_BULLETS,
    ORIGINAL_PROJECTS,
    cap_skills,
    describe,
    fixed_count_original,
    generic_one_page,
)
from app.eval.unchanged import resume_from_profile
from app.grounding.ids import assign_missing_ids
from app.jd.heuristic import analyze_heuristic
from app.schemas.jd import JDAnalysis, Requirement
from app.schemas.profile import MasterProfile
from app.schemas.tailored import TailoredBullet, TailoredResume
from app.tailor.selection import MAX_SKILL_ITEMS
from tests.conftest import FIXTURES

_HAS_TYPST = shutil.which("typst") is not None

PERSONAS = ("student", "switcher", "researcher")
PERSONA_DIR = FIXTURES.parents[2] / "eval" / "profiles"


@pytest.fixture(scope="module")
def master() -> MasterProfile:
    data = json.loads((FIXTURES / "profile_large.json").read_text("utf-8"))
    return assign_missing_ids(MasterProfile.model_validate(data))


def _persona(name: str) -> MasterProfile:
    data = json.loads((PERSONA_DIR / f"{name}.json").read_text("utf-8"))
    return assign_missing_ids(MasterProfile.model_validate(data))


# ---- original resume -------------------------------------------------------------------------


@pytest.mark.skipif(not _HAS_TYPST, reason="the typst CLI is not on PATH")
def test_original_is_a_verbatim_subset_of_the_master(master: MasterProfile) -> None:
    _assert_verbatim_subset(master, generic_one_page(master))


@pytest.mark.skipif(not _HAS_TYPST, reason="the typst CLI is not on PATH")
@pytest.mark.parametrize("persona", PERSONAS)
def test_persona_original_is_a_strict_verbatim_subset(persona: str) -> None:
    master = _persona(persona)
    original = generic_one_page(master)
    _assert_verbatim_subset(master, original)
    # Strict: the master profile holds bullets the original leaves out (US-3 superset).
    assert len(list(original.iter_bullets())) < len(list(master.iter_bullets()))
    assert generic_one_page(master) == original  # deterministic, no JD input


def _assert_verbatim_subset(master: MasterProfile, original: MasterProfile) -> None:
    master_bullets = master.bullet_index()
    owners = master.bullet_owner_index()
    original_owners = original.bullet_owner_index()
    bullets = list(original.iter_bullets())
    assert bullets
    for _, entry, bullet in bullets:
        assert bullet.id in master_bullets, bullet.id
        source = master_bullets[bullet.id]
        assert bullet.text == source.text  # every bullet's text exists in the master
        assert bullet.skills == source.skills
        assert original_owners[bullet.id] == owners[bullet.id] == entry.id
    for kind in ("experience", "projects", "education", "publications", "skills"):
        master_entries = {e.id: e for e in getattr(master, kind)}
        for entry in getattr(original, kind):
            source = master_entries[entry.id]
            other = {"bullets"} if hasattr(entry, "bullets") else {"items"}
            assert entry.model_dump(exclude=other) == source.model_dump(exclude=other)
            if kind == "skills":  # capped: a prefix of the group's items, in profile order
                assert entry.items == source.items[: len(entry.items)]
    assert sum(len(g.items) for g in original.skills) <= MAX_SKILL_ITEMS
    assert original.basics == master.basics
    assert original.summary is None


def test_original_selection_rules_are_fixed_and_jd_independent(master: MasterProfile) -> None:
    original = generic_one_page(master)
    assert generic_one_page(master) == original  # deterministic
    assert [e.id for e in original.experience] == [
        "exp_northwind",  # Jun 2024 - Present
        "exp_cascadia_lab",  # Jan - May 2024
        "exp_bluefin",  # May - Aug 2023
    ]
    assert len(original.experience) == ORIGINAL_EXPERIENCE
    for entry in original.experience:
        source = next(e for e in master.experience if e.id == entry.id)
        assert entry.bullets == source.bullets[:ORIGINAL_EXPERIENCE_BULLETS]
    assert [p.id for p in original.projects] == ["proj_infra", "proj_scholar"]
    assert len(original.projects) == ORIGINAL_PROJECTS
    assert all(len(p.bullets) == ORIGINAL_PROJECT_BULLETS for p in original.projects)
    assert all(len(e.bullets) <= ORIGINAL_EDUCATION_BULLETS for e in original.education)
    assert original.skills == master.skills
    assert original.publications == master.publications
    assert "14 bullets in total, 26 listed skills" in describe(original)


@pytest.mark.skipif(shutil.which("typst") is None, reason="the typst CLI is not on PATH")
@pytest.mark.parametrize("template", ["classic", "modern", "compact"])
def test_original_fits_one_page(master: MasterProfile, template: str) -> None:
    from app.render.typst import count_pages, render_pdf

    resume = resume_from_profile(generic_one_page(master))
    assert count_pages(render_pdf(resume, template=template)) == 1


@pytest.mark.skipif(not _HAS_TYPST, reason="the typst CLI is not on PATH")
@pytest.mark.parametrize("persona", PERSONAS)
def test_persona_original_fits_one_page_in_the_default_template(persona: str) -> None:
    from app.render.typst import count_pages, render_pdf

    resume = resume_from_profile(generic_one_page(_persona(persona)))
    assert count_pages(render_pdf(resume, template="classic")) == 1


@pytest.mark.skipif(not _HAS_TYPST, reason="the typst CLI is not on PATH")
@pytest.mark.parametrize("persona", PERSONAS)
def test_fit_step_only_trims_the_fixed_count_original(persona: str) -> None:
    master = _persona(persona)
    fixed = fixed_count_original(master)
    fitted = generic_one_page(master)
    fixed_ids = {b.id for _, _, b in fixed.iter_bullets()}
    assert {b.id for _, _, b in fitted.iter_bullets()} <= fixed_ids
    assert fitted.education == fixed.education  # never trimmed
    assert {e.id for e in fitted.experience} == {e.id for e in fixed.experience}
    assert all(e.bullets for e in [*fitted.experience, *fitted.projects])


# ---- fit-to-one-page rules (page count injected, no rendering) --------------------------------


def _bullets(profile: MasterProfile) -> dict[str, int]:
    return {e.id: len(e.bullets) for e in [*profile.experience, *profile.projects]}


def test_fit_trims_oldest_project_bullets_first_then_experience(master: MasterProfile) -> None:
    fixed = fixed_count_original(master)
    total = sum(_bullets(fixed).values())

    def pages_until(n_bullets: int):  # type: ignore[no-untyped-def]
        return lambda p: 2 if sum(_bullets(p).values()) > n_bullets else 1

    # One trim: the last bullet of the oldest project (proj_scholar is older than proj_infra).
    one = generic_one_page(master, pages=pages_until(total - 1))
    assert _bullets(one)["proj_scholar"] == ORIGINAL_PROJECT_BULLETS - 1
    assert _bullets(one)["proj_infra"] == ORIGINAL_PROJECT_BULLETS
    one_bullets = [
        b.id for b in one.projects[[p.id for p in one.projects].index("proj_scholar")].bullets
    ]
    source = next(p for p in fixed.projects if p.id == "proj_scholar")
    assert one_bullets == [b.id for b in source.bullets[:-1]]  # the last bullet goes
    # Projects go down to one bullet each before any experience bullet is dropped.
    three = generic_one_page(master, pages=pages_until(total - 3))
    counts = _bullets(three)
    assert counts["proj_scholar"] == counts["proj_infra"] == 1
    assert counts["exp_bluefin"] == ORIGINAL_EXPERIENCE_BULLETS - 1  # oldest experience
    assert counts["exp_northwind"] == ORIGINAL_EXPERIENCE_BULLETS


def test_fit_caps_skills_and_publications_and_raises_when_it_cannot_fit(
    master: MasterProfile,
) -> None:
    groups = cap_skills(master.skills, cap=7)
    assert sum(len(g.items) for g in groups) == 7
    assert [i for g in groups for i in g.items] == [i for g in master.skills for i in g.items][:7]
    researcher = _persona("researcher")
    assert len(researcher.publications) > 2
    fitted = generic_one_page(researcher, pages=lambda p: 1)
    kept = [p.id for p in fitted.publications]
    newest = sorted(researcher.publications, key=lambda p: -int(p.year or 0))[:2]
    assert sorted(kept) == sorted(p.id for p in newest)
    with pytest.raises(ValueError, match="one page"):
        generic_one_page(master, pages=lambda p: 2)


# ---- measurement -----------------------------------------------------------------------------


def _analysis(*requirements: Requirement) -> JDAnalysis:
    return JDAnalysis(title="Engineer", must_haves=list(requirements), keywords=[])


def _resume(master: MasterProfile, *bullet_ids: str) -> TailoredResume:
    """The master shown unchanged, keeping only ``bullet_ids`` (no skills section)."""
    full = resume_from_profile(master)
    sections = []
    for section in full.sections:
        if section.kind == "skills":
            continue
        entries = []
        for entry in section.entries:
            kept = [b for b in entry.bullets if b.source_bullet_id in bullet_ids]
            if kept:
                entries.append(entry.model_copy(update={"bullets": kept, "skills": []}))
        if entries:
            sections.append(section.model_copy(update={"entries": entries}))
    return full.model_copy(update={"sections": sections, "summary": None})


MLOPS = Requirement(id="m1", text="Experience with MLOps", skills=["MLOps"])


def test_tag_of_a_present_bullet_counts(master: MasterProfile) -> None:
    # b_nw_monitor is tagged MLOps but its text does not say "MLOps".
    bullet = master.bullet_index()["b_nw_monitor"]
    assert "MLOps" in bullet.skills and "mlops" not in bullet.text.casefold()
    resume = _resume(master, "b_nw_monitor")
    analysis = _analysis(MLOPS)
    assert measure.must_have_coverage(resume, analysis, master) == 100.0
    assert measure.must_have_coverage(resume, analysis, master, tags=False) == 0.0


def test_tag_of_an_absent_bullet_does_not_count(master: MasterProfile) -> None:
    resume = _resume(master, "b_nw_latency")  # tagged Redis, FastAPI only
    assert measure.must_have_coverage(resume, _analysis(MLOPS), master) == 0.0
    source = measure.tagged_source(resume, master)
    assert [b.skills for b in source.bullets] == [("Redis", "FastAPI")]


def test_tags_follow_the_cited_source_bullet_and_unknown_ids_get_none(
    master: MasterProfile,
) -> None:
    resume = _resume(master, "b_nw_monitor")
    entry = resume.sections[0].entries[0]
    rewritten = TailoredBullet(
        source_bullet_id="b_nw_monitor",
        text="Added drift monitoring for production models",
        original_text=entry.bullets[0].text,
        status="rephrased",
    )
    unknown = TailoredBullet(
        source_bullet_id="b_not_in_profile",
        text="Ran MLOps reviews",
        original_text="Ran MLOps reviews",
    )
    entry = entry.model_copy(update={"bullets": [rewritten, unknown]})
    section = resume.sections[0].model_copy(update={"entries": [entry]})
    resume = resume.model_copy(update={"sections": [section]})
    source = measure.tagged_source(resume, master)
    assert source.bullets[0].skills == tuple(master.bullet_index()["b_nw_monitor"].skills)
    assert source.bullets[1].skills == ()


def test_same_scorer_orders_original_below_master(master: MasterProfile) -> None:
    analysis = analyze_heuristic((FIXTURES / "jds" / "devops_engineer.txt").read_text("utf-8"))
    original = measure.must_have_coverage(
        resume_from_profile(generic_one_page(master)), analysis, master
    )
    ceiling = measure.must_have_coverage(resume_from_profile(master), analysis, master)
    assert original is not None and ceiling is not None
    assert original <= ceiling
    report = measure.measure_report(resume_from_profile(master), analysis, master)
    assert measure.uncovered_must_haves(report) == [
        r.text for r in report.requirements if r.priority == "must" and r.status != "covered"
    ]


def test_describe_uses_singular_for_one_bullet(master: MasterProfile) -> None:
    text = describe(generic_one_page(master))
    assert "(1 bullets)" not in text
    one = generic_one_page(master)
    one = one.model_copy(
        update={
            "projects": [
                one.projects[0].model_copy(update={"bullets": one.projects[0].bullets[:1]})
            ]
        }
    )
    assert f"project {one.projects[0].name} (1 bullet)" in describe(one)


def test_bullets_only_drops_listed_skills_and_unresolved_ids_are_reported(
    master: MasterProfile,
) -> None:
    resume = resume_from_profile(generic_one_page(master))
    stripped = measure.bullets_only(resume)
    assert all(s.kind != "skills" for s in stripped.sections)
    assert all(not e.skills for s in stripped.sections for e in s.entries)
    assert [b.source_bullet_id for _, _, b in stripped.iter_bullets()] == [
        b.source_bullet_id for _, _, b in resume.iter_bullets()
    ]
    assert measure.unresolved_sources(resume, master) == []
    entry = resume.sections[0].entries[0]
    ghost = TailoredBullet(
        source_bullet_id="b_ghost", text="Did things", original_text="Did things"
    )
    entry = entry.model_copy(update={"bullets": [*entry.bullets, ghost]})
    section = resume.sections[0].model_copy(update={"entries": [entry]})
    resume = resume.model_copy(update={"sections": [section]})
    assert measure.unresolved_sources(resume, master) == ["b_ghost"]
