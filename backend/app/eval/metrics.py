"""Evaluation harness against the PRD success metrics (PRD "Success metrics").

Builds on :mod:`app.eval.acceptance`: every JD goes through the HTTP API (analyze, tailor, PDF
download) with the chosen provider. Nothing here raises on a missed target: results carry the
numbers, and :func:`summarize` turns them into pass/fail rows against the MVP and v1.2 targets.
"""

import json
import math
import statistics
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api import jobs
from app.eval import acceptance as acc
from app.eval import measure
from app.eval.original import describe, generic_one_page
from app.eval.unchanged import resume_from_profile
from app.grounding.ids import assign_missing_ids
from app.grounding.skills_vocab import SkillVocab
from app.match.coverage import score_tailored
from app.render.ats import AtsReport, ats_check, docx_ats_check
from app.render.typst import count_pages
from app.schemas.jd import JDAnalysis
from app.schemas.profile import MasterProfile
from app.schemas.tailored import check_citations

REPO_DIR = acc.BACKEND_DIR.parent
CORPUS_PATH = REPO_DIR / "eval" / "corpus.json"
TEMPLATES = ("classic", "modern", "compact")
PROVIDERS = ("fake", "anthropic", "ollama")

MVP_SECONDS = 60.0
V12_SECONDS = 30.0
MVP_COVERAGE_FRACTION = 0.8
"""PRD MVP target: higher on 8 of 10 test JDs, applied as a fraction to the fixture JDs."""
V12_COVERAGE_FRACTION = 0.9
MIN_PRECISION = acc.MIN_PRECISION
MIN_RECALL = acc.MIN_RECALL

Outcome = Literal["higher", "tie", "lower", "n/a"]
Status = Literal["PASS", "FAIL", "N/A"]


# ---- corpus ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class CorpusEntry:
    id: str
    source: Literal["fixture", "eval"]
    path: str
    category: str
    golden: tuple[str, ...]
    text: str


def load_corpus(
    path: Path = CORPUS_PATH, repo_dir: Path = REPO_DIR, only: Sequence[str] | None = None
) -> list[CorpusEntry]:
    """Read ``eval/corpus.json``. Fixture entries take golden labels from ``expected.json``."""
    manifest = json.loads(path.read_text("utf-8"))
    fixture_golden = acc.golden()
    entries: list[CorpusEntry] = []
    for item in manifest["jds"]:
        if only is not None and item["id"] not in only:
            continue
        golden = item.get("golden_must_haves") or fixture_golden.get(item["id"])
        if not golden:
            raise ValueError(f"no golden must-haves for {item['id']}")
        text = (repo_dir / item["path"]).read_text("utf-8")
        entries.append(
            CorpusEntry(
                id=item["id"],
                source=item["source"],
                path=item["path"],
                category=item["category"],
                golden=tuple(golden),
                text=text,
            )
        )
    return entries


# ---- pure metric functions -------------------------------------------------------------------


def percentile(values: Sequence[float], pct: float) -> float:
    """Linear-interpolated percentile (``pct`` in 0-100); 0.0 for no values."""
    ordered = sorted(values)
    if not ordered:
        return 0.0
    rank = (len(ordered) - 1) * pct / 100
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (rank - low)


def timing_summary(values: Sequence[float]) -> dict[str, float]:
    return {
        "n": float(len(values)),
        "p50": round(statistics.median(values), 3) if values else 0.0,
        "p95": round(percentile(values, 95), 3),
        "max": round(max(values), 3) if values else 0.0,
    }


def coverage_outcome(original: float | None, tailored: float | None) -> Outcome:
    """Compare must-have coverage; ``n/a`` when either side has no must-haves to score."""
    if original is None or tailored is None:
        return "n/a"
    if tailored > original:
        return "higher"
    return "tie" if tailored == original else "lower"


def tie_reason(original: float | None, tailored: float | None, ceiling: float | None = None) -> str:
    """Why a tie happened. ``ceiling`` is the coverage of the whole master profile: the best any
    selection from it could reach."""
    if original is None or tailored is None or original != tailored:
        return ""
    if tailored >= 100.0:
        return "both resumes already cover every must-have (nothing to improve)"
    if tailored == 0.0:
        return "neither resume covers any must-have (the profile lacks the skills)"
    if ceiling is not None and tailored >= ceiling:
        return (
            "the original already reaches the master profile's ceiling; the remaining "
            "must-haves are not evidenced anywhere in the profile"
        )
    return (
        "below the master-profile ceiling: the one-page tailored resume omits evidence "
        "that the full master profile contains"
    )


def precision_recall(expected: Iterable[str], got: Iterable[str]) -> tuple[float, float]:
    """Precision and recall of ``got`` against ``expected`` (both canonical skill names).

    An empty golden set is a corpus error, not a perfect recall: it raises ``ValueError``.
    """
    want, have = set(expected), set(got)
    if not want:
        raise ValueError("golden skill set is empty: every corpus entry needs a golden label")
    hits = want & have
    recall = len(hits) / len(want)
    precision = len(hits) / len(have) if have else 0.0
    return precision, recall


def rate_pass(outcomes: Sequence[Outcome], fraction: float, *, minimum: int | None = None) -> bool:
    """True when ``higher`` covers at least ``fraction`` of *all* the JDs.

    The denominator is every outcome: ``n/a`` (nothing to score) counts as not higher, so it
    cannot be dropped to inflate the rate. ``minimum`` overrides the count needed
    (``ceil(fraction * n)`` by default). No outcomes means no evidence, so the rule fails.
    """
    if not outcomes:
        return False
    needed = math.ceil(round(fraction * len(outcomes), 9)) if minimum is None else minimum
    return sum(o == "higher" for o in outcomes) >= needed


def time_pass(max_seconds: float, limit: float, n: int) -> bool:
    return n > 0 and max_seconds < limit


# ---- per-JD evaluation -----------------------------------------------------------------------


@dataclass
class AtsOutcome:
    ok: bool
    checked: int
    missing: int
    out_of_order: int
    detail: str = ""


@dataclass
class JDResult:
    entry: CorpusEntry
    total_s: float
    analyze_s: float
    tailor_s: float
    pdf_s: float
    unsupported: list[str]
    citation_problems: list[str]
    original_coverage: float | None
    """Derived generic one-page original (:mod:`app.eval.original`), measured with tags."""
    tailored_coverage: float | None
    ceiling_coverage: float | None
    """The whole master profile, measured the same way: the best any selection can reach."""
    untagged_original: float | None
    """Ablation: same original and tailored resumes, bullet text and listed skills only."""
    untagged_tailored: float | None
    previous_original: float | None
    """Previous method: ``profile_sample.json`` vs the app's tailored score, no tags."""
    previous_tailored: float | None
    precision: float
    recall: float
    missing_skills: list[str]
    extra_skills: list[str]
    ats: dict[str, AtsOutcome]
    pages: int
    bullets: int
    ceiling_gaps: list[str] = field(default_factory=list)
    """Must-haves the whole master profile does not fully cover (no selection can)."""
    bullets_only_original: float | None = None
    """The original without listed skills (no skills section, no project technologies)."""
    unresolved_sources: list[str] = field(default_factory=list)
    """Tailored ``source_bullet_id`` values not in the master profile (no tags counted)."""

    @property
    def outcome(self) -> Outcome:
        return coverage_outcome(self.original_coverage, self.tailored_coverage)

    @property
    def untagged_outcome(self) -> Outcome:
        return coverage_outcome(self.untagged_original, self.untagged_tailored)

    @property
    def previous_outcome(self) -> Outcome:
        return coverage_outcome(self.previous_original, self.previous_tailored)

    @property
    def unsupported_total(self) -> int:
        return len(self.unsupported) + len(self.citation_problems)


def _ats_outcome(report: AtsReport) -> AtsOutcome:
    return AtsOutcome(
        ok=report.ok,
        checked=report.checked,
        missing=len(report.missing),
        out_of_order=len(report.out_of_order),
    )


def _download(client: TestClient, url: str) -> bytes | str:
    response = client.get(url)
    if response.status_code != 200:
        return f"HTTP {response.status_code}: {response.text[:120]}"
    return bytes(response.content)


def ats_outcomes(client: TestClient, run: acc.PipelineRun) -> dict[str, AtsOutcome]:
    """Re-extract the PDF in every template and the DOCX; a failed download is a failed check."""
    out: dict[str, AtsOutcome] = {}
    resume = run.resume
    for template in TEMPLATES:
        body = _download(client, f"/tailored/{run.tailored_id}/pdf?template={template}")
        key = f"pdf:{template}"
        if isinstance(body, str):
            out[key] = AtsOutcome(False, 0, 0, 0, body)
        else:
            out[key] = _ats_outcome(ats_check(body, resume))
    docx = _download(client, f"/tailored/{run.tailored_id}/docx")
    if isinstance(docx, str):
        out["docx"] = AtsOutcome(False, 0, 0, 0, docx)
    else:
        out["docx"] = _ats_outcome(docx_ats_check(docx, resume))
    return out


def _must_have_coverage(client: TestClient, url: str) -> float | None:
    response = client.get(url)
    if response.status_code != 200:
        raise AssertionError(f"GET {url} -> {response.status_code}: {response.text[:200]}")
    value = response.json()["must_have_coverage"]
    return None if value is None else float(value)


def _unchanged_coverage(profile: dict[str, Any], analysis: JDAnalysis) -> float | None:
    """Must-have coverage of a stored profile shown as an unchanged resume (``score_tailored``)."""
    master = assign_missing_ids(MasterProfile.model_validate(profile["current_version"]["data"]))
    return score_tailored(resume_from_profile(master), analysis).must_have_coverage


def stored_master(profile: dict[str, Any]) -> MasterProfile:
    """The stored profile's data with every ID assigned."""
    return assign_missing_ids(MasterProfile.model_validate(profile["current_version"]["data"]))


def evaluate_jd(
    client: TestClient,
    entry: CorpusEntry,
    sample_profile: dict[str, Any],
    master_profile: dict[str, Any],
) -> JDResult:
    """Run one JD end to end and gather every metric input."""
    run = acc.run_pipeline(client, master_profile, entry.id, text=entry.text, max_pages=1)
    master = MasterProfile.model_validate(master_profile["current_version"]["data"])
    unsupported = acc.bullet_problems(run.resume, master)
    citations = check_citations(run.resume, master)

    # One scorer for all three (app.eval.measure): what each resume shows plus the tags of the
    # profile bullets it contains. The original is the generic one-page subset of the master.
    analysis = JDAnalysis.model_validate(run.analysis)
    full = stored_master(master_profile)
    original_resume = resume_from_profile(generic_one_page(full))
    original = measure.must_have_coverage(original_resume, analysis, full)
    tailored = measure.must_have_coverage(run.resume, analysis, full)
    ceiling_report = measure.measure_report(resume_from_profile(full), analysis, full)
    ceiling = ceiling_report.must_have_coverage
    untagged_original = measure.must_have_coverage(original_resume, analysis, full, tags=False)
    bullets_only_original = measure.must_have_coverage(
        measure.bullets_only(original_resume), analysis, full
    )
    untagged_tailored = measure.must_have_coverage(run.resume, analysis, full, tags=False)
    # Previous method, kept for comparison: profile_sample.json vs the app's tailored score.
    previous_original = _unchanged_coverage(sample_profile, analysis)
    previous_tailored = _must_have_coverage(client, f"/tailored/{run.tailored_id}/match")

    vocab = SkillVocab.default()
    expected = {vocab.canonical(s) or s for s in entry.golden}
    got = acc.must_have_skills(run.analysis)
    precision, recall = precision_recall(expected, got)

    ats = ats_outcomes(client, run)
    return JDResult(
        entry=entry,
        total_s=run.total_s,
        analyze_s=run.analyze_s,
        tailor_s=run.tailor_s,
        pdf_s=run.pdf_s,
        unsupported=unsupported,
        citation_problems=citations,
        original_coverage=original,
        tailored_coverage=tailored,
        ceiling_coverage=ceiling,
        untagged_original=untagged_original,
        untagged_tailored=untagged_tailored,
        previous_original=previous_original,
        previous_tailored=previous_tailored,
        precision=precision,
        recall=recall,
        missing_skills=sorted(expected - got),
        extra_skills=sorted(got - expected),
        ats=ats,
        pages=count_pages(run.pdf),
        bullets=sum(1 for _ in run.resume.iter_bullets()),
        ceiling_gaps=measure.uncovered_must_haves(ceiling_report),
        bullets_only_original=bullets_only_original,
        unresolved_sources=measure.unresolved_sources(run.resume, full),
    )


def configure_provider(client: TestClient, provider: str) -> TestClient:
    """``fake`` is the offline provider. ``anthropic`` / ``ollama`` use the app's own settings
    (``RT_ANTHROPIC_MODEL``, ``RT_OLLAMA_*``, ``ANTHROPIC_API_KEY``) and fail fast if they are
    unavailable."""
    if provider not in PROVIDERS:
        raise ValueError(f"unknown provider '{provider}' (expected one of {', '.join(PROVIDERS)})")
    if provider == "fake":
        return acc.configure(client)
    from app.core.config import Settings
    from app.llm.registry import get_provider

    chosen = get_provider(Settings(llm_provider=provider))
    overrides = client.app.dependency_overrides  # type: ignore[attr-defined]
    overrides[jobs.provider_dep] = lambda: chosen
    overrides[jobs.rate_limit_dep] = lambda: None
    return client


@dataclass
class EvalResult:
    provider: str
    results: list[JDResult] = field(default_factory=list)
    original: str = ""
    """What the original resume contains (:func:`app.eval.original.describe`)."""


def run_eval(
    client: TestClient, entries: Sequence[CorpusEntry], provider: str = "fake"
) -> EvalResult:
    """Evaluate every entry. The tailored resume is built from ``profile_large.json``
    (max_pages=1); the original is its generic one-page subset (:mod:`app.eval.original`).
    ``profile_sample.json`` is only used for the previous-method comparison."""
    configure_provider(client, provider)
    sample = acc.create_profile(client, acc.profile_sample())
    master = acc.create_profile(client, acc.profile_large())
    return EvalResult(
        provider=provider,
        results=[evaluate_jd(client, e, sample, master) for e in entries],
        original=describe(generic_one_page(stored_master(master))),
    )


# ---- summary against the PRD table -----------------------------------------------------------


@dataclass
class MetricRow:
    name: str
    mvp_target: str
    v12_target: str
    result: str
    mvp: Status
    v12: Status
    prd: bool = True
    """False for metrics that are not in the PRD table (they never decide the exit code)."""


def _status(ok: bool) -> Status:
    return "PASS" if ok else "FAIL"


def coverage_counts(
    results: Sequence[JDResult], method: Literal["current", "untagged", "previous"] = "current"
) -> dict[str, int]:
    counts = {"higher": 0, "tie": 0, "lower": 0, "n/a": 0}
    for r in results:
        outcome = {
            "current": r.outcome,
            "untagged": r.untagged_outcome,
            "previous": r.previous_outcome,
        }[method]
        counts[outcome] += 1
    return counts


def _counts_text(counts: dict[str, int], n: int) -> str:
    return (
        f"higher on {counts['higher']}/{n} ({counts['tie']} ties, {counts['lower']} lower, "
        f"{counts['n/a']} n/a)"
    )


def summarize(
    results: Sequence[JDResult], tracked: dict[str, Any] | None = None
) -> list[MetricRow]:
    n = len(results)
    totals = [r.total_s for r in results]
    stats = timing_summary(totals)
    time_result = f"p50 {stats['p50']} s, p95 {stats['p95']} s, max {stats['max']} s (n={n})"

    unsupported = sum(r.unsupported_total for r in results)
    unsupported_ok = n > 0 and unsupported == 0

    outcomes = [r.outcome for r in results]
    fixtures = [r.outcome for r in results if r.entry.source == "fixture"]
    counts = coverage_counts(results)
    fixture_higher = sum(o == "higher" for o in fixtures)
    previous = coverage_counts(results, "previous")
    previous_fixtures = sum(
        r.previous_outcome == "higher" for r in results if r.entry.source == "fixture"
    )
    coverage_result = (
        _counts_text(counts, n)
        + "; original-10 fixtures: "
        + (
            f"{fixture_higher}/{len(fixtures)}"
            if fixtures
            else "none in this run (MVP row cannot pass)"
        )
        + f". Previous method: {_counts_text(previous, n)}"
        + (f"; fixtures {previous_fixtures}/{len(fixtures)}" if fixtures else "")
    )

    formats = [f for r in results for f in r.ats.values()]
    ats_ok = sum(f.ok for f in formats)
    ats_all = n > 0 and ats_ok == len(formats)
    checked = sum(f.checked for f in formats)
    lost = sum(f.missing + f.out_of_order for f in formats)
    ats_result = (
        f"{ats_ok}/{len(formats)} resume-format checks ok; {checked - lost}/{checked} items"
    )

    precision = statistics.mean(r.precision for r in results) if results else 0.0
    recall = statistics.mean(r.recall for r in results) if results else 0.0
    analysis_ok = n > 0 and precision >= MIN_PRECISION and recall >= MIN_RECALL

    rows = [
        MetricRow(
            "Time from pasted JD to downloadable PDF (max)",
            f"< {MVP_SECONDS:.0f} s",
            f"< {V12_SECONDS:.0f} s",
            time_result,
            _status(time_pass(stats["max"], MVP_SECONDS, n)),
            _status(time_pass(stats["max"], V12_SECONDS, n)),
        ),
        MetricRow(
            "Unsupported claims in final output (before user review)",
            "0",
            "0",
            f"{unsupported} across {n} resumes",
            _status(unsupported_ok),
            _status(unsupported_ok),
        ),
        MetricRow(
            "Must-have JD coverage vs original resume",
            "higher on 8 of 10 test JDs",
            "higher on 90% of eval set",
            coverage_result,
            _status(bool(fixtures) and rate_pass(fixtures, MVP_COVERAGE_FRACTION)),
            _status(rate_pass(outcomes, V12_COVERAGE_FRACTION)),
        ),
        MetricRow(
            "ATS re-extraction success (PDF x3 templates + DOCX)",
            "100%",
            "100%",
            ats_result,
            _status(ats_all),
            _status(ats_all),
        ),
        MetricRow(
            "JD analysis precision / recall vs golden labels (mean)",
            f">= {MIN_PRECISION:.2f} / {MIN_RECALL:.2f} (acceptance AC3)",
            "no PRD target",
            f"precision {precision:.2f}, recall {recall:.2f}",
            _status(analysis_ok),
            "N/A",
            prd=False,
        ),
    ]
    rows.append(
        MetricRow(
            "User edits per tailored resume",
            "Tracked",
            "< 3 on average",
            _tracked_edits(tracked),
            "N/A",
            "N/A",
        )
    )
    rows.append(
        MetricRow(
            "Interview callback rate (self-reported)",
            "Tracked",
            "Tracked against untailored baseline",
            _tracked_applications(tracked),
            "N/A",
            "N/A",
        )
    )
    return rows


def _tracked_edits(tracked: dict[str, Any] | None) -> str:
    base = (
        "N/A offline; tracked in app (bullet edits in `tailored_edits`, rejected suggestions "
        "in `tailored_decisions`)"
    )
    if not tracked or not tracked.get("tailored_resumes"):
        return base + "; no resumes in the database"
    return (
        f"{base}; database: {tracked.get('edits', 0)} edits and {tracked['rejects']} rejects "
        f"over {tracked['tailored_resumes']} tailored resumes "
        f"({tracked.get('edits_per_resume', 0.0):.2f} edits, "
        f"{tracked['rejects_per_resume']:.2f} rejects per resume)"
    )


def _tracked_applications(tracked: dict[str, Any] | None) -> str:
    base = "N/A offline; tracked in app (applications by status)"
    if not tracked or not tracked.get("applications"):
        return base + "; no applications in the database"
    by_status = ", ".join(f"{k}: {v}" for k, v in sorted(tracked["applications"].items()))
    return f"{base}; database: {by_status}"


def exit_code(rows: Sequence[MetricRow]) -> int:
    """Non-zero only when a PRD metric misses its MVP target."""
    return 1 if any(r.prd and r.mvp == "FAIL" for r in rows) else 0


# ---- tracked-in-app metrics ------------------------------------------------------------------


def tracked_in_app(session: Session) -> dict[str, Any]:
    """Counts of in-app signals (offline stand-ins for edits per resume and callback rate)."""
    from app.db.models import Application, TailoredDecision, TailoredEdit
    from app.db.models import TailoredResume as TailoredRow

    resumes = session.scalar(select(func.count()).select_from(TailoredRow)) or 0
    edits = (
        session.scalar(
            select(func.count()).select_from(TailoredEdit).where(TailoredEdit.text.is_not(None))
        )
        or 0
    )
    rejects = (
        session.scalar(
            select(func.count())
            .select_from(TailoredDecision)
            .where(TailoredDecision.decision == "reject")
        )
        or 0
    )
    statuses = dict(
        session.execute(select(Application.status, func.count()).group_by(Application.status)).all()
    )
    return {
        "tailored_resumes": resumes,
        "edits": edits,
        "edits_per_resume": edits / resumes if resumes else 0.0,
        "rejects": rejects,
        "rejects_per_resume": rejects / resumes if resumes else 0.0,
        "applications": {str(k): int(v) for k, v in statuses.items()},
    }


# ---- markdown report -------------------------------------------------------------------------

LIMITATIONS = [
    "**Synthetic data.** The 20 JDs are invented (10 in `backend/tests/fixtures/jds/`, 10 in "
    "`eval/jds/`), and both resumes are one fictional person: the tailored resume is selected "
    "from `profile_large.json` (the master profile) and the original is a fixed generic "
    "one-page subset of it (`app/eval/original.py`). The comparison therefore measures how much "
    "JD-specific selection beats one generic selection from the same profile, not how real "
    "users' own resumes behave; a real original may be worded differently from the master "
    "profile or contain things it lacks. Rows where the JD yields no scorable must-have are "
    "`n/a` and count as not higher.",
    "**Original resume construction.** The original is derived from the master profile without "
    "looking at any JD: no summary (it is not coverage evidence, and with it the default "
    "template runs onto a second page); the 3 most recent experience entries (by end date, ongoing "
    "first) with their first 3 bullets; the 2 most recent projects with their first 2 bullets; "
    "every skill group (the tailored resume lists all of them too); education with its first "
    "bullet; publications. Bullets keep the profile's own order, i.e. the candidate's own "
    "priority. It renders on one page and every bullet is copied verbatim from the master "
    "profile (both are tested). The counts (3/3, 2/2, 1) are a judgement of a typical student "
    "one-page resume, chosen once and not tuned per JD; a different but equally reasonable "
    "choice would move individual rows. The previous original, `profile_sample.json`, was not a "
    "subset of the master profile (two of its bullets and one project are not in it), so it is "
    "no longer used as the original. Switching to the subset did not remove the ties: they come "
    "from must-haves the master profile itself does not evidence.",
    "**Fake provider.** With `--provider fake`, JD analysis is heuristic and tailoring is "
    "extractive, with no network latency and no rephrasing, so timings exclude LLM latency and "
    "the unsupported-claims count says nothing about a live model's rewording. Run with "
    "`--provider anthropic` or `--provider ollama` (explicitly configured) for those.",
    "**Agent-written labels.** Golden must-have skills (`backend/tests/fixtures/jds/expected.json` "
    "and `eval/corpus.json`) were labelled by an agent reading each JD, not by a person, and only "
    "cover skills in the built-in vocabulary (see `vocab_gaps` in `eval/corpus.json`).",
    "**Coverage is a proxy.** Must-have coverage uses the app's evidence rules "
    "(`app.match.coverage`: listed skills, skills found in bullet text, BM25 text similarity) "
    "through one measurement scorer (`app/eval/measure.py`) for the original, the tailored "
    "resume and the master profile (the latter two shown as unchanged resumes), with one "
    "vocabulary (built-in plus every skill the master profile names). The scorer can still "
    "disagree with a recruiter or a real ATS keyword filter.",
    "**Tag counting (measurement only).** A bullet's skill tags in the master profile count as "
    "evidence when, and only when, that bullet is in the resume being scored: for the tailored "
    "resume, the cited source bullet of each bullet present in the output; for the original and "
    "the master profile, their own bullets. Tags also add their words to the bullet's text for "
    "BM25. This credits a skill a bullet demonstrates without naming it (e.g. a drift-monitoring "
    "bullet tagged `MLOps`), which a reader may or may not infer; it does not change what "
    "the tailored resume says - the grounding policy still forbids stating a skill the source "
    "bullet does not support, and the skills section is not extended with tag-only skills. "
    "With a live LLM a rewritten bullet that cites a tagged source still gets the tag's credit "
    "even if the rewrite drops the word. The `No tags` columns show the same comparison without "
    "tags, and the `Previous` columns the old method (`profile_sample.json` vs the app's "
    "`/tailored/{id}/match` score, no tags).",
    "**Unsupported-claims scope.** The count sums two checks. Bullets: every number and every "
    "known tool/skill in a tailored bullet must appear in its source bullet "
    "(`acceptance.bullet_problems`). Summary and citations: `check_citations` verifies each "
    "bullet's and the summary's source IDs, that a summary other than the profile's own is "
    "grounded (numbers and skills) and extractive (each sentence a closed-allowlist rephrase of "
    "a cited source sentence), and the structural invariants of the resume. This count does not "
    "re-check other wording of a rephrased bullet (for example a changed verb or scope): the "
    "verifier's closed-vocabulary rephrase check (`app/grounding/rephrase.py`) handles that "
    "during tailoring, and meaning changes through words that check treats as interchangeable "
    "are not detected. The fake provider only swaps leading verbs (`app/tailor/fake_handler.py`).",
    "**Metrics not measurable offline.** User edits per tailored resume and interview callback "
    "rate need real usage; the figures shown come from whatever the configured database holds "
    "(this harness rolls back its own writes).",
    "**PRD wording.** The MVP coverage target (8 of 10 test JDs) is applied to the 10 original "
    "fixture JDs (it fails if the run has none); the v1.2 target (90%) to the whole corpus. In "
    "both, `n/a` outcomes stay in the denominator. The timing and unsupported-claims "
    "rows are judged on the worst JD (max), the strictest reading.",
]


def coverage_analysis(results: Sequence[JDResult]) -> list[str]:
    """Root-cause notes: the master-profile column is the ceiling for any selection from it."""
    scorable = [r for r in results if r.outcome != "n/a"]
    at_ceiling = [
        r
        for r in scorable
        if r.outcome in ("tie", "lower")
        and r.ceiling_coverage is not None
        and r.original_coverage is not None
        and r.original_coverage >= r.ceiling_coverage
    ]
    gap = [
        r
        for r in scorable
        if r.outcome != "higher"
        and r.tailored_coverage is not None
        and r.ceiling_coverage is not None
        and r.tailored_coverage < r.ceiling_coverage
    ]
    lines = ["Coverage analysis:", ""]
    lines.append(
        f"- {len(at_ceiling)} of {len(scorable)} scorable JDs were not improved because the "
        "original resume already reaches the master profile's coverage: tailoring cannot add "
        "must-have evidence the profile does not contain (typically requirements such as years "
        "of experience, degrees, statistics or domain knowledge, which no skill bullet backs; "
        "listed per tie above)."
    )
    if at_ceiling:
        by_bullets = [
            r
            for r in at_ceiling
            if r.bullets_only_original is not None
            and r.ceiling_coverage is not None
            and r.bullets_only_original >= r.ceiling_coverage
        ]
        needs_skills = [r for r in at_ceiling if r not in by_bullets]
        lines.append(
            f"- Of those {len(at_ceiling)}, the original's bullets alone (no skills section, no "
            f"project technologies) reach the ceiling on {len(by_bullets)}; on "
            f"{len(needs_skills)} the listed skills, shown in full on both resumes, are needed"
            + (": " + ", ".join(r.entry.id for r in needs_skills) + "." if needs_skills else ".")
        )
        lines.append(
            "- Interpretation (not measured): on these JDs the master profile holds no evidence "
            "beyond the generic one-page original, so a broader master profile or JDs closer to "
            "it, rather than a different measurement, would be needed to break the ties."
        )
    methods = (
        ("scoring without tags", "untagged_outcome"),
        ("previous method", "previous_outcome"),
    )
    for label, attr in methods:
        changed = [r for r in scorable if getattr(r, attr) != r.outcome]
        if changed:
            names = ", ".join(
                f"{r.entry.id} ({_OUTCOME_CELL[getattr(r, attr)]} -> {_OUTCOME_CELL[r.outcome]})"
                for r in changed
            )
            lines.append(f"- Outcome changed compared with the {label}: {names}.")
    if gap:
        names = ", ".join(
            f"{r.entry.id} ({_fmt(r.tailored_coverage)}% vs {_fmt(r.ceiling_coverage)}%)"
            for r in gap
        )
        lines.append(
            f"- {len(gap)} JDs, not improved, fall short of the master-profile ceiling: {names}. "
            "The master-profile column is the whole profile shown unchanged, so the one-page "
            "budget (or the selection) left out evidence it contains."
        )
    return lines


def _table(headers: list[str], rows: list[list[Any]]) -> list[str]:
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    lines += ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]
    return lines


_OUTCOME_CELL: dict[Outcome, str] = {"higher": "yes", "tie": "tie", "lower": "no", "n/a": "n/a"}


def _clip(text: str, limit: int = 70) -> str:
    text = " ".join(text.split()).replace("|", "/")
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _fmt(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1f}"


def render_report(
    result: EvalResult,
    rows: Sequence[MetricRow],
    *,
    date: str,
    commit: str,
) -> str:
    res = result.results
    fixtures = sum(r.entry.source == "fixture" for r in res)
    lines = [
        "# Evaluation report (PRD success metrics)",
        "",
        "Generated by `backend/scripts/eval_report.py` (do not edit by hand).",
        "",
        f"- Date: {date}",
        f"- Commit: `{commit}`",
        f"- Provider: {result.provider}"
        + (" (offline, deterministic; no LLM API key)" if result.provider == "fake" else ""),
        f"- Corpus: {len(res)} job descriptions ({fixtures} from `backend/tests/fixtures/jds/`, "
        f"{len(res) - fixtures} from `eval/jds/`), listed in `eval/corpus.json`",
        "- Tailored resume: selected from `profile_large.json` (master profile), max_pages=1. "
        "Original resume: its fixed generic one-page subset (`app/eval/original.py`, no JD "
        f"input): {result.original or 'n/a'}",
        "- Coverage: one measurement scorer for original, tailored and master profile "
        "(`app/eval/measure.py`: what the resume shows plus the skill tags of the bullets it "
        "contains); see Limitations",
        "",
        "## Summary",
        "",
    ]
    lines += _table(
        ["Metric", "MVP target", "v1.2 target", "Result", "MVP", "v1.2"],
        [[r.name, r.mvp_target, r.v12_target, r.result, r.mvp, r.v12] for r in rows],
    )

    lines += ["", "## Time from JD submit to PDF download", ""]
    lines += _table(
        ["JD", "Total s", "Analyze s", "Tailor s", "PDF s", "Pages", "Bullets"],
        [
            [
                r.entry.id,
                f"{r.total_s:.3f}",
                f"{r.analyze_s:.3f}",
                f"{r.tailor_s:.3f}",
                f"{r.pdf_s:.3f}",
                r.pages,
                r.bullets,
            ]
            for r in res
        ],
    )

    lines += ["", "## Unsupported claims (before user review)", ""]
    lines += [
        "Checked: bullets (numbers and known tools/skills must come from the source bullet) and "
        "summary plus citations (`check_citations`: source IDs, grounded and extractive summary, "
        "resume invariants). Other rewordings are not detected.",
        "",
    ]
    lines += _table(
        ["JD", "Bullet numbers/tools not in source bullet", "check_citations problems"],
        [[r.entry.id, len(r.unsupported), len(r.citation_problems)] for r in res],
    )
    for r in res:
        for problem in [*r.unsupported, *r.citation_problems]:
            lines.append(f"- {r.entry.id}: {problem}")

    counts = coverage_counts(res)
    lines += ["", "## Must-have coverage: original vs tailored", ""]
    lines += _table(
        [
            "JD",
            "Category",
            "Source",
            "Original %",
            "Tailored %",
            "Master profile %",
            "Tailored > original",
            "No tags: orig / tailored",
            "Previous: orig / tailored",
        ],
        [
            [
                r.entry.id,
                r.entry.category,
                r.entry.source,
                _fmt(r.original_coverage),
                _fmt(r.tailored_coverage),
                _fmt(r.ceiling_coverage),
                _OUTCOME_CELL[r.outcome],
                f"{_fmt(r.untagged_original)} / {_fmt(r.untagged_tailored)} "
                f"({_OUTCOME_CELL[r.untagged_outcome]})",
                f"{_fmt(r.previous_original)} / {_fmt(r.previous_tailored)} "
                f"({_OUTCOME_CELL[r.previous_outcome]})",
            ]
            for r in res
        ],
    )
    untagged = coverage_counts(res, "untagged")
    previous = coverage_counts(res, "previous")
    lines += [
        "",
        f"Higher: {counts['higher']}, ties: {counts['tie']}, lower: {counts['lower']}, "
        f"not scorable (counted as not higher): {counts['n/a']}. These decide the targets.",
        "",
        f"- Without tags (same original and tailored resumes): {_counts_text(untagged, len(res))}.",
        f"- Previous method (`profile_sample.json` as the original, no tags): "
        f"{_counts_text(previous, len(res))}.",
        f"- Tailored bullets citing a source ID not in the master profile (no tags counted): "
        f"{sum(len(r.unresolved_sources) for r in res)}"
        + "".join(
            f"; {r.entry.id}: {', '.join(r.unresolved_sources)}"
            for r in res
            if r.unresolved_sources
        )
        + ".",
    ]
    ties = [r for r in res if r.outcome == "tie"]
    if ties:
        lines += ["", "Ties (reported separately, not counted as higher):", ""]
        lines += [
            f"- {r.entry.id}: {_fmt(r.original_coverage)}% both; "
            f"{tie_reason(r.original_coverage, r.tailored_coverage, r.ceiling_coverage)}"
            + (
                "; those not fully covered: " + "; ".join(f'"{_clip(t)}"' for t in r.ceiling_gaps)
                if r.ceiling_gaps
                else ""
            )
            for r in ties
        ]
    lower = [r for r in res if r.outcome == "lower"]
    if lower:
        lines += ["", "Lower than the original:", ""]
        lines += [
            f"- {r.entry.id}: original {_fmt(r.original_coverage)}%, "
            f"tailored {_fmt(r.tailored_coverage)}%"
            for r in lower
        ]
    lines += ["", *coverage_analysis(res)]

    lines += ["", "## ATS re-extraction", ""]
    keys = ["pdf:classic", "pdf:modern", "pdf:compact", "docx"]
    lines += _table(
        ["JD", *keys],
        [
            [
                r.entry.id,
                *(
                    (
                        f"ok ({r.ats[k].checked})"
                        if r.ats[k].ok
                        else f"FAIL (missing {r.ats[k].missing}, order {r.ats[k].out_of_order}"
                        + (f", {r.ats[k].detail}" if r.ats[k].detail else "")
                        + ")"
                    )
                    for k in keys
                ),
            ]
            for r in res
        ],
    )
    lines += [
        "",
        "Cell values are the number of headings, entry titles, skills and bullets checked.",
    ]

    lines += ["", "## JD analysis vs golden must-have labels", ""]
    lines += _table(
        ["JD", "Precision", "Recall", "Missed", "Extra"],
        [
            [
                r.entry.id,
                f"{r.precision:.2f}",
                f"{r.recall:.2f}",
                ", ".join(r.missing_skills) or "-",
                ", ".join(r.extra_skills) or "-",
            ]
            for r in res
        ],
    )

    lines += ["", "## Limitations", ""]
    lines += [f"- {item}" for item in LIMITATIONS]
    return "\n".join(lines) + "\n"
