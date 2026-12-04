import math
from typing import Any

import pytest
from pydantic import ValidationError

from app.schemas.profile import Bullet, Link, MasterProfile, Metric, ProjectEntry


def test_sample_profile_loads(sample_profile: MasterProfile) -> None:
    assert sample_profile.basics.name == "Alex Rivera"
    assert len(sample_profile.experience) == 2
    assert len(sample_profile.projects) == 3
    assert len(sample_profile.publications) == 1
    assert sample_profile.missing_ids() == []


def test_iter_bullets_document_order(sample_profile: MasterProfile) -> None:
    triples = list(sample_profile.iter_bullets())
    assert len(triples) == 13
    section, entry, bullet = triples[0]
    assert (section, entry.id, bullet.id) == ("experience", "exp_northwind", "b_nw_latency")
    assert [s for s, _, _ in triples][-1] == "education"
    sections = [s for s, _, _ in triples]
    assert sections == sorted(sections, key=["experience", "projects", "education"].index)


def test_indexes(sample_profile: MasterProfile) -> None:
    bullets = sample_profile.bullet_index()
    assert len(bullets) == 13
    assert bullets["b_bf_perf"].needs_review is True
    entries = sample_profile.entry_index()
    assert entries["pub_rerank"][0] == "publications"
    assert entries["skg_ml"][0] == "skills"
    assert sample_profile.bullet_owner_index()["b_sc_rag"] == "proj_scholar"


def test_skill_names_union_deduped(sample_profile: MasterProfile) -> None:
    names = sample_profile.skill_names()
    lowered = [n.casefold() for n in names]
    assert len(lowered) == len(set(lowered))
    for expected in ("Python", "pgvector", "Plotly", "Jest", "GitHub Actions"):
        assert expected in names  # group item, project technology, bullet tag


def test_duplicate_ids_rejected_across_sections(sample_profile_data: dict[str, Any]) -> None:
    sample_profile_data["projects"][0]["bullets"][0]["id"] = "b_nw_latency"
    with pytest.raises(ValidationError, match="duplicate IDs in profile: b_nw_latency"):
        MasterProfile.model_validate(sample_profile_data)


def test_entry_and_bullet_ids_share_namespace(sample_profile_data: dict[str, Any]) -> None:
    sample_profile_data["education"][0]["id"] = "b_edu_ta"
    with pytest.raises(ValidationError, match="duplicate IDs"):
        MasterProfile.model_validate(sample_profile_data)


def test_blank_ids_allowed_and_reported() -> None:
    profile = MasterProfile.model_validate(
        {
            "experience": [{"company": "Acme", "bullets": [{"text": "a"}, {"text": "b"}]}],
            "skills": [{"id": "skg_1", "category": "Languages", "items": ["Python"]}],
        }
    )
    assert profile.missing_ids() == [
        "experience[0]",
        "experience[0].bullets[0]",
        "experience[0].bullets[1]",
    ]
    assert profile.bullet_index() == {}


@pytest.mark.parametrize("bad_id", ["has space", "../etc", "_leading", "x" * 65, "a/b"])
def test_invalid_id_rejected(bad_id: str) -> None:
    with pytest.raises(ValidationError):
        Bullet(id=bad_id, text="ok")


def test_extra_keys_rejected(sample_profile_data: dict[str, Any]) -> None:
    sample_profile_data["basics"]["twitter"] = "@x"
    with pytest.raises(ValidationError, match="Extra inputs"):
        MasterProfile.model_validate(sample_profile_data)


def test_extra_bullet_key_rejected() -> None:
    with pytest.raises(ValidationError):
        Bullet.model_validate({"id": "b_1", "text": "x", "source": "llm"})


@pytest.mark.parametrize("confidence", [-0.1, 1.01])
def test_confidence_bounds(confidence: float) -> None:
    with pytest.raises(ValidationError):
        Bullet(id="b_1", text="x", confidence=confidence)


def test_bullet_text_required_and_stripped() -> None:
    with pytest.raises(ValidationError):
        Bullet(id="b_1", text="   ")
    assert Bullet(id="b_1", text="  Shipped it  ").text == "Shipped it"


def test_bullet_skills_deduped_case_insensitively() -> None:
    bullet = Bullet(id="b_1", text="x", skills=["Python", "python ", "SQL"])
    assert bullet.skills == ["Python", "SQL"]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("github.com/alex", "https://github.com/alex"),
        ("https://example.com/x", "https://example.com/x"),
        ("HTTP://Example.com", "HTTP://Example.com"),
        ("example.com:8080/x", "https://example.com:8080/x"),
        ("mailto:alex@example.com", "mailto:alex@example.com"),
    ],
)
def test_url_normalized(raw: str, expected: str) -> None:
    assert Link(label="x", url=raw).url == expected


@pytest.mark.parametrize(
    "raw", ["javascript:alert(1)", "data:text/html,hi", "https://", "/relative", "a b.com"]
)
def test_unsafe_or_broken_urls_rejected(raw: str) -> None:
    with pytest.raises(ValidationError):
        Link(label="x", url=raw)


def test_blank_optional_fields_become_none() -> None:
    project = ProjectEntry(id="proj_1", name="x", url="  ", role="")
    assert project.url is None
    assert project.role is None
    profile = MasterProfile.model_validate({"basics": {"name": "A", "email": ""}})
    assert profile.basics.email is None


def test_bad_email_rejected() -> None:
    with pytest.raises(ValidationError):
        MasterProfile.model_validate({"basics": {"email": "not-an-email"}})


def test_metric_rejects_nan_and_inf() -> None:
    for value in (math.nan, math.inf):
        with pytest.raises(ValidationError):
            Metric(raw="x", value=value)


def test_list_bounds_enforced() -> None:
    bullets = [{"text": f"bullet {i}"} for i in range(41)]
    with pytest.raises(ValidationError):
        MasterProfile.model_validate({"experience": [{"bullets": bullets}]})
    with pytest.raises(ValidationError):
        Bullet(id="b_1", text="x" * 1001)


def test_schema_version_fixed() -> None:
    with pytest.raises(ValidationError):
        MasterProfile.model_validate({"schema_version": 2})


def test_json_round_trip(sample_profile: MasterProfile) -> None:
    again = MasterProfile.model_validate_json(sample_profile.model_dump_json())
    assert again == sample_profile
