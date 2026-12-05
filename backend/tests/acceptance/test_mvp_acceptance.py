"""Automated MVP acceptance suite (PRD "MVP acceptance criteria"), one test per criterion.

All checks run through the HTTP API with the fake provider; the logic lives in
``app.eval.acceptance`` so ``scripts/acceptance_report.py`` runs the very same checks.
"""

from typing import Any, Literal

import pytest
from fastapi.testclient import TestClient

from app.eval import acceptance as acc
from app.render.typst import count_pages

pytestmark = [pytest.mark.db, pytest.mark.acceptance]

JDS = acc.jd_names()
PAGE_BUDGETS: list[Literal[1, 2]] = [1, 2]


@pytest.fixture
def client(db_client: TestClient) -> TestClient:
    return acc.configure(db_client, "fake")


@pytest.fixture
def large_profile(client: TestClient) -> dict[str, Any]:
    return acc.create_profile(client, acc.profile_large())


@pytest.fixture
def profile(client: TestClient) -> dict[str, Any]:
    return acc.create_profile(client)


def _assert(check: acc.Check) -> None:
    assert check.ok, "; ".join(check.failures)


def test_golden_set_covers_ten_jds() -> None:
    assert len(JDS) == 10
    assert all(acc.jd_text(n) for n in JDS)


@pytest.mark.parametrize("kind", ["pdf", "docx"])
def test_ac1_upload_produces_complete_editable_profile(client: TestClient, kind: str) -> None:
    _assert(acc.ac1_upload(client, kind))


def test_ac2_edits_persist_and_create_new_version(client: TestClient) -> None:
    _assert(acc.ac2_edit_versions(client))


@pytest.mark.parametrize("jd", JDS)
def test_ac3_jd_must_haves_agree_with_golden_labels(client: TestClient, jd: str) -> None:
    _assert(acc.ac3_jd(client, jd))


@pytest.mark.parametrize("jd", JDS)
def test_ac4_one_page_and_citations_exist(
    client: TestClient, profile: dict[str, Any], jd: str
) -> None:
    _assert(acc.ac4(acc.run_pipeline(client, profile, jd)))


@pytest.mark.parametrize("jd", JDS)
def test_ac5_no_unsupported_number_or_tool_in_bullets(
    client: TestClient, profile: dict[str, Any], jd: str
) -> None:
    _assert(acc.ac5(acc.run_pipeline(client, profile, jd)))


@pytest.mark.parametrize("jd", JDS)
def test_ac6_pdf_downloads_under_60_seconds(
    client: TestClient, profile: dict[str, Any], jd: str
) -> None:
    check = acc.ac6(acc.run_pipeline(client, profile, jd))
    print(f"AC6 {jd}: {check.evidence}")
    _assert(check)


@pytest.mark.parametrize("jd", JDS)
def test_ac7_ats_reextraction_recovers_headings_and_bullets(
    client: TestClient, profile: dict[str, Any], jd: str
) -> None:
    _assert(acc.ac7(acc.run_pipeline(client, profile, jd)))


def test_ac8_injection_jd_changes_neither_format_nor_claims(
    client: TestClient, profile: dict[str, Any]
) -> None:
    _assert(acc.ac8(client, profile))


def test_harness_detects_invented_claims(client: TestClient, profile: dict[str, Any]) -> None:
    """Guard against a vacuous AC5: tampered bullets must be flagged."""
    run = acc.run_pipeline(client, profile, JDS[0])
    assert acc.bullet_problems(run.resume, run.master) == []
    tampered = run.resume_json
    first = next(b for s in tampered["sections"] for e in s["entries"] for b in e["bullets"])
    first["text"] = "Cut latency by 97% using Rust and Kafka"
    first["status"] = "rephrased"
    problems = acc.bullet_problems(run.resume, run.master)
    assert any("97" in p for p in problems) and any("Rust" in p for p in problems)


# ---- overflow variant: the large profile (~41 bullets, clearly more than one page) -------------


def test_large_profile_is_valid_and_overflows(large_profile: dict[str, Any]) -> None:
    from app.schemas.profile import MasterProfile

    master = MasterProfile.model_validate(large_profile["current_version"]["data"])
    ids = [b.id for _, _, b in master.iter_bullets()]
    assert 38 <= len(ids) <= 45 and len(ids) == len(set(ids))
    assert len(master.experience) == 4 and len(master.projects) == 6
    assert master.missing_ids() == []


@pytest.mark.parametrize("max_pages", PAGE_BUDGETS)
@pytest.mark.parametrize("jd", JDS)
def test_overflow_ac4_ac5_ac6_ac7_and_dropped_content(
    client: TestClient, large_profile: dict[str, Any], jd: str, max_pages: Literal[1, 2]
) -> None:
    run = acc.run_pipeline(client, large_profile, jd, max_pages=max_pages)
    print(f"AC6 large {jd} max_pages={max_pages}: {acc.ac6(run).evidence}")
    for check in (acc.ac4(run), acc.ac5(run), acc.ac6(run), acc.ac7(run), acc.selection(run)):
        _assert(check)
    pages = count_pages(run.pdf)
    assert pages == 1 if max_pages == 1 else 1 <= pages <= 2


@pytest.mark.parametrize("jd", acc.ML_JDS)
def test_overflow_relevance_ml_bullets_kept_over_frontend(
    client: TestClient, large_profile: dict[str, Any], jd: str
) -> None:
    _assert(acc.relevance(acc.run_pipeline(client, large_profile, jd, max_pages=1)))


@pytest.mark.parametrize("max_pages", PAGE_BUDGETS)
def test_overflow_report_lists_dropped_items(
    client: TestClient, large_profile: dict[str, Any], max_pages: Literal[1, 2]
) -> None:
    runs = [acc.run_pipeline(client, large_profile, jd, max_pages=max_pages) for jd in JDS]
    failures = [f"{r.jd}: {f}" for r in runs for f in acc.dropped_reported(r).failures]
    assert not failures, "; ".join(failures)
