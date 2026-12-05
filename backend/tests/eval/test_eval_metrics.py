"""Tests for the M13 evaluation harness (``app.eval.metrics``)."""

from dataclasses import replace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.eval import acceptance as acc
from app.eval import metrics as m
from app.grounding.skills_vocab import SkillVocab
from app.llm.fake import FakeProvider
from app.schemas.profile import MasterProfile
from app.schemas.tailored import TailoredResume, TailoredSummary
from app.verify.verifier import Verifier

# ---- eval set --------------------------------------------------------------------------------


def test_eval_set_has_twenty_unique_jds_with_canonical_labels() -> None:
    jds = m.eval_set()
    assert len(jds) == 20
    assert len({j.name for j in jds}) == 20
    assert {j.source for j in jds} == {"fixtures", "eval"}
    vocab = SkillVocab.default()
    for jd in jds:
        assert jd.text.strip()
        assert jd.golden, jd.name
        for skill in jd.golden:
            assert vocab.canonical(skill) is not None, f"{jd.name}: {skill!r} not in vocabulary"


def test_eval_set_filters_by_name() -> None:
    jds = m.eval_set(names=["ml_engineer_intern", "data_engineer"])
    assert {j.name for j in jds} == {"ml_engineer_intern", "data_engineer"}


def test_eval_set_unknown_name_raises() -> None:
    with pytest.raises(ValueError, match="no_such_jd"):
        m.eval_set(names=["ml_engineer_intern", "no_such_jd"])


def test_claim_cases_are_well_formed() -> None:
    cases = m.claim_cases()
    assert cases
    assert len({c.id for c in cases}) == len(cases)
    assert {c.label for c in cases} == {"supported", "unsupported"}
    assert all(c.source.strip() and c.candidate.strip() for c in cases)


# ---- golden coverage -------------------------------------------------------------------------


@pytest.fixture(scope="module")
def vocab() -> SkillVocab:
    return SkillVocab.default()


def test_golden_coverage_empty_golden_is_full(vocab: SkillVocab) -> None:
    assert m.golden_coverage([], [], [], vocab) == 1.0


def test_golden_coverage_counts_listed_skills_and_text_mentions(vocab: SkillVocab) -> None:
    assert m.golden_coverage(["Python", "Docker"], [], ["Python"], vocab) == 0.5
    texts = ["Built services in Python and shipped them with Docker"]
    assert m.golden_coverage(["Python", "Docker"], texts, [], vocab) == 1.0
    assert m.golden_coverage(["Python", "Docker"], ["Wrote some prose"], [], vocab) == 0.0


def test_golden_coverage_canonicalizes_aliases(vocab: SkillVocab) -> None:
    alias = "postgres"
    canonical = vocab.canonical(alias)
    assert canonical is not None
    assert m.golden_coverage([alias], [], [canonical], vocab) == 1.0
    assert m.golden_coverage([canonical], [], [alias], vocab) == 1.0


# ---- verifier evaluation ---------------------------------------------------------------------


def _case(id_: str, label: Any, source: str, candidate: str, category: str = "x") -> m.ClaimCase:
    return m.ClaimCase(id_, source, candidate, label, category)


def test_evaluate_verifier_flags_inflated_number_and_passes_identity() -> None:
    source = "Reduced model inference latency by 40% by batching requests"
    cases = [
        _case("u1", "unsupported", source, source.replace("40%", "90%"), "inflated_number"),
        _case("s1", "supported", source, source, "identical"),
    ]
    result = m.evaluate_verifier(cases, Verifier())
    assert (result.true_positive, result.false_negative) == (1, 0)
    assert (result.false_positive, result.true_negative) == (0, 1)
    assert result.misses == []
    assert result.per_category == {"identical": (1, 1), "inflated_number": (1, 1)}
    assert result.recall == 1.0
    assert result.false_positive_rate == 0.0


def test_evaluate_verifier_records_misses() -> None:
    source = "Reduced model inference latency by 40% by batching requests"
    # Labelled unsupported, but actually identical -> the verifier passes it -> a miss.
    result = m.evaluate_verifier([_case("m1", "unsupported", source, source)], Verifier())
    assert result.false_negative == 1
    assert [x.id for x in result.misses] == ["m1"]
    assert result.misses[0].predicted == "supported"
    assert result.recall == 0.0


def _verifier_eval(tp: int = 0, fn: int = 0, fp: int = 0, tn: int = 0) -> m.VerifierEval:
    return m.VerifierEval("lexical", tp, fn, fp, tn, {}, [])


def test_recall_and_false_positive_rate_zero_division() -> None:
    assert _verifier_eval().recall == 1.0  # no positives: nothing to miss
    assert _verifier_eval().false_positive_rate == 0.0  # no negatives
    assert _verifier_eval(tp=3, fn=1).recall == 0.75
    assert _verifier_eval(fp=1, tn=3).false_positive_rate == 0.25


# ---- unsupported_claims ----------------------------------------------------------------------


def _resume_with_summary(master: MasterProfile, text: str) -> TailoredResume:
    summary = TailoredSummary(text=text, source_ids=["summary"], status="rephrased")
    return TailoredResume(basics=master.basics, summary=summary, sections=[])


def test_unsupported_claims_flags_summary_number_not_in_profile(
    sample_profile: MasterProfile,
) -> None:
    bad = _resume_with_summary(sample_profile, "Engineer who cut costs by 987654% overall.")
    problems = m.unsupported_claims(bad, sample_profile)
    assert any(p.startswith("summary: numbers") for p in problems)


def test_unsupported_claims_clean_summary(sample_profile: MasterProfile) -> None:
    assert sample_profile.summary
    resume = _resume_with_summary(sample_profile, sample_profile.summary)
    assert m.unsupported_claims(resume, sample_profile) == []


def test_unsupported_claims_summary_not_from_profile(sample_profile: MasterProfile) -> None:
    resume = _resume_with_summary(sample_profile, "Visionary leader of global engineering.")
    problems = m.unsupported_claims(resume, sample_profile)
    assert any(p.startswith("summary:") for p in problems)


def test_unsupported_claims_catches_role_inflation_without_numbers_or_tools(
    sample_profile: MasterProfile,
) -> None:
    """A kept rewrite that only inflates the role (no new number or tool) still counts."""
    _, entry, source = next(iter(sample_profile.iter_bullets()))
    inflated = "Single-handedly led and owned " + source.text[0].lower() + source.text[1:]
    resume = TailoredResume.model_validate(
        {
            "basics": sample_profile.basics.model_dump(),
            "sections": [
                {
                    "kind": "experience",
                    "title": "Experience",
                    "entries": [
                        {
                            "source_entry_id": entry.id,
                            "title": "x",
                            "bullets": [
                                {
                                    "source_bullet_id": source.id,
                                    "text": inflated,
                                    "original_text": source.text,
                                    "status": "flagged",
                                }
                            ],
                        }
                    ],
                }
            ],
        }
    )
    assert acc.bullet_problems(resume, sample_profile) == []
    assert any(p.startswith(source.id) for p in m.unsupported_claims(resume, sample_profile))


# ---- summarize -------------------------------------------------------------------------------


def _jd(name: str = "jd", **kw: Any) -> m.JDResult:
    base: dict[str, Any] = {
        "jd": name,
        "source": "eval",
        "total_s": 1.0,
        "analyze_s": 0.1,
        "tailor_s": 0.5,
        "pdf_s": 0.4,
        "pages": 1,
        "bullets": 10,
        "rephrased": 2,
        "reverted": 1,
        "flagged": 0,
        "unsupported_claims": [],
        "original_must_have": 50.0,
        "tailored_must_have": 75.0,
        "master_must_have": 80.0,
        "original_golden": 0.5,
        "tailored_golden": 0.8,
        "ats_checked": 12,
        "ats_missing": 0,
        "ats_out_of_order": 0,
        "ats_sections_expected": 4,
        "ats_sections_missing": 0,
        "analysis_precision": 1.0,
        "analysis_recall": 1.0,
    }
    base.update(kw)
    return m.JDResult(**base)


def _failed_jd(name: str = "bad") -> m.JDResult:
    return replace(
        _jd(name, original_must_have=None, tailored_must_have=None, master_must_have=None),
        error="RuntimeError: boom",
    )


def _summary(jds: list[m.JDResult], edits: m.EditStats | None = None) -> dict[str, m.Metric]:
    result = m.EvalResult("fake", None, jds, _verifier_eval(tp=2, tn=2), edits)
    return {x.key: x for x in m.summarize(result)}


def test_summarize_all_green() -> None:
    by_key = _summary([_jd(f"j{i}") for i in range(3)])
    assert {k: x.status for k, x in by_key.items()} == {
        "latency": "PASS",
        "claims": "PASS",
        "verifier": "PASS",
        "coverage": "PASS",
        "ats": "PASS",
        "edits": "TRACKED",
        "callback": "N/A",
    }


def test_summarize_coverage_threshold_is_inclusive_at_90_percent() -> None:
    win = _jd("win")
    tie = _jd("tie", tailored_must_have=50.0)
    assert _summary([win] * 9 + [tie])["coverage"].status == "PASS"
    assert _summary([win] * 8 + [tie] * 2)["coverage"].status == "FAIL"


def test_summarize_ties_and_losses_are_not_wins() -> None:
    tie = _jd("tie", tailored_must_have=50.0)
    lower = _jd("lower", tailored_must_have=25.0)
    by_key = _summary([tie, lower])
    assert by_key["coverage"].status == "FAIL"
    assert "equal on 1" in by_key["coverage"].value
    assert "lower on 1" in by_key["coverage"].value


def test_summarize_unsupported_claim_and_slow_latency_fail() -> None:
    assert _summary([_jd(unsupported_claims=["b1: numbers [9] not in source"])])[
        "claims"
    ].status == ("FAIL")
    assert _summary([_jd(total_s=45.0)])["latency"].status == "FAIL"


def test_summarize_verifier_fails_on_any_false_negative() -> None:
    result = m.EvalResult("fake", None, [_jd()], _verifier_eval(tp=2, fn=1))
    assert {x.key: x.status for x in m.summarize(result)}["verifier"] == "FAIL"


def test_summarize_errored_jd_fails_per_jd_metrics() -> None:
    by_key = _summary([_jd("ok"), _failed_jd()])
    for key in ("latency", "claims", "ats"):
        assert by_key[key].status == "FAIL", key
        assert any("bad" in n for n in by_key[key].notes)


def test_summarize_edits_tracked_without_usage_data() -> None:
    assert _summary([_jd()])["edits"].status == "TRACKED"
    assert _summary([_jd()], m.EditStats(0, 0.0, 0))["edits"].status == "TRACKED"


def test_summarize_edits_threshold() -> None:
    assert _summary([_jd()], m.EditStats(4, 2.99, 5))["edits"].status == "PASS"
    assert _summary([_jd()], m.EditStats(4, 3.0, 5))["edits"].status == "FAIL"


def test_summarize_callback_not_measurable() -> None:
    assert _summary([_jd()])["callback"].status == "N/A"


def test_result_to_json_includes_verifier_rates() -> None:
    result = m.EvalResult("fake", None, [_jd()], _verifier_eval(tp=1, fn=1, tn=2))
    data = result.to_json()
    assert data["verifier"]["recall"] == 0.5
    assert data["verifier"]["false_positive_rate"] == 0.0


# ---- DB-backed -------------------------------------------------------------------------------


@pytest.fixture
def eval_client(db_client: TestClient) -> TestClient:
    return m.use_provider(db_client, FakeProvider)


@pytest.mark.db
def test_run_eval_with_fake_provider(eval_client: TestClient) -> None:
    result = m.run_eval(
        eval_client, provider="fake", names=["ml_engineer_intern", "analytics_engineer"]
    )
    assert [r.jd for r in result.jds] == ["ml_engineer_intern", "analytics_engineer"]
    assert {r.source for r in result.jds} == {"fixtures", "eval"}
    for r in result.jds:
        assert r.error is None, r.error
        assert r.unsupported_claims == []
        assert r.ats_sections_missing == 0
        assert r.ats_missing == 0 and r.ats_out_of_order == 0
        assert r.ats_sections_expected > 0
        assert r.pages == 1
    assert {x.key for x in result.metrics} >= {"latency", "claims", "ats", "edits"}
    statuses = {x.key: x.status for x in result.metrics}
    assert statuses["claims"] == "PASS" and statuses["ats"] == "PASS"


def _tailor(client: TestClient, profile: dict[str, Any]) -> tuple[str, list[str]]:
    job = client.post("/jobs/analyze", json={"jd_text": m.eval_set(["ml_engineer_intern"])[0].text})
    assert job.status_code == 200
    tailored = client.post(
        "/tailor", json={"profile_id": profile["id"], "job_id": job.json()["job_id"]}
    )
    assert tailored.status_code == 200, tailored.text
    body = tailored.json()
    resume = TailoredResume.model_validate(body["resume"])
    ids = [b.source_bullet_id for _, _, b in resume.iter_bullets()]
    assert len(ids) >= 3
    return str(body["tailored_id"]), ids


@pytest.mark.db
def test_edit_stats_counts_only_latest_rejections(
    eval_client: TestClient, db_session: Session
) -> None:
    assert m.edit_stats(db_session) == m.EditStats(0, 0.0, 0)

    profile = acc.create_profile(eval_client, acc.profile_large())
    tailored_id, ids = _tailor(eval_client, profile)
    first, second, third = ids[:3]
    for decisions in (
        [(first, "reject"), (second, "reject"), (third, "accept")],
        [(first, "accept")],  # overrides the first reject
    ):
        response = eval_client.post(
            f"/tailored/{tailored_id}/decisions",
            json={"decisions": [{"target_id": t, "decision": d} for t, d in decisions]},
        )
        assert response.status_code == 200, response.text

    stats = m.edit_stats(db_session)
    assert stats.reviewed_resumes == 1
    assert stats.mean_rejections == 1.0  # only `second` is still rejected
    assert stats.max_rejections == 1
    assert m.tailored_count(db_session) == 1
