import copy
import re
from typing import Any

import pytest

from app.grounding.ids import assign_missing_ids, content_id, new_id
from app.schemas.profile import MasterProfile

ID_RE = re.compile(r"^[a-z][a-z0-9]*_[0-9a-z]{10}(?:-\d+)?$")


def test_new_id_format_and_randomness() -> None:
    ids = {new_id("b") for _ in range(500)}
    assert len(ids) == 500
    assert all(re.fullmatch(r"b_[0-9a-z]{10}", i) for i in ids)


@pytest.mark.parametrize("prefix", ["", "B", "has_underscore", "toolongprefix", "1x"])
def test_bad_prefix_rejected(prefix: str) -> None:
    with pytest.raises(ValueError):
        new_id(prefix)
    with pytest.raises(ValueError):
        content_id(prefix, "x")


def test_content_id_deterministic_and_normalized() -> None:
    a = content_id("exp", "Northwind Analytics", "ML Intern", "Jun 2024")
    assert a == content_id("exp", "  northwind   analytics ", "ml intern", "JUN 2024")
    assert a != content_id("exp", "Northwind Analytics", "ML Intern", "Jul 2024")
    assert ID_RE.match(a)
    # Part boundaries matter: ("ab", "c") != ("a", "bc").
    assert content_id("b", "ab", "c") != content_id("b", "a", "bc")
    assert content_id("b", None) == content_id("b", "")


def test_known_content_id_is_stable_across_releases() -> None:
    # Pin one value: changing the hash scheme would silently re-ID every parsed profile.
    assert content_id("b", "exp_1", "Did a thing") == content_id("b", "exp_1", "did a thing")
    assert content_id("b", "exp_1", "Did a thing") == "b_80m5rakvp8"


def test_assign_keeps_existing_ids(sample_profile: MasterProfile) -> None:
    assert assign_missing_ids(sample_profile) == sample_profile


def _blank_profile() -> dict[str, Any]:
    return {
        "experience": [
            {
                "company": "Acme",
                "title": "Engineer",
                "start": "2023",
                "bullets": [{"text": "Shipped A"}, {"text": "Shipped B"}],
            }
        ],
        "projects": [{"name": "Tool", "bullets": [{"text": "Built it"}]}],
        "skills": [{"category": "Languages", "items": ["Python"]}],
        "education": [{"institution": "Cascadia State University"}],
        "publications": [{"title": "A Paper"}],
    }


def test_assign_fills_blanks_deterministically() -> None:
    first = assign_missing_ids(_blank_profile())
    second = assign_missing_ids(_blank_profile())
    assert first == second
    assert first.missing_ids() == []
    assert first.experience[0].id == content_id("exp", "Acme", "Engineer", "2023")
    assert first.experience[0].id.startswith("exp_")
    assert first.projects[0].id.startswith("proj_")
    assert first.skills[0].id.startswith("skg_")
    assert first.education[0].id.startswith("edu_")
    assert first.publications[0].id.startswith("pub_")
    bullet = first.experience[0].bullets[0]
    assert bullet.id == content_id("b", first.experience[0].id, "Shipped A")


def test_editing_text_keeps_id() -> None:
    profile = assign_missing_ids(_blank_profile())
    original_id = profile.experience[0].bullets[0].id
    edited = profile.model_copy(deep=True)
    edited.experience[0].bullets[0].text = "Shipped A to 3 regions"
    edited.experience[0].company = "Acme Corp"
    again = assign_missing_ids(edited)
    assert again.experience[0].bullets[0].id == original_id
    assert again.experience[0].id == profile.experience[0].id


def test_identical_bullets_get_suffixes() -> None:
    data = _blank_profile()
    data["experience"][0]["bullets"] = [{"text": "Same"}, {"text": "same "}, {"text": "Same"}]
    profile = assign_missing_ids(data)
    ids = [b.id for b in profile.experience[0].bullets]
    base = content_id("b", profile.experience[0].id, "Same")
    assert ids == [base, f"{base}-2", f"{base}-3"]


def test_duplicate_explicit_ids_first_wins() -> None:
    data = _blank_profile()
    data["experience"][0]["id"] = "exp_x"
    data["experience"][0]["bullets"][0]["id"] = "b_dup"
    data["projects"][0]["bullets"][0]["id"] = "b_dup"
    with pytest.raises(ValueError):
        MasterProfile.model_validate(data)
    profile = assign_missing_ids(data)
    assert profile.experience[0].bullets[0].id == "b_dup"
    reassigned = profile.projects[0].bullets[0].id
    assert reassigned != "b_dup"
    assert reassigned == content_id("b", profile.projects[0].id, "Built it")


def test_generated_id_never_steals_a_later_explicit_id() -> None:
    data = _blank_profile()
    taken = content_id("exp", "Acme", "Engineer", "2023")
    data["projects"][0]["id"] = taken  # explicit, later in the document
    profile = assign_missing_ids(data)
    assert profile.projects[0].id == taken
    assert profile.experience[0].id == f"{taken}-2"


def test_input_not_mutated(sample_profile: MasterProfile) -> None:
    data = _blank_profile()
    snapshot = copy.deepcopy(data)
    assign_missing_ids(data)
    assert data == snapshot
    sample_profile.experience[0].bullets[0].id = ""
    before = sample_profile.model_copy(deep=True)
    after = assign_missing_ids(sample_profile)
    assert sample_profile == before
    assert after.experience[0].bullets[0].id.startswith("b_")


def test_invalid_data_still_raises() -> None:
    data = _blank_profile()
    data["experience"][0]["bullets"][0]["text"] = ""
    with pytest.raises(ValueError):
        assign_missing_ids(data)
