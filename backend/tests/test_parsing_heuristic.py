import pytest

from app.parsing.extract import ExtractedDoc, ExtractedLine, extract_text
from app.parsing.heuristic import ParseResult, parse_resume
from app.schemas.profile import MasterProfile
from tests.conftest import FIXTURES

FIXTURE_NAMES = ["resume_sample.pdf", "resume_sample.docx"]


def _parse(name: str) -> ParseResult:
    doc = extract_text((FIXTURES / name).read_bytes(), name, None)
    return parse_resume(doc)


def _parse_text(text: str) -> ParseResult:
    lines = tuple(ExtractedLine(line) for line in text.strip().splitlines())
    return parse_resume(ExtractedDoc(kind="pdf", lines=lines))


@pytest.mark.parametrize("name", FIXTURE_NAMES)
def test_all_sections_are_parsed(name: str, sample_profile: MasterProfile) -> None:
    result = _parse(name)
    profile = result.profile
    assert result.warnings == []
    assert profile.basics.name == "Alex Rivera"
    assert profile.basics.email == "alex.rivera@example.com"
    assert profile.basics.phone == "555-0100"
    assert profile.basics.location == "Portland, OR"
    assert [(link.label, link.url) for link in profile.basics.links] == [
        (link.label, link.url) for link in sample_profile.basics.links
    ]
    assert profile.summary == sample_profile.summary
    assert len(profile.experience) == 2
    assert len(profile.projects) == 3
    assert len(profile.education) == 1
    assert len(profile.publications) == 1
    assert [(g.category, g.items) for g in profile.skills] == [
        (g.category, g.items) for g in sample_profile.skills
    ]


@pytest.mark.parametrize("name", FIXTURE_NAMES)
def test_entries_match_source_profile(name: str, sample_profile: MasterProfile) -> None:
    profile = _parse(name).profile
    for exp, want_exp in zip(profile.experience, sample_profile.experience, strict=True):
        assert (exp.company, exp.title, exp.location, exp.start, exp.end) == (
            want_exp.company,
            want_exp.title,
            want_exp.location,
            want_exp.start,
            want_exp.end,
        )
    for proj, want_proj in zip(profile.projects, sample_profile.projects, strict=True):
        assert (proj.name, proj.role, proj.url, proj.start, proj.end, proj.technologies) == (
            want_proj.name,
            want_proj.role,
            want_proj.url,
            want_proj.start,
            want_proj.end,
            want_proj.technologies,
        )
    edu, want_edu = profile.education[0], sample_profile.education[0]
    assert (edu.institution, edu.degree, edu.field, edu.gpa, edu.start, edu.end) == (
        want_edu.institution,
        want_edu.degree,
        want_edu.field,
        want_edu.gpa,
        want_edu.start,
        want_edu.end,
    )
    pub, want_pub = profile.publications[0], sample_profile.publications[0]
    assert (pub.title, pub.authors, pub.venue, pub.year) == (
        want_pub.title,
        want_pub.authors,
        want_pub.venue,
        want_pub.year,
    )


@pytest.mark.parametrize("name", FIXTURE_NAMES)
def test_bullets_match_source_and_are_tagged(name: str, sample_profile: MasterProfile) -> None:
    profile = _parse(name).profile
    got = [(b.text, b.skills, [m.raw for m in b.metrics]) for _, _, b in profile.iter_bullets()]
    want = [
        (b.text, b.skills, [m.raw for m in b.metrics]) for _, _, b in sample_profile.iter_bullets()
    ]
    assert len(got) == len(want) == 13
    for (text, skills, metrics), (want_text, want_skills, want_metrics) in zip(
        got, want, strict=True
    ):
        assert text == want_text
        assert set(skills) == set(want_skills)
        assert metrics == want_metrics
    for _, _, bullet in profile.iter_bullets():
        assert bullet.id
        assert bullet.confidence >= 0.75 and not bullet.needs_review
    percent = [m for _, _, b in profile.iter_bullets() for m in b.metrics if m.unit == "%"]
    assert {m.raw for m in percent} >= {"40%", "52%", "85%"}


@pytest.mark.parametrize("name", FIXTURE_NAMES)
def test_ids_are_complete_unique_and_deterministic(name: str) -> None:
    first, second = _parse(name).profile, _parse(name).profile
    assert first.missing_ids() == []
    assert first == second
    ids = [e.id for _, e in first.iter_entries()] + [b.id for _, _, b in first.iter_bullets()]
    assert len(ids) == len(set(ids)) > 20


def test_pdf_and_docx_agree() -> None:
    assert _parse("resume_sample.pdf").profile == _parse("resume_sample.docx").profile


def test_output_round_trips_through_json() -> None:
    profile = _parse("resume_sample.pdf").profile
    assert MasterProfile.model_validate(profile.model_dump(mode="json")) == profile


def test_missing_sections_give_warnings_not_errors() -> None:
    result = _parse_text(
        """
Pat Example
pat@example.com
EXPERIENCE
Acme | Software Engineer | Jan 2022 - Present
- Built things that scaled to 10k users
"""
    )
    assert len(result.profile.experience) == 1
    assert result.profile.projects == [] and result.profile.education == []
    for section in ("summary", "projects", "skills", "education", "publications"):
        assert f"No {section} section found." in result.warnings


def test_unstructured_text_falls_back_to_manual_entry() -> None:
    result = _parse_text("hello\nthis is not a resume")
    assert result.profile.experience == []
    assert any("manually" in w for w in result.warnings)


def test_garbage_does_not_crash() -> None:
    noise = "\n".join(
        ["- " + "x" * 3000, "Jan 2020 - Present", "•", "|||", "EDUCATION", "2020 - 2021"]
    )
    assert isinstance(_parse_text(noise).profile, MasterProfile)


def test_wrapped_bullets_hyphenation_and_tech_list() -> None:
    result = _parse_text(
        """
PROJECTS
Cool Tool | Python, Redis    2023 - 2024
* Rewrote the scheduler to be cross-
encoder aware and cut queue time
by 30%
* Second bullet that is long enough to count here
"""
    )
    project = result.profile.projects[0]
    assert project.technologies == ["Python", "Redis"]
    assert project.bullets[0].text == (
        "Rewrote the scheduler to be cross-encoder aware and cut queue time by 30%"
    )
    assert len(project.bullets) == 2


def test_two_line_heading_contact_details_and_unknown_sections() -> None:
    result = _parse_text(
        """
JANE DOE
jane@example.com | (555) 010-1234 | Austin, TX | linkedin.com/in/janedoe
WORK EXPERIENCE
Acme Corp, Austin, TX
Senior Software Engineer    2021 - Present
- Led migration to Kubernetes, cutting deploy time 60%
Globex
Data Analyst   Jan 2019 - Dec 2020
- Built dashboards in Tableau for 40 teams
AWARDS
Won a hackathon
"""
    )
    profile = result.profile
    assert profile.basics.phone == "(555) 010-1234"
    assert [(link.label, link.url) for link in profile.basics.links] == [
        ("LinkedIn", "https://linkedin.com/in/janedoe")
    ]
    assert [(e.company, e.title, e.start, e.end) for e in profile.experience] == [
        ("Acme Corp", "Senior Software Engineer", "2021", "Present"),
        ("Globex", "Data Analyst", "Jan 2019", "Dec 2020"),
    ]
    assert "Ignored unrecognised section 'AWARDS'." in result.warnings
    assert profile.experience[1].bullets[0].skills == ["Tableau"]


def test_low_confidence_when_dates_or_company_missing() -> None:
    result = _parse_text("EXPERIENCE\nWorked on stuff\n- Short one")
    entry = result.profile.experience[0]
    assert entry.needs_review
    bullet = entry.bullets[0]
    assert bullet.confidence < 0.5 and bullet.needs_review
    assert any("low parsing confidence" in w for w in result.warnings)


def test_guessed_section_lowers_confidence() -> None:
    body = "- Built a data pipeline that processed 2M rows nightly with Airflow"
    plain = _parse_text(f"EXPERIENCE\nAcme | Engineer | 2022 - 2023\n{body}")
    guessed = _parse_text(f"RESEARCH EXPERIENCE\nAcme | Engineer | 2022 - 2023\n{body}")
    assert (
        guessed.profile.experience[0].bullets[0].confidence
        < plain.profile.experience[0].bullets[0].confidence
    )


def test_skills_wrapped_lists_and_uncategorised_lines() -> None:
    wrapped = _parse_text("SKILLS\nLanguages: Python, Go,\nRust (systems, embedded)")
    assert wrapped.profile.skills[0].items == ["Python", "Go", "Rust (systems, embedded)"]
    plain = _parse_text("SKILLS\nPython, SQL, Docker")
    group = plain.profile.skills[0]
    assert (group.category, group.items, group.needs_review) == (
        "Skills",
        ["Python", "SQL", "Docker"],
        True,
    )


def test_quoted_publication_format() -> None:
    result = _parse_text(
        """
PUBLICATIONS
A. Rivera and J. Lee. "Fast Reranking at Scale." Example Conference on Search, 2024.
"""
    )
    pub = result.profile.publications[0]
    assert pub.title == "Fast Reranking at Scale"
    assert pub.authors == ["A. Rivera", "J. Lee"]
    assert pub.year == "2024"
    assert pub.venue == "Example Conference on Search"
