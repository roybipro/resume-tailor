"""Pure functions for user bullet edits (no database)."""

from app.grounding.skills_vocab import SkillVocab
from app.schemas.common import PROFILE_SUMMARY_ID
from app.schemas.profile import Basics
from app.schemas.tailored import (
    TailoredBullet,
    TailoredEntry,
    TailoredResume,
    TailoredSection,
    TailoredSummary,
)
from app.tailor.decisions import apply_decisions
from app.tailor.edits import (
    BulletEdit,
    apply_edits,
    edit_warnings,
    edited_bullet,
    normalize_edit_text,
)
from app.verify.policy import export_view
from app.verify.verifier import Verifier

SOURCE = "Built a Flask API serving 2,000 requests per day"


def _bullet(**kw: object) -> TailoredBullet:
    data: dict[str, object] = {
        "source_bullet_id": "b1",
        "text": "Developed a Flask API serving 2,000 requests per day",
        "original_text": SOURCE,
        "status": "rephrased",
    }
    data.update(kw)
    return TailoredBullet.model_validate(data)


def _resume(*bullets: TailoredBullet) -> TailoredResume:
    return TailoredResume(
        basics=Basics(name="Ada"),
        summary=TailoredSummary(text="Engineer.", source_ids=[PROFILE_SUMMARY_ID]),
        sections=[
            TailoredSection(
                kind="experience",
                title="Experience",
                entries=[TailoredEntry(source_entry_id="e1", title="Acme", bullets=list(bullets))],
            )
        ],
    )


def _texts(resume: TailoredResume) -> dict[str, str]:
    return {b.source_bullet_id: b.text for _, _, b in resume.iter_bullets()}


def test_normalize_edit_text() -> None:
    assert normalize_edit_text("  a \n b\t c  ") == "a b c"
    assert normalize_edit_text(" \n ") == ""


def test_edit_warnings_only_numbers_skills_relations() -> None:
    verifier = Verifier()
    vocab = SkillVocab.default()
    grounded = verifier.verify(
        "Shipped a Flask API that served 2,000 requests per day", [SOURCE], vocab=vocab
    )
    assert edit_warnings(grounded) == []  # new wording alone is not a warning
    bad = verifier.verify(
        "Built a Terraform API serving 9,000 requests per day", [SOURCE], vocab=vocab
    )
    warnings = edit_warnings(bad)
    assert any(w.startswith("numbers:") and "9000" in w for w in warnings)
    assert any(w.startswith("skills:") and "Terraform" in w for w in warnings)
    assert not any(w.startswith(("rephrase:", "entailment:")) for w in warnings)


def test_edited_bullet_statuses() -> None:
    b = _bullet()
    grounded = edited_bullet(b, BulletEdit("My own words, 2,000 requests per day"))
    assert grounded.status == "rephrased" and grounded.accepted is True and not grounded.flags
    warned = edited_bullet(
        b, BulletEdit("Did 9 things", ["numbers: number '9' is not in the source"])
    )
    assert warned.status == "flagged" and warned.accepted is True
    assert warned.flags == ["numbers: number '9' is not in the source"]
    same = edited_bullet(b, BulletEdit(SOURCE))
    assert same.status == "unchanged" and same.text == SOURCE


def test_apply_edits_is_pure_and_exported_even_with_warnings() -> None:
    resume = _resume(_bullet(), _bullet(source_bullet_id="b2", text=SOURCE, status="unchanged"))
    edits = {"b1": BulletEdit("Invented 9 things", ["numbers: x"]), "zz": BulletEdit("ignored")}
    edited = apply_edits(resume, edits)
    assert _texts(resume)["b1"].startswith("Developed")  # input untouched
    exported = export_view(edited)
    assert _texts(exported) == {"b1": "Invented 9 things", "b2": SOURCE}
    assert apply_edits(resume, {}) is resume


def test_edits_win_over_decisions() -> None:
    resume = _resume(_bullet())
    rejected = apply_decisions(resume, {"b1": "reject"})
    assert _texts(rejected)["b1"] == SOURCE
    edited = apply_edits(rejected, {"b1": BulletEdit("Mine")})
    assert _texts(export_view(edited))["b1"] == "Mine"
