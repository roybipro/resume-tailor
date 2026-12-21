"""Eval harness: metric functions on small inputs, plus a two-JD smoke run of the report."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.eval import metrics as m

pytestmark = pytest.mark.db


def test_percentile_interpolates_and_handles_edges() -> None:
    assert m.percentile([], 95) == 0.0
    assert m.percentile([4.0], 95) == 4.0
    assert m.percentile([1, 2, 3, 4], 50) == 2.5
    assert m.percentile([4, 1, 3, 2], 100) == 4
    assert m.percentile(list(range(1, 101)), 95) == pytest.approx(95.05)
    stats = m.timing_summary([1.0, 2.0, 9.0])
    assert stats == {"n": 3.0, "p50": 2.0, "p95": 8.3, "max": 9.0}


def test_coverage_outcome_and_tie_reasons() -> None:
    assert m.coverage_outcome(40.0, 60.0) == "higher"
    assert m.coverage_outcome(60.0, 60.0) == "tie"
    assert m.coverage_outcome(70.0, 60.0) == "lower"
    assert m.coverage_outcome(None, 60.0) == "n/a"
    assert m.coverage_outcome(60.0, None) == "n/a"
    assert "every must-have" in m.tie_reason(100.0, 100.0)
    assert "lacks the skills" in m.tie_reason(0.0, 0.0)
    assert "ceiling" in m.tie_reason(50.0, 50.0, 50.0)
    assert "below the master-profile ceiling" in m.tie_reason(50.0, 50.0, 80.0)
    assert m.tie_reason(40.0, 60.0) == ""
    assert m.not_improved_reason(40.0, 60.0, 80.0) == ""
    assert "ceiling" in m.not_improved_reason(50.0, 50.0, 50.0)
    assert "left out evidence" in m.not_improved_reason(60.0, 50.0, 70.0)
    assert "no scorable must-have" in m.not_improved_reason(None, 50.0)


def test_precision_recall() -> None:
    assert m.precision_recall(["A", "B"], ["A", "B"]) == (1.0, 1.0)
    assert m.precision_recall(["A", "B"], ["A", "C"]) == (0.5, 0.5)
    assert m.precision_recall(["A"], []) == (0.0, 0.0)
    with pytest.raises(ValueError, match="golden"):
        m.precision_recall([], ["A"])


def test_mvp_row_fails_without_fixture_jds() -> None:
    row = next(
        r for r in m.summarize([_result("eval", "higher")]) if r.name.startswith("Must-have")
    )
    assert row.mvp == "FAIL"
    assert "none in this run" in row.result


def test_rate_pass_rules() -> None:
    higher: list[m.Outcome] = ["higher"] * 8 + ["tie", "lower"]
    assert m.rate_pass(higher, m.MVP_COVERAGE_FRACTION)  # 8 of 10
    assert not m.rate_pass(["higher"] * 7 + ["tie"] * 3, m.MVP_COVERAGE_FRACTION)
    assert not m.rate_pass(higher, m.V12_COVERAGE_FRACTION)  # 80% < 90%
    assert m.rate_pass(["higher"] * 18 + ["tie"] * 2, m.V12_COVERAGE_FRACTION)
    # n/a stays in the denominator (counts as not higher); no outcomes means no evidence.
    assert not m.rate_pass(["higher"] * 2 + ["n/a"] * 8, m.MVP_COVERAGE_FRACTION)
    assert not m.rate_pass(["higher", "n/a"], 1.0)
    assert not m.rate_pass(["n/a"], 0.5)
    assert not m.rate_pass([], 0.5)


def _result(source: str, outcome: str, persona: str = "student") -> m.JDResult:
    entry = m.CorpusEntry("x", source, "p", "c", ("Python",), "t", persona)  # type: ignore[arg-type]
    cov = {"higher": (10.0, 20.0), "tie": (10.0, 10.0), "lower": (20.0, 10.0)}[outcome]
    return m.JDResult(
        entry,
        1.0,
        0.1,
        0.1,
        0.1,
        [],
        [],
        cov[0],
        cov[1],
        30.0,
        None,
        None,
        None,
        None,
        1.0,
        1.0,
        [],
        [],
        {},
        1,
        1,
    )


def test_coverage_counts_per_method() -> None:
    result = _result("fixture", "higher")
    result.untagged_original, result.untagged_tailored = 10.0, 10.0
    result.single_original, result.single_tailored = 20.0, 10.0
    assert m.coverage_counts([result])["higher"] == 1
    assert m.coverage_counts([result], "untagged")["tie"] == 1
    assert m.coverage_counts([result], "single")["lower"] == 1
    row = next(r for r in m.summarize([result]) if r.name.startswith("Must-have"))
    assert "Previous single profile (`profile_large.json`): higher on 0/1" in row.result


def test_persona_summaries_apply_prd_thresholds_per_subset() -> None:
    results = [
        _result("fixture", "higher", "student"),
        _result("fixture", "tie", "student"),
        _result("eval", "higher", "switcher"),
    ]
    by = {ps.persona: ps for ps in m.persona_summaries(results)}
    assert list(by) == ["student", "switcher"]
    student = by["student"]
    assert (student.n, student.fixtures, student.fixture_higher) == (2, 2, 1)
    assert student.counts == {"higher": 1, "tie": 1, "lower": 0, "n/a": 0}
    assert (student.mvp, student.v12) == ("FAIL", "FAIL")
    switcher = by["switcher"]
    assert (switcher.mvp, switcher.v12) == ("N/A", "PASS")  # no fixture JDs: MVP line N/A
    assert switcher.single_counts["n/a"] == 1  # single-profile numbers unset in this helper


def test_time_rule_uses_strict_limit() -> None:
    assert m.time_pass(59.9, m.MVP_SECONDS, 3)
    assert not m.time_pass(60.0, m.MVP_SECONDS, 3)
    assert m.time_pass(29.9, m.V12_SECONDS, 1)
    assert not m.time_pass(0.0, m.MVP_SECONDS, 0)


def test_unknown_provider_is_rejected(db_client: TestClient) -> None:
    with pytest.raises(ValueError, match="unknown provider"):
        m.configure_provider(db_client, "gpt")


def test_corpus_manifest_lists_twenty_jds_with_golden_labels() -> None:
    entries = m.load_corpus()
    assert len(entries) == 20
    assert sum(e.source == "fixture" for e in entries) == 10
    assert all(e.golden and e.category for e in entries)
    assert len({e.id for e in entries}) == 20


def test_smoke_report_on_two_jds(db_client: TestClient, tmp_path: Path) -> None:
    entries = m.load_corpus(only=["devops_engineer", "site_reliability_engineer"])
    assert len(entries) == 2
    result = m.run_eval(db_client, entries, "fake")
    assert [r.entry.id for r in result.results] == [e.id for e in entries]
    for r in result.results:
        assert r.unsupported_total == 0
        assert set(r.ats) == {"pdf:classic", "pdf:modern", "pdf:compact", "docx"}
        assert all(a.ok for a in r.ats.values())
        assert r.tailored_coverage is not None and r.ceiling_coverage is not None
        assert r.original_coverage is not None and r.original_coverage <= r.ceiling_coverage
        assert r.single_original is not None and r.single_tailored is not None
        assert r.single_ceiling is not None and r.single_original <= r.single_ceiling
        assert r.single_unsupported == 0
        assert r.persona == "switcher"
        assert r.fixed_original is not None
        assert r.untagged_original is not None and r.untagged_tailored is not None
        assert r.bullets_only_original is not None
        assert r.bullets_only_original <= r.original_coverage
        assert r.unresolved_sources == []

    rows = m.summarize(result.results)
    by_name = {row.name.split(" (")[0]: row for row in rows}
    assert by_name["Time from pasted JD to downloadable PDF"].mvp == "PASS"
    assert by_name["User edits per tailored resume"].mvp == "N/A"
    assert by_name["Interview callback rate"].v12 == "N/A"

    report = m.render_report(result, rows, date="2026-01-01 00:00 UTC", commit="abc1234")
    out = tmp_path / "EVAL.md"
    out.write_text(report, encoding="utf-8")
    text = out.read_text("utf-8")
    for heading in (
        "## Summary",
        "## Must-have coverage",
        "## ATS re-extraction",
        "## Limitations",
    ):
        assert heading in text
    assert "devops_engineer" in text and "`abc1234`" in text
    assert "| Metric | MVP target | v1.2 target | Result | MVP | v1.2 |" in text
    assert "Previous single-profile setup" in text and "generic one-page subset" in text
    assert "### Per persona" in text and "| switcher | 2 |" in text
    assert result.originals.keys() == {"switcher"} and result.original_pages["switcher"] >= 1
    assert "Pairing rule" in text and "Persona profiles" in text
    assert result.original_pages["switcher"] == 1
    assert "Untrimmed orig % (sensitivity)" in text and "{fit_results}" not in text
    assert "Targets are decided on the one-page original" in text
    assert "Tag counting (measurement only)" in text
    assert "citing a source ID not in the master profile (no tags counted): 0." in text


def test_exit_code_depends_only_on_prd_mvp_failures() -> None:
    def row(mvp: m.Status, prd: bool = True) -> m.MetricRow:
        return m.MetricRow("x", "a", "b", "r", mvp, "N/A", prd=prd)

    assert m.exit_code([row("PASS"), row("N/A")]) == 0
    assert m.exit_code([row("PASS"), row("FAIL")]) == 1
    assert m.exit_code([row("FAIL", prd=False)]) == 0


def test_tracked_in_app_counts_empty_database(db_session) -> None:  # type: ignore[no-untyped-def]
    tracked = m.tracked_in_app(db_session)
    assert tracked["rejects_per_resume"] == 0.0
    assert isinstance(tracked["applications"], dict)
    assert set(tracked["callbacks"]) == {"applications_sent", "callbacks", "callback_rate"}


def test_tracked_applications_reports_the_callback_rate() -> None:
    tracked = {
        "applications": {"applied": 2, "rejected": 1, "interviewing": 1},
        "callbacks": {"applications_sent": 4, "callbacks": 2, "callback_rate": 0.5},
    }
    text = m._tracked_applications(tracked)
    assert "applied: 2" in text and "2 callbacks over 4 sent (50%)" in text
