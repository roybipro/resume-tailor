"""Verification policy (FR-11): revert vs flag, the unchanged-text invariant, the summary,
``export_view`` (NFR Accuracy) and the engine integration."""

import json
from typing import Any

import pytest

from app.core.telemetry import InMemoryRunRecorder
from app.llm.fake import FakeProvider
from app.schemas.profile import MasterProfile
from app.schemas.tailored import (
    TailoredBullet,
    TailoredResume,
    TailoredSummary,
    check_citations,
)
from app.tailor.engine import TailorResult
from app.verify.policy import apply_verification, export_view
from app.verify.verifier import Verifier
from tests.render_support import resume_from_profile
from tests.test_tailor_engine import run
from tests.test_tailor_retrieval import analysis_for

BID = "b_bf_tests"
SOURCE = "Raised backend test coverage from 52% to 85% with Jest and GitHub Actions CI"
SWAPPED = "Raised backend test coverage from 85% to 52% with Jest and GitHub Actions CI"
GOOD = "Improved backend test coverage from 52% to 85% with Jest and GitHub Actions CI"
BAD_SUMMARY = "Engineer who led a team at Google building production systems."


def _with_bullet(profile: MasterProfile, text: str, status: str = "rephrased") -> TailoredResume:
    resume = resume_from_profile(profile)
    for _, entry, bullet in resume.iter_bullets():
        if bullet.source_bullet_id == BID:
            index = entry.bullets.index(bullet)
            entry.bullets[index] = TailoredBullet.model_construct(
                source_bullet_id=BID,
                text=text,
                original_text=bullet.original_text,
                status=status,
                flags=[],
                accepted=None,
            )
    return resume


def _bullet(resume: TailoredResume, bid: str = BID) -> TailoredBullet:
    return next(b for _, _, b in resume.iter_bullets() if b.source_bullet_id == bid)


def _with_summary(profile: MasterProfile, text: str) -> TailoredResume:
    resume = resume_from_profile(profile)
    resume.summary = TailoredSummary(text=text, source_ids=[BID], status="rephrased")
    return resume


def test_sample_source_bullet(sample_profile: MasterProfile) -> None:
    assert sample_profile.bullet_index()[BID].text == SOURCE


def test_passing_rephrase_is_kept(sample_profile: MasterProfile) -> None:
    resume, report = apply_verification(
        _with_bullet(sample_profile, GOOD), sample_profile, Verifier()
    )
    bullet = _bullet(resume)
    assert bullet.status == "rephrased" and bullet.text == GOOD
    assert report.checked == 1 and report.passed == 1 and report.items == []
    assert report.method == "lexical" and report.policy == "revert"


def test_revert_policy_restores_original_text(sample_profile: MasterProfile) -> None:
    resume, report = apply_verification(
        _with_bullet(sample_profile, SWAPPED), sample_profile, Verifier(), "revert"
    )
    bullet = _bullet(resume)
    assert bullet.status == "reverted" and bullet.text == SOURCE
    assert any("swapped numbers" in f for f in bullet.flags)
    assert all(f.split(":")[0] in {"relations", "entailment"} for f in bullet.flags)
    assert report.reverted == 1 and report.flagged == 0
    [item] = report.items
    assert item.id == BID and item.outcome == "reverted" and item.problems
    assert check_citations(resume, sample_profile) == []


def test_flag_policy_keeps_text_with_flags(sample_profile: MasterProfile) -> None:
    resume, report = apply_verification(
        _with_bullet(sample_profile, SWAPPED), sample_profile, Verifier(), "flag"
    )
    bullet = _bullet(resume)
    assert bullet.status == "flagged" and bullet.text == SWAPPED
    assert bullet.original_text == SOURCE and bullet.accepted is None
    assert any("swapped numbers" in f for f in bullet.flags)
    assert report.flagged == 1 and report.reverted == 0 and report.policy == "flag"
    # Flagged text is unverified by definition; the citation check does not reject it.
    assert check_citations(resume, sample_profile) == []


def test_unchanged_bullets_must_equal_the_source(sample_profile: MasterProfile) -> None:
    tampered = _with_bullet(sample_profile, "Raised coverage to 99%", status="unchanged")
    for policy in ("revert", "flag"):
        resume, report = apply_verification(tampered, sample_profile, Verifier(), policy)
        bullet = _bullet(resume)
        assert bullet.status == "reverted" and bullet.text == SOURCE
        assert report.invariant_violations == 1 and report.checked == 0
        assert report.items[0].problems[0].startswith("invariant:")
    clean, report = apply_verification(
        resume_from_profile(sample_profile), sample_profile, Verifier()
    )
    assert report.invariant_violations == 0 and report.checked == 0
    assert clean == resume_from_profile(sample_profile)


def test_failing_summary_reverts_to_profile_summary(sample_profile: MasterProfile) -> None:
    resume, report = apply_verification(
        _with_summary(sample_profile, BAD_SUMMARY), sample_profile, Verifier()
    )
    assert resume.summary is not None and resume.summary.text == sample_profile.summary
    assert resume.summary.status == "unchanged" and resume.summary.source_ids == ["summary"]
    [item] = report.items
    assert item.kind == "summary" and item.outcome == "reverted"


def test_failing_summary_without_profile_summary_is_removed(
    sample_profile: MasterProfile,
) -> None:
    profile = sample_profile.model_copy(update={"summary": None})
    resume, _ = apply_verification(_with_summary(profile, BAD_SUMMARY), profile, Verifier())
    assert resume.summary is None


def test_failing_summary_is_flagged_in_flag_mode(sample_profile: MasterProfile) -> None:
    resume, report = apply_verification(
        _with_summary(sample_profile, BAD_SUMMARY), sample_profile, Verifier(), "flag"
    )
    summary = resume.summary
    assert summary is not None and summary.status == "flagged" and summary.text == BAD_SUMMARY
    assert summary.original_text == sample_profile.summary and summary.flags
    assert report.flagged == 1
    assert check_citations(resume, sample_profile) == []


def test_extractive_summary_passes(sample_profile: MasterProfile) -> None:
    text = "Raised backend test coverage from 52% to 85% with Jest."
    resume, report = apply_verification(
        _with_summary(sample_profile, text), sample_profile, Verifier()
    )
    assert resume.summary is not None and resume.summary.text == text
    assert resume.summary.status == "rephrased" and report.passed == 1


# --- export_view ----------------------------------------------------------------------------


def _flagged(sample_profile: MasterProfile) -> TailoredResume:
    resume, _ = apply_verification(
        _with_bullet(sample_profile, SWAPPED), sample_profile, Verifier(), "flag"
    )
    resume.summary = TailoredSummary(
        text=BAD_SUMMARY,
        source_ids=[BID],
        status="flagged",
        original_text=sample_profile.summary,
        flags=["rephrase: invented"],
    )
    return resume


def test_export_view_hides_unaccepted_flagged_text(sample_profile: MasterProfile) -> None:
    resume = _flagged(sample_profile)
    before = resume.model_dump()
    view = export_view(resume)
    assert resume.model_dump() == before  # pure
    bullet = _bullet(view)
    assert bullet.text == SOURCE and bullet.status == "reverted"
    assert view.summary is not None and view.summary.text == sample_profile.summary
    assert view.summary.source_ids == ["summary"]
    shown = json.dumps([b.text for _, _, b in view.iter_bullets()] + [view.summary.text])
    assert "85% to 52%" not in shown and "Google" not in shown
    assert check_citations(view, sample_profile) == []


@pytest.mark.parametrize("accepted", [None, False])
def test_export_view_hides_rejected_or_unreviewed(
    sample_profile: MasterProfile, accepted: bool | None
) -> None:
    resume = _flagged(sample_profile)
    _bullet(resume).accepted = accepted
    assert _bullet(export_view(resume)).text == SOURCE


def test_export_view_shows_accepted_flagged_text(sample_profile: MasterProfile) -> None:
    resume = _flagged(sample_profile)
    _bullet(resume).accepted = True
    assert resume.summary is not None
    resume.summary.accepted = True
    view = export_view(resume)
    assert _bullet(view).text == SWAPPED and _bullet(view).status == "flagged"
    assert view.summary is not None and view.summary.text == BAD_SUMMARY


def test_export_view_drops_flagged_summary_without_fallback(
    sample_profile: MasterProfile,
) -> None:
    resume = _flagged(sample_profile)
    assert resume.summary is not None
    resume.summary.original_text = None
    assert export_view(resume).summary is None


def test_export_view_leaves_clean_resume_alone(sample_profile: MasterProfile) -> None:
    resume = resume_from_profile(sample_profile)
    assert export_view(resume) == resume


# --- engine integration ---------------------------------------------------------------------


def _scripted(
    profile: MasterProfile, text: str, summary: str | None = None, **kwargs: Any
) -> TailorResult:
    out: dict[str, Any] = {
        "sections": [
            {
                "kind": "experience",
                "entries": [
                    {
                        "source_entry_id": "exp_bluefin",
                        "bullets": [{"source_bullet_id": BID, "text": text}],
                    }
                ],
            }
        ]
    }
    if summary is not None:
        out["summary"] = {"text": summary, "source_ids": [BID]}
    provider = FakeProvider(script=[json.dumps(out)])
    return run(profile, analysis_for("backend_engineer_junior.txt"), provider=provider, **kwargs)


def test_engine_reverts_swapped_numbers(sample_profile: MasterProfile) -> None:
    """Known follow-up from M6: swapping from/to values used to pass the rephrase check."""
    result = _scripted(sample_profile, SWAPPED)
    bullet = _bullet(result.resume)
    assert bullet.status == "reverted" and bullet.text == SOURCE
    assert BID in result.report.reverted
    assert any("swapped numbers" in f for f in bullet.flags)
    verification = result.report.verification
    assert verification is not None and verification.reverted >= 1


def test_engine_flag_mode(sample_profile: MasterProfile) -> None:
    recorder = InMemoryRunRecorder()
    result = _scripted(sample_profile, SWAPPED, BAD_SUMMARY, policy="flag", recorder=recorder)
    bullet = _bullet(result.resume)
    assert bullet.status == "flagged" and bullet.text == SWAPPED
    assert result.report.flagged == [BID] and BID not in result.report.reverted
    summary = result.resume.summary
    assert summary is not None and summary.status == "flagged"
    assert result.report.summary_source == "llm"
    assert any(f.startswith("summary flagged:") for f in result.report.summary_flags)
    [record] = recorder.records
    assert record.verifier_result is not None
    assert record.verifier_result["policy"] == "flag"
    assert record.verifier_result["flagged"] == 1
    assert record.verifier_result["verified_flagged"] == 2  # bullet + summary
    # What would be downloaded never shows the unverified text.
    view = export_view(result.resume)
    assert _bullet(view).text == SOURCE
    assert view.summary is not None and view.summary.text == sample_profile.summary


def test_engine_nli_verifier_is_used(sample_profile: MasterProfile) -> None:
    from tests.test_verify_checks import StubNLI

    recorder = InMemoryRunRecorder()
    result = _scripted(sample_profile, GOOD, verifier=Verifier(StubNLI("contradiction")))
    assert _bullet(result.resume).status == "reverted"
    assert any(f.startswith("entailment:") for f in _bullet(result.resume).flags)
    assert result.report.verification is not None
    assert result.report.verification.method == "nli"
    result = _scripted(
        sample_profile, GOOD, verifier=Verifier(StubNLI("entailment")), recorder=recorder
    )
    assert _bullet(result.resume).status == "rephrased"
    [record] = recorder.records
    assert record.verifier_result is not None and record.verifier_result["method"] == "nli"


def test_report_json_round_trip(sample_profile: MasterProfile) -> None:
    from app.api.tailor import ReportOut

    result = _scripted(sample_profile, SWAPPED, BAD_SUMMARY)
    data = result.report.to_json(result.status)
    json.dumps(data)  # JSON-safe
    out = ReportOut.model_validate(data)
    assert out.reverted == result.report.reverted
    assert out.verification is not None and out.verification.reverted >= 2
    assert out.summary_source == "profile" and out.summary_flags
