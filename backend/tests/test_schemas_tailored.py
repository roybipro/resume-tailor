import json
from typing import Any

import pytest
from pydantic import ValidationError

from app.schemas.jd import JDAnalysis
from app.schemas.profile import MasterProfile
from app.schemas.tailored import (
    LLMTailorOutput,
    TailoredBullet,
    TailoredEntry,
    TailoredResume,
    TailoredSection,
    TailoredSummary,
    check_citations,
    entry_display,
)


def _bullet(profile: MasterProfile, bullet_id: str, text: str | None = None) -> TailoredBullet:
    original = profile.bullet_index()[bullet_id].text
    if text is None:
        return TailoredBullet(source_bullet_id=bullet_id, text=original, original_text=original)
    return TailoredBullet(
        source_bullet_id=bullet_id, text=text, original_text=original, status="rephrased"
    )


def _entry(profile: MasterProfile, entry_id: str, **extra: Any) -> TailoredEntry:
    """A tailored entry whose display fields are copied from the profile, as the engine does."""
    display = entry_display(profile.entry_index()[entry_id][1])
    return TailoredEntry.model_validate({"source_entry_id": entry_id, **display, **extra})


def _valid(profile: MasterProfile) -> TailoredResume:
    return TailoredResume(
        profile_version_id="pv_1",
        job_id="job_1",
        basics=profile.basics.model_copy(deep=True),
        summary=TailoredSummary(text="ML engineer.", source_ids=["summary", "b_nw_etl"]),
        sections=[
            TailoredSection(
                kind="experience",
                title="Experience",
                entries=[
                    _entry(
                        profile,
                        "exp_northwind",
                        bullets=[
                            _bullet(profile, "b_nw_etl", "Built a Python/Airflow ETL pipeline "),
                            _bullet(profile, "b_nw_latency"),
                        ],
                    )
                ],
            ),
            TailoredSection(
                kind="projects",
                title="Projects",
                entries=[
                    _entry(
                        profile,
                        "proj_scholar",
                        skills=["Python", "pgvector"],
                        bullets=[_bullet(profile, "b_sc_rag")],
                    )
                ],
            ),
            TailoredSection(
                kind="skills",
                title="Skills",
                entries=[_entry(profile, "skg_ml", skills=["pytorch", "RAG"])],
            ),
        ],
    )


def test_valid_tailored_has_no_problems(sample_profile: MasterProfile) -> None:
    tailored = _valid(sample_profile)
    assert check_citations(tailored, sample_profile) == []
    assert len(tailored.iter_bullets()) == 3
    again = TailoredResume.model_validate_json(tailored.model_dump_json())
    assert again == tailored


def test_unknown_bullet_and_entry(sample_profile: MasterProfile) -> None:
    tailored = _valid(sample_profile)
    tailored.sections[0].entries[0].bullets[0].source_bullet_id = "b_invented"
    tailored.sections[1].entries[0].source_entry_id = "proj_invented"
    problems = check_citations(tailored, sample_profile)
    assert any("unknown source_bullet_id 'b_invented'" in p for p in problems)
    assert any("unknown source_entry_id 'proj_invented'" in p for p in problems)


def test_bullet_under_wrong_entry(sample_profile: MasterProfile) -> None:
    tailored = _valid(sample_profile)
    tailored.sections[0].entries[0].bullets.append(_bullet(sample_profile, "b_bf_api"))
    (problem,) = check_citations(tailored, sample_profile)
    assert "'b_bf_api' belongs to entry 'exp_bluefin'" in problem


def test_entry_in_wrong_section(sample_profile: MasterProfile) -> None:
    tailored = _valid(sample_profile)
    tailored.sections[1].entries.append(TailoredEntry(source_entry_id="exp_bluefin", title="x"))
    (problem,) = check_citations(tailored, sample_profile)
    assert "belongs to section 'experience' but appears in section 'projects'" in problem


def test_skills_not_in_profile(sample_profile: MasterProfile) -> None:
    tailored = _valid(sample_profile)
    tailored.sections[2].entries[0].skills.append("Rust")
    tailored.sections[1].entries[0].skills.append("Haskell")
    problems = check_citations(tailored, sample_profile)
    assert sorted(p.split("'")[1] for p in problems) == ["Haskell", "Rust"]


def test_skills_must_come_from_the_cited_entry(sample_profile: MasterProfile) -> None:
    tailored = _valid(sample_profile)
    # Both are real profile skills, but not of these entries (Redis is in skg_data and a
    # Northwind bullet; XGBoost is a proj_transit technology / skg_ml item).
    tailored.sections[2].entries[0].skills.append("Redis")
    tailored.sections[1].entries[0].skills.append("XGBoost")
    problems = check_citations(tailored, sample_profile)
    assert problems == [
        "skill 'XGBoost' in projects entry 'proj_scholar' is not one of that entry's own skills",
        "skill 'Redis' in skills entry 'skg_ml' is not one of that entry's own skills",
    ]


def test_skills_on_kinds_that_cannot_carry_them(sample_profile: MasterProfile) -> None:
    tailored = _valid(sample_profile)
    # Bypass the section validator, as a buggy engine could via model_construct.
    entry = tailored.sections[0].entries[0]
    object.__setattr__(entry, "skills", ["Python"])
    problems = check_citations(tailored, sample_profile)
    assert "experience entry 'exp_northwind' lists skills, but 'experience' entries cannot" in (
        problems
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("title", "Google"),
        ("subtitle", "Senior Staff Engineer"),
        ("location", "New York, NY"),
        ("start", "Jan 2020"),
        ("end", None),
        ("url", "https://evil.example"),
        ("details", "GPA: 4.0"),
    ],
)
def test_display_fields_must_match_profile(
    sample_profile: MasterProfile, field: str, value: str | None
) -> None:
    tailored = _valid(sample_profile)
    setattr(tailored.sections[0].entries[0], field, value)
    assert check_citations(tailored, sample_profile) == [
        f"experience entry 'exp_northwind' field '{field}' does not match the profile"
    ]


def test_entry_display_mapping(sample_profile: MasterProfile) -> None:
    index = sample_profile.entry_index()
    assert entry_display(index["proj_scholar"][1]) == {
        "title": "Paper Q&A Assistant",
        "subtitle": "Creator",
        "location": None,
        "start": "Jan 2025",
        "end": "Mar 2025",
        "url": "https://github.com/alex-rivera-example/paper-qa",
        "details": None,
    }
    edu = entry_display(index["edu_cascadia"][1])
    assert (edu["subtitle"], edu["details"]) == ("B.S., Computer Science", "GPA: 3.8/4.0")
    pub = entry_display(index["pub_rerank"][1])
    assert (pub["subtitle"], pub["end"], pub["details"]) == (
        "Cascadia Undergraduate Research Symposium",
        "2025",
        "Alex Rivera, Jordan Lee",
    )
    assert entry_display(index["skg_ml"][1])["title"] == "Machine Learning"


def test_entry_display_fits_tailored_limits(sample_profile: MasterProfile) -> None:
    pub = sample_profile.publications[0]
    pub.authors = [f"Author Number {i:03d} With A Long Name" for i in range(100)]
    edu = sample_profile.education[0]
    edu.degree, edu.field = "D" * 200, "F" * 200
    for section in ("publications", "education"):
        entry = sample_profile.entry_index()[getattr(sample_profile, section)[0].id][1]
        display = entry_display(entry)
        TailoredEntry.model_validate({"source_entry_id": "x", **display})  # does not raise
    assert entry_display(pub)["details"].endswith("et al.")  # type: ignore[union-attr]


def test_all_sections_round_trip_through_entry_display(sample_profile: MasterProfile) -> None:
    sections = []
    for kind in ("experience", "projects", "skills", "education", "publications"):
        entries = [
            _entry(sample_profile, e.id) for s, e in sample_profile.iter_entries() if s == kind
        ]
        sections.append(TailoredSection(kind=kind, title=kind.title(), entries=entries))
    tailored = TailoredResume(basics=sample_profile.basics, sections=sections)
    assert check_citations(tailored, sample_profile) == []


# --- text grounding inside check_citations --------------------------------------------------


def test_rephrased_bullet_must_be_grounded(sample_profile: MasterProfile) -> None:
    tailored = _valid(sample_profile)
    bullet = tailored.sections[0].entries[0].bullets[0]  # b_nw_etl: Python, Airflow, 1.2M/day
    bullet.text = "Built a Spark ETL pipeline in Python processing 2M records per day since 2019"
    assert check_citations(tailored, sample_profile) == [
        "bullet 'b_nw_etl': number '2000000/d' is not in the source",
        "bullet 'b_nw_etl': number 'year:2019' is not in the source",
        "bullet 'b_nw_etl': skill 'Apache Spark' is not in the source",
        "bullet 'b_nw_etl': word 'since' is not in the source",
    ]


def test_rephrased_bullet_cannot_borrow_from_other_bullets(sample_profile: MasterProfile) -> None:
    tailored = _valid(sample_profile)
    bullet = tailored.sections[0].entries[0].bullets[0]
    # 40% and Redis are real, but belong to b_nw_latency, not to the cited b_nw_etl.
    bullet.text = "Built a Python ETL pipeline with Redis, cutting latency 40%"
    problems = check_citations(tailored, sample_profile)
    assert problems == [
        "bullet 'b_nw_etl': number '40%' is not in the source",
        "bullet 'b_nw_etl': skill 'Redis' is not in the source",
        "bullet 'b_nw_etl': word 'cutting' is not in the source",
        "bullet 'b_nw_etl': word 'latency' is not in the source",
    ]


def test_rephrased_bullet_with_equivalent_facts_is_ok(sample_profile: MasterProfile) -> None:
    tailored = _valid(sample_profile)
    tailored.sections[0].entries[0].bullets[
        0
    ].text = "Processed 1,200,000 records per day with an Apache Airflow and Python ETL pipeline"
    assert check_citations(tailored, sample_profile) == []


def test_rephrased_bullet_scope_inflation_rejected(sample_profile: MasterProfile) -> None:
    tailored = _valid(sample_profile)
    tailored.sections[0].entries[0].bullets[
        0
    ].text = "Led a team that built an ETL pipeline with Python and Apache Airflow"
    assert check_citations(tailored, sample_profile) == [
        "bullet 'b_nw_etl': scope word 'Led' is not in the source",
        "bullet 'b_nw_etl': scope word 'team' is not in the source",
    ]


def test_summary_must_be_grounded_in_cited_sources(sample_profile: MasterProfile) -> None:
    tailored = _valid(sample_profile)
    assert tailored.summary is not None
    tailored.summary.text = (
        "Cut monthly AWS spend by $18K with Docker and Kubernetes. "
        "Built an ETL pipeline that processes 1.2M records per day."
    )
    tailored.summary.source_ids = ["summary", "b_nw_etl"]
    problems = check_citations(tailored, sample_profile)
    assert problems[:4] == [
        "summary: number '$18000' is not in the source",
        "summary: skill 'AWS' is not in the source",
        "summary: skill 'Docker' is not in the source",
        "summary: skill 'Kubernetes' is not in the source",
    ]
    assert len(problems) == 5 and problems[4].startswith("summary: sentence 'Cut monthly AWS")
    tailored.summary.source_ids = ["summary", "b_nw_etl", "b_nw_cost"]
    assert check_citations(tailored, sample_profile) == []


def test_summary_cannot_combine_sources_in_one_sentence(sample_profile: MasterProfile) -> None:
    tailored = _valid(sample_profile)
    assert tailored.summary is not None
    # Every fact is real and cited, but one sentence fuses two bullets into a new claim.
    tailored.summary.text = "ML engineer who cut AWS costs by $18K and processes 1.2M records daily"
    tailored.summary.source_ids = ["summary", "b_nw_etl", "b_nw_cost"]
    [problem] = check_citations(tailored, sample_profile)
    assert problem.startswith("summary: sentence 'ML engineer who cut AWS")


def test_summary_equal_to_profile_summary_always_passes(sample_profile: MasterProfile) -> None:
    tailored = _valid(sample_profile)
    assert tailored.summary is not None and sample_profile.summary
    tailored.summary.text = "  " + sample_profile.summary.replace(" ", "  ")
    tailored.summary.source_ids = ["b_nw_etl"]
    assert check_citations(tailored, sample_profile) == []


@pytest.mark.parametrize(
    "text",
    [
        "Engineer who led a team at Google building production systems.",
        "Senior architect who owned the entire platform and mentored many engineers.",
    ],
)
def test_invented_summary_rejected(sample_profile: MasterProfile, text: str) -> None:
    tailored = _valid(sample_profile)
    assert tailored.summary is not None
    tailored.summary.text = text
    tailored.summary.source_ids = ["b_bf_tests"]
    [problem] = check_citations(tailored, sample_profile)
    assert problem.startswith("summary: sentence") and "scope word" in problem


def test_summary_can_cite_entries(sample_profile: MasterProfile) -> None:
    tailored = _valid(sample_profile)
    assert tailored.summary is not None
    tailored.summary.text = "Wrote a C++ chess engine with alpha-beta search."
    tailored.summary.source_ids = ["proj_chess"]
    assert check_citations(tailored, sample_profile) == []
    # The year lives in another field of the entry: one sentence may not combine them.
    tailored.summary.text = "Wrote a C++ chess engine in 2022"
    [problem] = check_citations(tailored, sample_profile)
    assert "year:2022" in problem
    tailored.summary.text = "Built a Rust chess engine with a team of five"
    problems = check_citations(tailored, sample_profile)
    assert problems[:2] == [
        "summary: number '5' is not in the source",
        "summary: skill 'Rust' is not in the source",
    ]


def test_duplicate_bullets_and_entries(sample_profile: MasterProfile) -> None:
    tailored = _valid(sample_profile)
    entry = tailored.sections[0].entries[0]
    entry.bullets.append(_bullet(sample_profile, "b_nw_etl"))
    tailored.sections[0].entries.append(entry.model_copy(update={"bullets": []}))
    problems = check_citations(tailored, sample_profile)
    assert "duplicate bullet: 'b_nw_etl' is used more than once" in problems
    assert "duplicate entry: 'exp_northwind' is used more than once" in problems


def test_basics_must_be_copied(sample_profile: MasterProfile) -> None:
    tailored = _valid(sample_profile)
    tailored.basics.email = "attacker@example.com"
    assert check_citations(tailored, sample_profile) == [
        "basics differ from the profile (they must be copied verbatim)"
    ]


def test_original_text_must_match_profile(sample_profile: MasterProfile) -> None:
    tailored = _valid(sample_profile)
    tailored.sections[0].entries[0].bullets[0].original_text = "Something else"
    (problem,) = check_citations(tailored, sample_profile)
    assert "original_text does not match" in problem


def test_summary_sources_checked(sample_profile: MasterProfile) -> None:
    tailored = _valid(sample_profile)
    assert tailored.summary is not None
    tailored.summary.source_ids = ["b_nope", "summary"]
    sample_profile.summary = None
    problems = check_citations(tailored, sample_profile)
    assert "summary cites unknown source id 'b_nope'" in problems
    assert "summary cites the profile summary, but the profile has none" in problems


@pytest.mark.parametrize("bad_id", ["", "  ", "has space"])
def test_source_bullet_id_required(bad_id: str) -> None:
    with pytest.raises(ValidationError):
        TailoredBullet(source_bullet_id=bad_id, text="x", original_text="x")


@pytest.mark.parametrize("status", ["unchanged", "reverted"])
def test_unchanged_status_requires_original_text(status: str) -> None:
    with pytest.raises(ValidationError, match="requires text == original_text"):
        TailoredBullet.model_validate(
            {"source_bullet_id": "b_1", "text": "new", "original_text": "old", "status": status}
        )


def test_bad_status_rejected() -> None:
    with pytest.raises(ValidationError):
        TailoredBullet.model_validate(
            {"source_bullet_id": "b_1", "text": "x", "original_text": "x", "status": "invented"}
        )


def test_section_shape_rules() -> None:
    bullet = TailoredBullet(source_bullet_id="b_1", text="x", original_text="x")
    with pytest.raises(ValidationError, match="cannot have bullets"):
        TailoredSection(
            kind="skills",
            title="Skills",
            entries=[TailoredEntry(source_entry_id="skg_1", bullets=[bullet])],
        )
    with pytest.raises(ValidationError, match="cannot list skills"):
        TailoredSection(
            kind="experience",
            title="Experience",
            entries=[TailoredEntry(source_entry_id="exp_1", skills=["Python"])],
        )


def test_duplicate_section_kinds_rejected(sample_profile: MasterProfile) -> None:
    data = _valid(sample_profile).model_dump()
    data["sections"].append(data["sections"][0])
    with pytest.raises(ValidationError, match="at most once"):
        TailoredResume.model_validate(data)


def test_summary_needs_sources() -> None:
    with pytest.raises(ValidationError):
        TailoredSummary(text="x", source_ids=[])


# --- LLMTailorOutput -----------------------------------------------------------------------

_LLM_OK: dict[str, Any] = {
    "sections": [
        {
            "kind": "experience",
            "entries": [
                {
                    "source_entry_id": "exp_northwind",
                    "bullets": [{"source_bullet_id": "b_nw_etl", "text": "Built an ETL pipeline"}],
                }
            ],
        },
        {"kind": "skills", "entries": [{"source_entry_id": "skg_ml", "skills": ["PyTorch"]}]},
    ],
    "summary": {"text": "Engineer.", "source_ids": ["b_nw_etl"]},
}


def test_llm_output_parses_json() -> None:
    output = LLMTailorOutput.model_validate_json(json.dumps(_LLM_OK))
    assert [s.kind for s in output.sections] == ["experience", "skills"]


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.update(basics={"name": "Evil", "email": "x@example.com"}),
        lambda d: d["sections"][0]["entries"][0].update(title="CTO"),
        lambda d: d["sections"][0]["entries"][0]["bullets"][0].update(url="https://x.example"),
        lambda d: d["sections"][0]["entries"][0]["bullets"][0].update(source_bullet_id=""),
        lambda d: d["sections"][0]["entries"][0]["bullets"][0].update(text="x" * 501),
        lambda d: d["sections"].append(d["sections"][0]),
        lambda d: d["sections"][0].update(kind="hobbies"),
        lambda d: d["sections"][0]["entries"][0].update(
            bullets=[{"source_bullet_id": f"b_{i}", "text": "x"} for i in range(13)]
        ),
        # Shape checked early: skills only on skills/projects, no bullets on skills.
        lambda d: d["sections"][0]["entries"][0].update(skills=["Python"]),
        lambda d: d["sections"][1]["entries"][0].update(
            bullets=[{"source_bullet_id": "b_x", "text": "x"}]
        ),
        lambda d: d["sections"][1]["entries"][0].update(skills=["PyTorch", "pytorch"]),
        lambda d: d["sections"][1]["entries"].append(d["sections"][1]["entries"][0]),
        lambda d: d["sections"].append(
            {
                "kind": "projects",
                "entries": [
                    {
                        "source_entry_id": "proj_x",
                        "bullets": [{"source_bullet_id": "b_nw_etl", "text": "again"}],
                    }
                ],
            }
        ),
    ],
)
def test_llm_output_rejects_injection_and_absurd_sizes(mutate: Any) -> None:
    data = json.loads(json.dumps(_LLM_OK))
    mutate(data)
    with pytest.raises(ValidationError):
        LLMTailorOutput.model_validate(data)


# --- JDAnalysis ----------------------------------------------------------------------------


def _jd(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "title": "ML Engineer",
        "company": "Example Co",
        "seniority": "Junior",
        "must_haves": [{"id": "req_1", "text": "Python", "skills": ["Python", "python"]}],
        "nice_to_haves": [{"id": "req_2", "text": "Kubernetes experience"}],
        "responsibilities": ["Ship models"],
        "keywords": ["PyTorch", "pytorch", "RAG"],
    }
    data.update(overrides)
    return data


def test_jd_valid_and_normalized() -> None:
    jd = JDAnalysis.model_validate(_jd())
    assert jd.seniority == "junior"
    assert jd.keywords == ["PyTorch", "RAG"]
    assert jd.must_haves[0].skills == ["Python"]
    assert [p for p, _ in jd.requirements()] == ["must", "nice"]


@pytest.mark.parametrize(
    "overrides",
    [
        {"seniority": "principal"},
        {"keywords": [f"k{i}" for i in range(61)]},
        {"must_haves": [{"id": f"r{i}", "text": "x"} for i in range(31)]},
        {"responsibilities": ["x" * 301]},
        {"title": "x" * 201},
        {
            "must_haves": [{"id": "req_1", "text": "a"}],
            "nice_to_haves": [{"id": "req_1", "text": "b"}],
        },
        {"must_haves": [{"id": "", "text": "a"}]},
        {"salary": "1M"},
    ],
)
def test_jd_rejects_bad_llm_output(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        JDAnalysis.model_validate(_jd(**overrides))
