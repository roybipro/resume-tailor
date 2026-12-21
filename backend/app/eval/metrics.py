"""Evaluation harness against the PRD success metrics (PRD "Success metrics").

Builds on :mod:`app.eval.acceptance`: every JD goes through the HTTP API (analyze, tailor, PDF
download) with the chosen provider. Nothing here raises on a missed target: results carry the
numbers, and :func:`summarize` turns them into pass/fail rows against the MVP and v1.2 targets.

Each JD is tailored from the persona master profile it is paired with in ``eval/corpus.json``
(``persona`` per JD, chosen by the rule in ``personas.rule``); the original resume is that
persona's generic one-page subset (:mod:`app.eval.original`). For comparison every JD is also
run the previous way, from the single ``profile_large.json`` master profile.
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

from app.api import deps
from app.eval import acceptance as acc
from app.eval import measure
from app.eval.original import (
    ORIGINAL_TEMPLATE,
    classic_page_count,
    describe,
    fixed_count_original,
    generic_one_page,
)
from app.eval.unchanged import resume_from_profile
from app.grounding.ids import assign_missing_ids
from app.grounding.skills_vocab import SkillVocab
from app.render.ats import AtsReport, ats_check, docx_ats_check
from app.render.typst import count_pages, render_pdf
from app.schemas.jd import JDAnalysis
from app.schemas.profile import MasterProfile
from app.schemas.tailored import check_citations
from app.tailor.selection import MAX_SKILL_ITEMS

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
    persona: str = ""
    """The persona master profile this JD is paired with (``eval/corpus.json``)."""


def _manifest(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(path.read_text("utf-8"))
    return data


def persona_paths(path: Path = CORPUS_PATH) -> dict[str, str]:
    """Persona name -> master profile path (relative to the repo), from the corpus manifest."""
    return dict(_manifest(path)["personas"]["profiles"])


def persona_rule(path: Path = CORPUS_PATH) -> str:
    """The written pairing rule (JD -> persona) recorded in the corpus manifest."""
    return str(_manifest(path)["personas"]["rule"])


def load_persona_profiles(
    path: Path = CORPUS_PATH, repo_dir: Path = REPO_DIR
) -> dict[str, dict[str, Any]]:
    """Every persona master profile named in the manifest, as raw JSON (``POST /profiles``)."""
    return {
        name: json.loads((repo_dir / rel).read_text("utf-8"))
        for name, rel in persona_paths(path).items()
    }


def load_corpus(
    path: Path = CORPUS_PATH, repo_dir: Path = REPO_DIR, only: Sequence[str] | None = None
) -> list[CorpusEntry]:
    """Read ``eval/corpus.json``. Fixture entries take golden labels from ``expected.json``.
    Every entry must name a persona listed in the manifest's ``personas.profiles``."""
    manifest = _manifest(path)
    personas = set(manifest["personas"]["profiles"])
    fixture_golden = acc.golden()
    entries: list[CorpusEntry] = []
    for item in manifest["jds"]:
        if only is not None and item["id"] not in only:
            continue
        golden = item.get("golden_must_haves") or fixture_golden.get(item["id"])
        if not golden:
            raise ValueError(f"no golden must-haves for {item['id']}")
        persona = item.get("persona")
        if persona not in personas:
            raise ValueError(f"{item['id']}: persona {persona!r} is not one of {sorted(personas)}")
        text = (repo_dir / item["path"]).read_text("utf-8")
        entries.append(
            CorpusEntry(
                id=item["id"],
                source=item["source"],
                path=item["path"],
                category=item["category"],
                golden=tuple(golden),
                text=text,
                persona=persona,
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


def not_improved_reason(
    original: float | None, tailored: float | None, ceiling: float | None = None
) -> str:
    """Why the tailored resume is not higher than the original (empty when it is higher)."""
    if original is None or tailored is None:
        return "no scorable must-have in the JD analysis (counted as not higher)"
    if tailored > original:
        return ""
    if tailored == original:
        return tie_reason(original, tailored, ceiling)
    return "the one-page tailored selection left out evidence the original shows" + (
        f" (master-profile ceiling {ceiling:.1f}%)" if ceiling is not None else ""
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
    single_original: float | None
    """Previous setup, same scorer: the generic one-page subset of ``profile_large.json``."""
    single_tailored: float | None
    """Previous setup: tailored from ``profile_large.json`` (max_pages=1) for the same JD."""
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
    single_ceiling: float | None = None
    """Previous setup: the whole ``profile_large.json`` measured the same way."""
    single_unsupported: int = 0
    """Unsupported-claim problems of the previous-setup tailored resume (should stay 0)."""
    fixed_original: float | None = None
    """Sensitivity: the untrimmed fixed-count original (before the fit-to-one-page step)."""

    @property
    def persona(self) -> str:
        return self.entry.persona

    @property
    def outcome(self) -> Outcome:
        return coverage_outcome(self.original_coverage, self.tailored_coverage)

    @property
    def untagged_outcome(self) -> Outcome:
        return coverage_outcome(self.untagged_original, self.untagged_tailored)

    @property
    def fixed_outcome(self) -> Outcome:
        return coverage_outcome(self.fixed_original, self.tailored_coverage)

    @property
    def single_outcome(self) -> Outcome:
        return coverage_outcome(self.single_original, self.single_tailored)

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


def stored_master(profile: dict[str, Any]) -> MasterProfile:
    """The stored profile's data with every ID assigned."""
    return assign_missing_ids(MasterProfile.model_validate(profile["current_version"]["data"]))


@dataclass(frozen=True)
class _Coverage:
    original: float | None
    tailored: float | None
    ceiling: float | None
    ceiling_gaps: list[str]


_ORIGINALS: dict[str, MasterProfile] = {}


def original_of(profile: dict[str, Any]) -> MasterProfile:
    """The generic one-page original of a stored profile (fitting renders PDFs, so it is
    computed once per profile content)."""
    key = json.dumps(profile["current_version"]["data"], sort_keys=True)
    if key not in _ORIGINALS:
        _ORIGINALS[key] = generic_one_page(stored_master(profile))
    return _ORIGINALS[key]


def _coverage(run: acc.PipelineRun, profile: dict[str, Any]) -> _Coverage:
    """Original (generic one-page subset of ``profile``), tailored and ceiling coverage, all
    with the one measurement scorer (:mod:`app.eval.measure`) and ``profile``'s vocabulary."""
    analysis = JDAnalysis.model_validate(run.analysis)
    full = stored_master(profile)
    original = resume_from_profile(original_of(profile))
    ceiling = measure.measure_report(resume_from_profile(full), analysis, full)
    return _Coverage(
        original=measure.must_have_coverage(original, analysis, full),
        tailored=measure.must_have_coverage(run.resume, analysis, full),
        ceiling=ceiling.must_have_coverage,
        ceiling_gaps=measure.uncovered_must_haves(ceiling),
    )


def _unsupported(run: acc.PipelineRun) -> tuple[list[str], list[str]]:
    master = MasterProfile.model_validate(run.profile["current_version"]["data"])
    return acc.bullet_problems(run.resume, master), check_citations(run.resume, master)


def evaluate_jd(
    client: TestClient,
    entry: CorpusEntry,
    master_profile: dict[str, Any],
    single_profile: dict[str, Any],
) -> JDResult:
    """Run one JD end to end and gather every metric input.

    ``master_profile`` is the JD's persona master profile (the measured setup: timings, claims,
    ATS and coverage); ``single_profile`` is ``profile_large.json``, run the same way for the
    previous single-profile comparison only."""
    run = acc.run_pipeline(client, master_profile, entry.id, text=entry.text, max_pages=1)
    unsupported, citations = _unsupported(run)

    # One scorer for all three (app.eval.measure): what each resume shows plus the tags of the
    # profile bullets it contains. The original is the generic one-page subset of the master.
    analysis = JDAnalysis.model_validate(run.analysis)
    full = stored_master(master_profile)
    cov = _coverage(run, master_profile)
    original_resume = resume_from_profile(original_of(master_profile))
    # Sensitivity: the fixed-count original before the fit-to-one-page step (may overflow).
    fixed_original = measure.must_have_coverage(
        resume_from_profile(fixed_count_original(full)), analysis, full
    )
    untagged_original = measure.must_have_coverage(original_resume, analysis, full, tags=False)
    bullets_only_original = measure.must_have_coverage(
        measure.bullets_only(original_resume), analysis, full
    )
    untagged_tailored = measure.must_have_coverage(run.resume, analysis, full, tags=False)

    # Previous setup, kept for comparison: the same JD tailored from profile_large.json.
    single_run = acc.run_pipeline(client, single_profile, entry.id, text=entry.text, max_pages=1)
    single = _coverage(single_run, single_profile)
    single_unsupported = sum(len(p) for p in _unsupported(single_run))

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
        original_coverage=cov.original,
        tailored_coverage=cov.tailored,
        ceiling_coverage=cov.ceiling,
        untagged_original=untagged_original,
        untagged_tailored=untagged_tailored,
        single_original=single.original,
        single_tailored=single.tailored,
        precision=precision,
        recall=recall,
        missing_skills=sorted(expected - got),
        extra_skills=sorted(got - expected),
        ats=ats,
        pages=count_pages(run.pdf),
        bullets=sum(1 for _ in run.resume.iter_bullets()),
        ceiling_gaps=cov.ceiling_gaps,
        bullets_only_original=bullets_only_original,
        fixed_original=fixed_original,
        unresolved_sources=measure.unresolved_sources(run.resume, full),
        single_ceiling=single.ceiling,
        single_unsupported=single_unsupported,
    )


def configure_provider(client: TestClient, provider: str) -> TestClient:
    """``fake`` is the offline provider. ``anthropic`` / ``ollama`` use the app's own settings
    (``RT_ANTHROPIC_MODEL``, ``RT_OLLAMA_*``, ``RT_ANTHROPIC_API_KEY`` or ``ANTHROPIC_API_KEY``)
    and fail fast if they are unavailable."""
    if provider not in PROVIDERS:
        raise ValueError(f"unknown provider '{provider}' (expected one of {', '.join(PROVIDERS)})")
    if provider == "fake":
        return acc.configure(client)
    from app.core.config import Settings
    from app.llm.registry import get_provider

    chosen = get_provider(Settings(llm_provider=provider))
    overrides = client.app.dependency_overrides  # type: ignore[attr-defined]
    overrides[deps.provider_dep] = lambda: chosen
    overrides[deps.rate_limit_dep] = lambda: None
    return client


@dataclass
class EvalResult:
    provider: str
    results: list[JDResult] = field(default_factory=list)
    originals: dict[str, str] = field(default_factory=dict)
    """Persona -> what its original resume contains (:func:`app.eval.original.describe`)."""
    single_original: str = ""
    """What the previous setup's original (subset of ``profile_large.json``) contains."""
    rule: str = ""
    """The JD -> persona pairing rule from the corpus manifest."""
    original_pages: dict[str, int] = field(default_factory=dict)
    """Persona -> pages of its original in the default template (``classic``)."""
    other_template_pages: dict[str, dict[str, int]] = field(default_factory=dict)
    """Persona -> template -> pages of its original in the other templates (reported only)."""
    fixed_pages: dict[str, int] = field(default_factory=dict)
    """Persona -> pages of the untrimmed fixed-count original in the default template."""


def run_eval(
    client: TestClient, entries: Sequence[CorpusEntry], provider: str = "fake"
) -> EvalResult:
    """Evaluate every entry. The tailored resume is built from the JD's persona master profile
    (max_pages=1); the original is that profile's generic one-page subset
    (:mod:`app.eval.original`). ``profile_large.json`` is run the same way for the previous
    single-profile comparison."""
    configure_provider(client, provider)
    raw = load_persona_profiles()
    needed = sorted({e.persona for e in entries})
    personas = {name: acc.create_profile(client, raw[name]) for name in needed}
    single = acc.create_profile(client, acc.profile_large())
    return EvalResult(
        provider=provider,
        results=[evaluate_jd(client, e, personas[e.persona], single) for e in entries],
        originals={name: describe(original_of(p)) for name, p in personas.items()},
        single_original=describe(original_of(single)),
        rule=persona_rule(),
        original_pages={name: classic_page_count(original_of(p)) for name, p in personas.items()},
        other_template_pages={
            name: {
                t: count_pages(render_pdf(resume_from_profile(original_of(p)), template=t))
                for t in TEMPLATES
                if t != ORIGINAL_TEMPLATE
            }
            for name, p in personas.items()
        },
        fixed_pages={
            name: classic_page_count(fixed_count_original(stored_master(p)))
            for name, p in personas.items()
        },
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
    results: Sequence[JDResult],
    method: Literal["current", "untagged", "single", "fixed"] = "current",
) -> dict[str, int]:
    counts = {"higher": 0, "tie": 0, "lower": 0, "n/a": 0}
    for r in results:
        outcome = {
            "current": r.outcome,
            "untagged": r.untagged_outcome,
            "single": r.single_outcome,
            "fixed": r.fixed_outcome,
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
    single = coverage_counts(results, "single")
    single_fixtures = sum(
        r.single_outcome == "higher" for r in results if r.entry.source == "fixture"
    )
    fixed = coverage_counts(results, "fixed")
    fixed_fixtures = sum(
        r.fixed_outcome == "higher" for r in results if r.entry.source == "fixture"
    )
    coverage_result = (
        _counts_text(counts, n)
        + "; original-10 fixtures: "
        + (
            f"{fixture_higher}/{len(fixtures)}"
            if fixtures
            else "none in this run (MVP row cannot pass)"
        )
        + f". Previous single profile (`profile_large.json`): {_counts_text(single, n)}"
        + (f"; fixtures {single_fixtures}/{len(fixtures)}" if fixtures else "")
        + f". Sensitivity, untrimmed fixed-count original: {_counts_text(fixed, n)}"
        + (f"; fixtures {fixed_fixtures}/{len(fixtures)}" if fixtures else "")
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
    base = "N/A offline; tracked in app (`applications.callback`, applications by status)"
    if not tracked or not tracked.get("applications"):
        return base + "; no applications in the database"
    by_status = ", ".join(f"{k}: {v}" for k, v in sorted(tracked["applications"].items()))
    text = f"{base}; database: {by_status}"
    cb = tracked.get("callbacks") or {}
    if cb.get("callback_rate") is not None:
        text += (
            f"; {cb['callbacks']} callbacks over {cb['applications_sent']} sent "
            f"({cb['callback_rate']:.0%})"
        )
    return text


def exit_code(rows: Sequence[MetricRow]) -> int:
    """Non-zero only when a PRD metric misses its MVP target."""
    return 1 if any(r.prd and r.mvp == "FAIL" for r in rows) else 0


@dataclass
class PersonaSummary:
    """Coverage outcomes of the JDs paired with one persona, against the PRD thresholds applied
    to that subset (informational: the PRD targets themselves apply to the whole corpus)."""

    persona: str
    outcomes: list[Outcome]
    fixture_outcomes: list[Outcome]
    single_outcomes: list[Outcome]
    single_fixture_outcomes: list[Outcome]
    fixed_outcomes: list[Outcome] = field(default_factory=list)
    """Sensitivity: outcomes against the untrimmed fixed-count original."""
    fixed_fixture_outcomes: list[Outcome] = field(default_factory=list)

    @property
    def n(self) -> int:
        return len(self.outcomes)

    @property
    def fixtures(self) -> int:
        return len(self.fixture_outcomes)

    @property
    def counts(self) -> dict[str, int]:
        return _count_outcomes(self.outcomes)

    @property
    def single_counts(self) -> dict[str, int]:
        return _count_outcomes(self.single_outcomes)

    @property
    def fixture_higher(self) -> int:
        return self.fixture_outcomes.count("higher")

    @property
    def single_fixture_higher(self) -> int:
        return self.single_fixture_outcomes.count("higher")

    @property
    def mvp(self) -> Status:
        """At least 80% of the subset's fixture JDs higher (``N/A`` without fixture JDs)."""
        if not self.fixture_outcomes:
            return "N/A"
        return _status(rate_pass(self.fixture_outcomes, MVP_COVERAGE_FRACTION))

    @property
    def v12(self) -> Status:
        return _status(rate_pass(self.outcomes, V12_COVERAGE_FRACTION))


def _count_outcomes(outcomes: Iterable[Outcome]) -> dict[str, int]:
    counts = {"higher": 0, "tie": 0, "lower": 0, "n/a": 0}
    for o in outcomes:
        counts[o] += 1
    return counts


def persona_summaries(results: Sequence[JDResult]) -> list[PersonaSummary]:
    """One :class:`PersonaSummary` per persona present, in first-appearance order."""
    out = []
    for persona in dict.fromkeys(r.persona for r in results):
        group = [r for r in results if r.persona == persona]
        fixtures = [r for r in group if r.entry.source == "fixture"]
        out.append(
            PersonaSummary(
                persona=persona,
                outcomes=[r.outcome for r in group],
                fixture_outcomes=[r.outcome for r in fixtures],
                single_outcomes=[r.single_outcome for r in group],
                single_fixture_outcomes=[r.single_outcome for r in fixtures],
                fixed_outcomes=[r.fixed_outcome for r in group],
                fixed_fixture_outcomes=[r.fixed_outcome for r in fixtures],
            )
        )
    return out


# ---- tracked-in-app metrics ------------------------------------------------------------------


def tracked_in_app(session: Session) -> dict[str, Any]:
    """Counts of in-app signals (offline stand-ins for edits per resume and callback rate)."""
    from app.db.models import Application, TailoredDecision, TailoredEdit
    from app.db.models import TailoredResume as TailoredRow
    from app.services.metrics import callback_metrics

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
        "callbacks": callback_metrics(session).__dict__,
    }


# ---- markdown report -------------------------------------------------------------------------

LIMITATIONS = [
    "**Synthetic data.** The 20 JDs are invented (10 in `backend/tests/fixtures/jds/`, 10 in "
    "`eval/jds/`). Each JD is tailored from one of three synthetic persona master profiles "
    "(`eval/profiles/`), and its original resume is a fixed generic one-page subset of the same "
    "profile (`app/eval/original.py`). The comparison therefore measures how much JD-specific "
    "selection beats one generic selection from the same profile, not how real users' own "
    "resumes behave; a real original may be worded differently from the master profile or "
    "contain things it lacks. Rows where the JD yields no scorable must-have are `n/a` and count "
    "as not higher.",
    "**Persona profiles.** `student.json`, `switcher.json` and `researcher.json` were written by "
    "an agent from the PRD personas (final-year student; early-career engineer switching domain; "
    "researcher / PhD applicant), by their author's account (commit 60d63dd) without reading any "
    "eval JD or label; they were not edited after the eval was run. A check (tested) finds no "
    "5-word sequence shared between any persona "
    "profile and any corpus JD. Realism caveats: each holds about 61 bullets over 5 experience "
    "entries and 10 projects, several times a one-page resume and more than many real users "
    "would keep, which gives tailoring more to choose from; the companies, dates and "
    "publications are fictional, the style is one author's, and the bullet skill tags (counted "
    "as evidence, see Tag counting) were assigned by the same author. The original keeps each "
    "entry's first bullets in the order that author wrote them; if the author tended to put the "
    "strongest, best-tagged bullets first, the original gets them for free and ties rise, a bias "
    "in the original's favour that this eval does not measure.",
    "**Pairing rule.** Each JD is paired with exactly one persona by a rule on its corpus "
    "category and title only, written into `eval/corpus.json` (`personas.rule`, `persona` per "
    "JD) before any persona run and not changed after: research category -> researcher; "
    "otherwise a title with Intern, Junior, New Grad, Graduate or Entry-level -> student; "
    "otherwise -> switcher. The last branch is a catch-all, so most JDs go to the switcher, "
    "including senior roles and domains far from its backend-to-ML move (embedded, games, iOS, "
    "security) that fit no persona well. Per-persona subsets are small, so their rates are "
    "noisy; the PRD targets are judged on the whole corpus.",
    "**Original resume construction.** The original is derived from the master profile without "
    "looking at any JD, in two steps (`app/eval/original.py`). Fixed counts: no summary (it is "
    "not coverage evidence and costs page space); the 3 most recent experience entries (by end "
    "date, ongoing first) with their first 3 bullets; the 2 most recent projects with their "
    "first 2 bullets; every skill group; education with its first bullet; publications. Then "
    "fit to one page: listed skills capped at "
    f"{MAX_SKILL_ITEMS} in profile order (the tailored resume's cap), at most the 2 most recent "
    "publications, then, while the default (classic) template renders more than one page, the "
    "last bullet of the oldest entry with more than one bullet is dropped, projects before "
    "experience (whole entries only as a last resort; education is never trimmed). Bullets keep "
    "the profile's own order, i.e. the candidate's own priority, and every bullet is copied "
    "verbatim from the master profile (tested). The counts (3/3, 2/2, 1) were chosen once, for "
    "`profile_large.json`, and are not tuned per JD or per persona; a different but equally "
    "reasonable choice would move individual rows. The fit-to-one-page step was added after "
    "the first persona run showed the fixed-count original overflowing one page in the "
    "default template for all three personas (education or publications spilled over) and "
    "listing more skills than the tailored resume may. The trim order follows what a person "
    "cuts first and was not adjusted after it was implemented, but the step itself was chosen "
    "after seeing the first run, and it can only remove evidence from the original, so it "
    "favours the tailored resume. {fit_results}",
    "**Previous setup.** The `Single profile` columns rerun every JD the previous way in the "
    "same run: tailored from `profile_large.json`, original its generic one-page subset, same "
    "scorer. They are computed, not copied from an earlier report. The older comparison with "
    "`profile_sample.json` (not a subset of any master profile) is no longer reported.",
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
    "tags.",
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
        "listed per JD above)."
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
            f"{len(needs_skills)} the listed skills are needed"
            + (": " + ", ".join(r.entry.id for r in needs_skills) + "." if needs_skills else ".")
        )
        lines.append(
            "- Interpretation (not measured): on these JDs the persona's master profile holds no "
            "must-have evidence beyond its generic one-page original."
        )
    methods = (
        ("scoring without tags", "untagged_outcome"),
        ("previous single-profile setup (`profile_large.json`)", "single_outcome"),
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


def _pages(pages: int | None) -> str:
    if pages is None:
        return "pages not measured"
    return f"{pages} page{'s' if pages != 1 else ''} in the default template"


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
        "- Tailored resume: selected from the JD's persona master profile (`eval/profiles/`), "
        "max_pages=1. Original resume: that profile's fixed generic one-page subset "
        "(`app/eval/original.py`, no JD input). Pairing rule (`eval/corpus.json`): "
        f"{result.rule or 'n/a'}",
        *(
            f"- Original, {name} ({_pages(result.original_pages.get(name))}"
            + "".join(f", {t} {n}" for t, n in result.other_template_pages.get(name, {}).items())
            + "; untrimmed "
            f"fixed-count original: {_pages(result.fixed_pages.get(name))}): {desc}"
            for name, desc in result.originals.items()
        ),
        "- Previous setup, rerun for comparison: tailored from `profile_large.json`, original its "
        f"generic one-page subset: {result.single_original or 'n/a'}",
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
    lines += [
        "",
        "Previous-setup resumes (`profile_large.json`, comparison only), same two checks: "
        f"{sum(r.single_unsupported for r in res)} problems across {len(res)} resumes.",
    ]

    counts = coverage_counts(res)
    lines += ["", "## Must-have coverage: original vs tailored", ""]
    lines += _table(
        [
            "JD",
            "Category",
            "Source",
            "Persona",
            "Original %",
            "Tailored %",
            "Master profile %",
            "Tailored > original",
            "No tags: orig / tailored",
            "Untrimmed orig % (sensitivity)",
            "Single profile: orig / tailored / master",
        ],
        [
            [
                r.entry.id,
                r.entry.category,
                r.entry.source,
                r.persona,
                _fmt(r.original_coverage),
                _fmt(r.tailored_coverage),
                _fmt(r.ceiling_coverage),
                _OUTCOME_CELL[r.outcome],
                f"{_fmt(r.untagged_original)} / {_fmt(r.untagged_tailored)} "
                f"({_OUTCOME_CELL[r.untagged_outcome]})",
                f"{_fmt(r.fixed_original)} ({_OUTCOME_CELL[r.fixed_outcome]})",
                f"{_fmt(r.single_original)} / {_fmt(r.single_tailored)} / "
                f"{_fmt(r.single_ceiling)} ({_OUTCOME_CELL[r.single_outcome]})",
            ]
            for r in res
        ],
    )
    untagged = coverage_counts(res, "untagged")
    single = coverage_counts(res, "single")
    lines += [
        "",
        f"Higher: {counts['higher']}, ties: {counts['tie']}, lower: {counts['lower']}, "
        f"not scorable (counted as not higher): {counts['n/a']}. These decide the targets.",
        "",
        f"- Without tags (same original and tailored resumes): {_counts_text(untagged, len(res))}.",
        "- Sensitivity, untrimmed fixed-count original (before the fit-to-one-page step; may "
        f"run past one page): {_counts_text(coverage_counts(res, 'fixed'), len(res))}.",
        "- Previous single-profile setup (`profile_large.json` for every JD, rerun in this run, "
        f"same scorer): {_counts_text(single, len(res))}.",
        f"- Tailored bullets citing a source ID not in the master profile (no tags counted): "
        f"{sum(len(r.unresolved_sources) for r in res)}"
        + "".join(
            f"; {r.entry.id}: {', '.join(r.unresolved_sources)}"
            for r in res
            if r.unresolved_sources
        )
        + ".",
    ]

    lines += ["", "### Per persona", ""]
    lines += [
        "The PRD thresholds applied to each persona's subset (informational; the targets are "
        "judged on the whole corpus above). MVP line: higher on at least 80% (8 of 10) of the "
        "subset's fixture JDs; v1.2 line: higher on at least 90% of the subset.",
        "",
    ]
    lines += _table(
        [
            "Persona",
            "JDs",
            "Higher",
            "Ties",
            "Lower",
            "n/a",
            "Fixture JDs higher",
            "MVP line",
            "v1.2 line",
            "Untrimmed original: higher / fixtures",
            "Single profile, same JDs: higher / fixtures",
        ],
        [
            [
                ps.persona,
                ps.n,
                ps.counts["higher"],
                ps.counts["tie"],
                ps.counts["lower"],
                ps.counts["n/a"],
                f"{ps.fixture_higher}/{ps.fixtures}",
                ps.mvp,
                ps.v12,
                f"{ps.fixed_outcomes.count('higher')}/{ps.n} / "
                f"{ps.fixed_fixture_outcomes.count('higher')}/{ps.fixtures}",
                f"{ps.single_counts['higher']}/{ps.n} / {ps.single_fixture_higher}/{ps.fixtures}",
            ]
            for ps in persona_summaries(res)
        ],
    )

    not_improved = [r for r in res if r.outcome != "higher"]
    if not_improved:
        lines += ["", "Not improved (ties, lower and n/a; not counted as higher):", ""]
        lines += [
            f"- {r.entry.id} ({r.persona}): original {_fmt(r.original_coverage)}%, tailored "
            f"{_fmt(r.tailored_coverage)}%, master profile {_fmt(r.ceiling_coverage)}%; "
            f"{not_improved_reason(r.original_coverage, r.tailored_coverage, r.ceiling_coverage)}"
            + (
                "; not fully covered by the master profile: "
                + "; ".join(f'"{_clip(t)}"' for t in r.ceiling_gaps)
                if r.ceiling_gaps
                else ""
            )
            for r in not_improved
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
    fixed = coverage_counts(res, "fixed")
    fit_results = (
        f"Targets are decided on the one-page original: {_counts_text(counts, len(res))}. With "
        f"the untrimmed fixed-count original instead: {_counts_text(fixed, len(res))}. The fit "
        f"step changed the number of JDs where the tailored resume is higher by "
        f"{counts['higher'] - fixed['higher']:+d} of {len(res)}."
    )
    lines += [f"- {item.replace('{fit_results}', fit_results)}" for item in LIMITATIONS]
    return "\n".join(lines) + "\n"
