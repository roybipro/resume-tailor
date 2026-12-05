from app.core.telemetry import InMemoryRunRecorder
from app.llm.fake import FakeProvider
from app.match.coverage import score_profile, score_tailored
from app.schemas.jd import JDAnalysis, Requirement
from app.schemas.match import RequirementCoverage
from app.schemas.profile import MasterProfile
from app.schemas.tailored import TailoredResume
from app.tailor.budget import PageBudget
from app.tailor.engine import tailor_resume
from tests.test_tailor_retrieval import analysis_for


def req(rid: str, text: str, *skills: str) -> Requirement:
    return Requirement(id=rid, text=text, skills=list(skills))


def by_text(report_reqs: list[RequirementCoverage], fragment: str) -> RequirementCoverage:
    return next(r for r in report_reqs if fragment in r.text)


def test_ml_intern_must_haves_are_covered_with_real_bullets(sample_profile: MasterProfile) -> None:
    report = score_profile(sample_profile, analysis_for("ml_engineer_intern.txt"))
    bullet_ids = sample_profile.bullet_index()
    owners = sample_profile.bullet_owner_index()

    python = by_text(report.requirements, "Python")
    assert python.status == "covered" and python.priority == "must"
    assert python.supporting and len(python.supporting) <= 3
    for item in python.supporting:
        assert item.bullet_id in bullet_ids
        assert owners[item.bullet_id] == item.entry_id
        assert item.text == bullet_ids[item.bullet_id].text
    assert python.supporting[0].reason == "skill: Python"

    torch = by_text(report.requirements, "PyTorch")
    assert torch.status == "covered"
    assert "PyTorch" in torch.matched_skills
    assert "TensorFlow" in torch.missing_skills
    assert torch.skill_sources == ["Skills: PyTorch"]  # listed in the skills section only
    assert report.covered_count + report.partial_count + report.missing_count == len(
        report.requirements
    )


def test_absent_skill_is_a_gap_and_must_haves_come_first(sample_profile: MasterProfile) -> None:
    analysis = JDAnalysis(
        title="Platform engineer",
        must_haves=[
            req("m1", "Experience with Python", "Python"),
            req("m2", "Hands-on Terraform for infrastructure", "Terraform"),
        ],
        nice_to_haves=[req("n1", "Familiarity with Kafka", "Apache Kafka")],
        keywords=["Python", "Terraform"],
    )
    report = score_profile(sample_profile, analysis)
    assert [(g.requirement_id, g.priority) for g in report.gaps] == [("m2", "must"), ("n1", "nice")]
    assert report.gaps[0].missing_skills == ["Terraform"]
    assert report.gaps[1].missing_skills == ["Apache Kafka"]
    assert report.keywords_covered == ["Python"] and report.keywords_missing == ["Terraform"]
    assert report.keyword_coverage == 50.0
    # (2*1 + 2*0 + 1*0) / 5
    assert report.match_score == 40.0
    assert report.must_have_coverage == 50.0


def test_partial_when_only_some_skills_present_and_implied_is_weaker(
    sample_profile: MasterProfile,
) -> None:
    analysis = JDAnalysis(
        must_haves=[
            req("m1", "Python, Rust, Ruby and Go", "Python", "Rust", "Ruby", "Go"),
            req("m2", "A background in the ML discipline", "Machine Learning"),
        ],
    )
    report = score_profile(sample_profile, analysis)
    assert by_text(report.requirements, "Rust").status == "partial"
    assert by_text(report.requirements, "Rust").missing_skills == ["Rust", "Ruby", "Go"]
    # Python covers 1 of 4 skills -> partial; Machine Learning is only implied -> partial.
    assert by_text(report.requirements, "ML disc").status == "partial"
    assert by_text(report.requirements, "ML disc").implied_skills == ["Machine Learning"]
    assert report.match_score == 50.0 and report.gaps == []


def test_score_formula_and_bounds(sample_profile: MasterProfile) -> None:
    covered = JDAnalysis(must_haves=[req("m1", "Python", "Python")])
    assert score_profile(sample_profile, covered).match_score == 100.0
    empty = JDAnalysis()
    report = score_profile(sample_profile, empty)
    assert report.match_score == 0.0 and report.keyword_coverage is None
    assert report.must_have_coverage is None and report.gaps == []
    for name in ("ml_engineer_intern.txt", "frontend_engineer_junior.txt", "injection.txt"):
        assert 0.0 <= score_profile(sample_profile, analysis_for(name)).match_score <= 100.0


def test_scoring_is_deterministic(sample_profile: MasterProfile) -> None:
    analysis = analysis_for("data_scientist.txt")
    first = score_profile(sample_profile, analysis)
    second = score_profile(sample_profile.model_copy(deep=True), analysis)
    assert first == second
    assert first.model_dump_json() == second.model_dump_json()


def test_text_match_without_skills(sample_profile: MasterProfile) -> None:
    analysis = JDAnalysis(
        must_haves=[
            req("m1", "Reduce API latency with caching and query optimization"),
            req("m2", "Underwater basket weaving certification"),
        ]
    )
    report = score_profile(sample_profile, analysis)
    first, second = report.requirements
    assert first.status in ("covered", "partial") and first.text_similarity > 0
    assert first.supporting and first.supporting[0].reason == "text match"
    assert second.status == "missing" and second.supporting == []


def tailored(profile: MasterProfile, analysis: JDAnalysis) -> TailoredResume:
    return tailor_resume(
        profile,
        analysis,
        provider=FakeProvider(),
        recorder=InMemoryRunRecorder(),
        budget=PageBudget(max_pages=1),
        profile_version_id="v1",
        job_id="j1",
    ).resume


def test_tailored_resume_is_scored_like_the_profile(sample_profile: MasterProfile) -> None:
    analysis = analysis_for("ml_engineer_intern.txt")
    resume = tailored(sample_profile, analysis)
    report = score_tailored(resume, analysis)
    full = score_profile(sample_profile, analysis)
    assert report.source == "tailored" and full.source == "profile"
    assert 0.0 <= report.match_score <= 100.0
    # A tailored resume only contains profile content, so it cannot beat the full profile.
    assert report.match_score <= full.match_score
    shown = {b.source_bullet_id for _, _, b in resume.iter_bullets()}
    for r in report.requirements:
        assert {s.bullet_id for s in r.supporting} <= shown
    assert by_text(report.requirements, "Python").status == "covered"


def test_skills_section_only_skill_implies_broader_skill(sample_profile: MasterProfile) -> None:
    analysis = JDAnalysis(must_haves=[req("m1", "Deep Learning background", "Deep Learning")])
    report = score_profile(sample_profile, analysis)
    item = report.requirements[0]
    # PyTorch is only in the skills section (canonical case) and implies Deep Learning.
    assert item.implied_skills == ["Deep Learning"] and item.matched_skills == []
    assert item.status == "partial"
    assert item.skill_sources == ["Skills list implies Deep Learning"]


def test_multiword_keyword_needs_all_terms_in_one_bullet(sample_profile: MasterProfile) -> None:
    analysis = JDAnalysis(must_haves=[req("m1", "Python")], keywords=["zzzq yyyx"])
    report = score_profile(sample_profile, analysis)
    assert report.keywords_missing == ["zzzq yyyx"]
    from app.grounding.skills_vocab import SkillVocab
    from app.match.coverage import _keyword_coverage

    covered, missing = _keyword_coverage(
        ["alpha beta"], set(), [{"alpha", "gamma"}, {"beta", "delta"}], SkillVocab.default()
    )
    assert covered == [] and missing == ["alpha beta"]
