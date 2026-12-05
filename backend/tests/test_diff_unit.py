"""Word-level diff and the pure ``apply_decisions`` semantics (FR-9)."""

import pytest

from app.schemas.profile import MasterProfile
from app.schemas.tailored import TailoredBullet, TailoredResume, TailoredSummary
from app.tailor.decisions import REJECTED_FLAG, apply_decisions, target_ids
from app.tailor.diff import diff_words
from app.verify.policy import export_view
from tests.render_support import resume_from_profile


def _texts(ops: list[object], kinds: set[str]) -> str:
    return "".join(o.text for o in ops if o.op in kinds)  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("Built a REST API with FastAPI", "Built a REST API with FastAPI"),
        ("Built a REST API with FastAPI", "Designed a REST API using FastAPI."),
        ("Raised coverage from 52% to 85%", "Raised test coverage from 52% to 85%"),
        ("", "Brand new"),
        ("Gone entirely", ""),
        ("a  b\tc", "a b c"),
    ],
)
def test_diff_is_lossless(old: str, new: str) -> None:
    ops = diff_words(old, new)
    assert _texts(ops, {"equal", "delete"}) == old
    assert _texts(ops, {"equal", "insert"}) == new
    assert all(o.text for o in ops)


def test_diff_marks_changed_words() -> None:
    ops = diff_words("Built a REST API with FastAPI", "Built a REST API using FastAPI.")
    assert [(o.op, o.text) for o in ops] == [
        ("equal", "Built a REST API "),
        ("delete", "with"),
        ("insert", "using"),
        ("equal", " FastAPI"),
        ("insert", "."),
    ]


def test_diff_identical_is_single_equal() -> None:
    assert [(o.op, o.text) for o in diff_words("same text", "same text")] == [
        ("equal", "same text")
    ]


def test_diff_folds_whitespace_between_changes() -> None:
    ops = diff_words("alpha beta gamma", "one two gamma")
    assert [(o.op, o.text) for o in ops] == [
        ("delete", "alpha beta"),
        ("insert", "one two"),
        ("equal", " gamma"),
    ]


@pytest.fixture
def resume(sample_profile: MasterProfile) -> TailoredResume:
    return resume_from_profile(sample_profile)


def _bullets(resume: TailoredResume) -> list[TailoredBullet]:
    return [b for _, _, b in resume.iter_bullets()]


def _mark(resume: TailoredResume) -> tuple[TailoredResume, str, str]:
    """Bullet 0 rephrased, bullet 1 flagged. Returns (resume, rephrased_id, flagged_id)."""
    a, b = _bullets(resume)[:2]
    a.text, a.status = "Rewritten safe text", "rephrased"
    b.text, b.status, b.flags = "Invented claim", "flagged", ["skills: Docker not in source"]
    return resume, a.source_bullet_id, b.source_bullet_id


def test_reject_restores_original(resume: TailoredResume) -> None:
    resume, safe, flagged = _mark(resume)
    out = apply_decisions(resume, {safe: "reject", flagged: "reject"})
    for bullet in _bullets(out)[:2]:
        assert bullet.text == bullet.original_text and bullet.status == "reverted"
        assert REJECTED_FLAG in bullet.flags
    assert _bullets(resume)[0].text == "Rewritten safe text"  # input untouched


def test_accept_keeps_rephrased_and_overrides_flagged(resume: TailoredResume) -> None:
    resume, safe, flagged = _mark(resume)
    out = apply_decisions(resume, {safe: "accept", flagged: "accept"})
    first, second = _bullets(out)[:2]
    assert first.text == "Rewritten safe text" and first.status == "rephrased"
    assert second.text == "Invented claim" and second.accepted is True
    assert export_view(out).iter_bullets()[1][2].text == "Invented claim"


def test_flagged_hidden_without_accept(resume: TailoredResume) -> None:
    resume, safe, flagged = _mark(resume)
    for decisions in ({}, {safe: "accept"}, {flagged: "reject"}):
        shown = export_view(apply_decisions(resume, decisions))  # type: ignore[arg-type]
        assert shown.iter_bullets()[1][2].text == _bullets(resume)[1].original_text


def test_unchanged_and_reverted_are_noops(resume: TailoredResume) -> None:
    unchanged = _bullets(resume)[2].source_bullet_id
    out = apply_decisions(resume, {unchanged: "accept"})
    assert out == resume
    assert apply_decisions(resume, {unchanged: "reject"}) == resume
    assert apply_decisions(resume, {"nope": "reject"}) == resume


def test_summary_decisions(resume: TailoredResume) -> None:
    flagged = TailoredSummary(
        text="Invented summary",
        source_ids=["summary"],
        status="flagged",
        original_text="Profile summary",
        flags=["x"],
    )
    resume = resume.model_copy(update={"summary": flagged})
    assert "summary" in target_ids(resume)
    accepted = apply_decisions(resume, {"summary": "accept"})
    assert accepted.summary is not None and accepted.summary.accepted is True
    rejected = apply_decisions(resume, {"summary": "reject"}).summary
    assert rejected is not None and rejected.text == "Profile summary"
    assert rejected.status == "reverted" and REJECTED_FLAG in rejected.flags
    assert export_view(apply_decisions(resume, {})).summary.text == "Profile summary"  # type: ignore[union-attr]

    rephrased = flagged.model_copy(update={"status": "rephrased", "original_text": None})
    resume = resume.model_copy(update={"summary": rephrased})
    kept = apply_decisions(resume, {"summary": "reject"}, original_summary="From profile")
    assert kept.summary is not None and kept.summary.text == "From profile"
    assert apply_decisions(resume, {"summary": "reject"}).summary is None
