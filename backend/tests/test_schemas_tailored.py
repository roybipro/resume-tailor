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
)


def _bullet(profile: MasterProfile, bullet_id: str, text: str | None = None) -> TailoredBullet:
    original = profile.bullet_index()[bullet_id].text
    if text is None:
        return TailoredBullet(source_bullet_id=bullet_id, text=original, original_text=original)
    return TailoredBullet(
        source_bullet_id=bullet_id, text=text, original_text=original, status="rephrased"
    )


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
                    TailoredEntry(
                        source_entry_id="exp_northwind",
                        title="Northwind Analytics",
                        subtitle="Machine Learning Engineering Intern",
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
                    TailoredEntry(
                        source_entry_id="proj_scholar",
                        title="Paper Q&A Assistant",
                        skills=["Python", "pgvector"],
                        bullets=[_bullet(profile, "b_sc_rag")],
                    )
                ],
            ),
            TailoredSection(
                kind="skills",
                title="Skills",
                entries=[
                    TailoredEntry(
                        source_entry_id="skg_ml",
                        title="Machine Learning",
                        skills=["pytorch", "RAG"],
                    )
                ],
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
