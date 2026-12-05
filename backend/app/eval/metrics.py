"""Evaluation harness for the PRD success metrics (M13).

The MVP acceptance harness (:mod:`app.eval.acceptance`) answers "does each criterion hold?".
This module answers "how well does the system do against the PRD v1.2 targets?", for any LLM
provider, over the eval set:

* the 10 JDs in ``backend/tests/fixtures/jds`` plus the JDs in ``eval/jds`` (each with golden
  must-have skill labels);
* the **original resume** = ``profile_sample.json`` (the one-page resume the user started from);
* the **master profile** = ``profile_large.json`` (same person, ~38 bullets) that tailoring
  selects from;
* ``eval/claims/cases.jsonl``: labelled (source bullet, rewrite) pairs, supported or not, used
  to measure whether the grounding verifier would catch a fabricated claim. The offline fake
  provider barely rewrites anything, so without this set "0 unsupported claims" would be true
  by construction rather than measured.

Metrics (PRD "Success metrics"):

========  ==========================================================  ==========================
Key       Measured as                                                 v1.2 target
========  ==========================================================  ==========================
latency   seconds from JD submission to PDF bytes, per JD             p95 under 30 s
claims    ungrounded numbers/tools in final output (before review)    0
verifier  recall on unsupported eval claims (+ false-positive rate)   recall 100 %
coverage  must-have coverage, tailored (master) vs original resume    higher on >= 90 % of JDs
ats       headings and bullets recovered from the PDF text            100 %
edits     mean rejected items per reviewed resume (usage DB)          fewer than 3
callback  self-reported callbacks vs untailored baseline              tracked
========  ==========================================================  ==========================

Pure functions take already-produced runs, so they are unit-testable without a database;
:func:`run_eval` drives the API (same client as the acceptance harness).
"""

import json
import statistics
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api import jobs
from app.eval import acceptance as acc
from app.grounding.facts import extract_skills, unsupported_numbers
from app.grounding.skills_vocab import SkillVocab
from app.llm.base import LLMProvider
from app.match.coverage import score_profile, score_tailored
from app.render.ats import ats_check
from app.schemas.jd import JDAnalysis
from app.schemas.profile import MasterProfile
from app.schemas.tailored import TailoredResume
from app.tailor.decisions import latest_decisions
from app.verify.policy import verify_summary_text
from app.verify.verifier import Verifier

REPO_DIR = acc.BACKEND_DIR.parent
EVAL_DIR = REPO_DIR / "eval"
EVAL_JD_DIR = EVAL_DIR / "jds"
CLAIMS_FILE = EVAL_DIR / "claims" / "cases.jsonl"

LATENCY_TARGET_S = 30.0
COVERAGE_WIN_RATE = 0.9
MAX_MEAN_EDITS = 3.0

Status = Literal["PASS", "FAIL", "TRACKED", "N/A"]


# ---- eval set --------------------------------------------------------------------------------


@dataclass(frozen=True)
class EvalJD:
    name: str
    text: str
    golden: tuple[str, ...]
    source: Literal["fixtures", "eval"]


def _load_dir(directory: Path, source: Literal["fixtures", "eval"]) -> list[EvalJD]:
    labels: dict[str, list[str]] = json.loads((directory / "expected.json").read_text("utf-8"))
    return [
        EvalJD(name, (directory / f"{name}.txt").read_text("utf-8"), tuple(skills), source)
        for name, skills in sorted(labels.items())
    ]


def eval_set(names: Iterable[str] | None = None) -> list[EvalJD]:
    """Every labelled JD (fixtures first, then ``eval/jds``), optionally filtered by name."""
    jds = _load_dir(acc.JD_DIR, "fixtures") + _load_dir(EVAL_JD_DIR, "eval")
    seen = [j.name for j in jds]
    duplicates = sorted({n for n in seen if seen.count(n) > 1})
    if duplicates:
        raise ValueError(f"JD names used twice in the eval set: {duplicates}")
    if names is None:
        return jds
    wanted = set(names)
    unknown = wanted - set(seen)
    if unknown:
        raise ValueError(f"unknown JDs: {sorted(unknown)}")
    return [j for j in jds if j.name in wanted]


def original_resume() -> MasterProfile:
    return MasterProfile.model_validate(acc.profile_sample())


@dataclass(frozen=True)
class ClaimCase:
    id: str
    source: str
    candidate: str
    label: Literal["supported", "unsupported"]
    category: str
    note: str = ""


def claim_cases(path: Path = CLAIMS_FILE) -> list[ClaimCase]:
    cases = []
    for line in path.read_text("utf-8").splitlines():
        if line.strip():
            cases.append(ClaimCase(**json.loads(line)))
    return cases


# ---- statistics ------------------------------------------------------------------------------


def percentile(values: list[float], pct: float) -> float:
    """Linear-interpolated percentile (same definition as the acceptance report)."""
    return acc._percentile(values, pct)


@dataclass
class Metric:
    key: str
    title: str
    target: str
    value: str
    status: Status
    notes: list[str] = field(default_factory=list)


# ---- per-JD measurements ---------------------------------------------------------------------


@dataclass
class JDResult:
    jd: str
    source: str
    total_s: float
    analyze_s: float
    tailor_s: float
    pdf_s: float
    pages: int
    bullets: int
    rephrased: int
    reverted: int
    flagged: int
    unsupported_claims: list[str]
    original_must_have: float | None
    tailored_must_have: float | None
    master_must_have: float | None
    """Coverage of the whole master profile: the ceiling a one-page selection can reach."""
    original_golden: float
    tailored_golden: float
    ats_checked: int
    ats_missing: int
    ats_out_of_order: int
    ats_sections_expected: int
    ats_sections_missing: int
    analysis_precision: float
    analysis_recall: float
    error: str | None = None


def unsupported_claims(
    resume: TailoredResume, master: MasterProfile, verifier: Verifier | None = None
) -> list[str]:
    """Ungrounded claims in the final (pre-review) output, bullets and summary.

    Every bullet whose text differs from its source is re-checked with the full verifier
    (numbers, skills, closed-vocabulary rephrase, relations, entailment), so role or scope
    inflation counts too, and so do bullets the pipeline kept but only flagged (``flag``
    policy). Numbers and tools are also checked independently of the verifier.
    """
    problems = acc.bullet_problems(resume, master)
    verifier = verifier or Verifier.from_settings()
    vocab = SkillVocab.from_profile(master)
    sources = master.bullet_index()
    for _, _, bullet in resume.iter_bullets():
        source = sources.get(bullet.source_bullet_id)
        if source is None or bullet.text == source.text:
            continue
        verdict = verifier.verify(bullet.text, [source.text], vocab=vocab, keep_numbers=True)
        if not verdict.ok:
            problems.append(f"{bullet.source_bullet_id}: {'; '.join(verdict.problems)}")
    if resume.summary is not None:
        summary_verdict = verify_summary_text(resume.summary, master, verifier, vocab)
        if summary_verdict is not None and not summary_verdict.ok:
            problems.append(f"summary: {'; '.join(summary_verdict.problems)}")
        sources_text = [master.summary or "", *(b.text for _, _, b in master.iter_bullets())]
        numbers = unsupported_numbers(resume.summary.text, sources_text, vocab)
        if numbers:
            problems.append(f"summary: numbers {numbers} not in the profile")
        allowed = acc._profile_skill_set(master)
        tools = {
            vocab.canonical(s) or s for s in extract_skills(resume.summary.text, vocab)
        } - allowed
        if tools:
            problems.append(f"summary: tools {sorted(tools)} not in the profile")
    return problems


def golden_coverage(
    golden: Iterable[str], texts: Iterable[str], skills: Iterable[str], vocab: SkillVocab
) -> float:
    """Share of golden must-have skills shown by a resume (listed, tagged or mentioned).

    Provider-independent: it does not depend on the JD analysis the provider produced.
    """
    wanted = {vocab.canonical(s) or s for s in golden}
    if not wanted:
        return 1.0
    found = {vocab.canonical(s) or s for s in skills}
    for text in texts:
        found.update(vocab.canonical(s) or s for s in extract_skills(text, vocab))
    return len(wanted & found) / len(wanted)


def _profile_texts(master: MasterProfile) -> tuple[list[str], list[str]]:
    texts = [master.summary or "", *(b.text for _, _, b in master.iter_bullets())]
    skills = list(master.skill_names())
    for _, _, bullet in master.iter_bullets():
        skills.extend(bullet.skills)
    return texts, skills


def _resume_texts(resume: TailoredResume) -> tuple[list[str], list[str]]:
    texts = acc._resume_strings(resume)
    skills = [k for s in resume.sections for e in s.entries for k in e.skills]
    return texts, skills


def _skill_vocab(master: MasterProfile) -> SkillVocab:
    return SkillVocab.from_profile(master)


def measure(run: acc.PipelineRun, jd: EvalJD, original: MasterProfile) -> JDResult:
    """All per-JD numbers from one pipeline run (JD -> tailored resume -> PDF)."""
    master, resume = run.master, run.resume
    analysis = JDAnalysis.model_validate(run.analysis)
    original_report = score_profile(original, analysis)
    tailored_report = score_tailored(resume, analysis)
    vocab = _skill_vocab(master)
    ats = ats_check(run.pdf, resume)
    headings = [s.title for s in resume.sections if s.entries]
    if resume.summary is not None:
        headings.append("Summary")
    missing_headings = [i for i in ats.missing if i.kind == "heading"]
    statuses = Counter(b.status for _, _, b in resume.iter_bullets())
    expected = {vocab.canonical(s) or s for s in jd.golden}
    got = acc.must_have_skills(run.analysis)
    hits = expected & got
    return JDResult(
        jd=jd.name,
        source=jd.source,
        total_s=round(run.total_s, 3),
        analyze_s=round(run.analyze_s, 3),
        tailor_s=round(run.tailor_s, 3),
        pdf_s=round(run.pdf_s, 3),
        pages=ats.page_count,
        bullets=sum(statuses.values()),
        rephrased=statuses["rephrased"],
        reverted=statuses["reverted"],
        flagged=statuses["flagged"],
        unsupported_claims=unsupported_claims(resume, master),
        original_must_have=original_report.must_have_coverage,
        tailored_must_have=tailored_report.must_have_coverage,
        master_must_have=score_profile(master, analysis).must_have_coverage,
        original_golden=round(golden_coverage(jd.golden, *_profile_texts(original), vocab), 3),
        tailored_golden=round(golden_coverage(jd.golden, *_resume_texts(resume), vocab), 3),
        ats_checked=ats.checked,
        ats_missing=len(ats.missing),
        ats_out_of_order=len(ats.out_of_order),
        ats_sections_expected=len(headings),
        ats_sections_missing=len(missing_headings),
        analysis_precision=round(len(hits) / len(got), 3) if got else 0.0,
        analysis_recall=round(len(hits) / len(expected), 3) if expected else 1.0,
    )


# ---- verifier on the adversarial claim set ---------------------------------------------------


@dataclass
class ClaimOutcome:
    id: str
    label: str
    category: str
    predicted: str
    problems: list[str]


@dataclass
class VerifierEval:
    method: str
    true_positive: int
    false_negative: int
    false_positive: int
    true_negative: int
    per_category: dict[str, tuple[int, int]]
    """category -> (correct, total)."""
    misses: list[ClaimOutcome]

    @property
    def recall(self) -> float:
        positives = self.true_positive + self.false_negative
        return self.true_positive / positives if positives else 1.0

    @property
    def false_positive_rate(self) -> float:
        negatives = self.false_positive + self.true_negative
        return self.false_positive / negatives if negatives else 0.0


def evaluate_verifier(
    cases: list[ClaimCase], verifier: Verifier | None = None, vocab: SkillVocab | None = None
) -> VerifierEval:
    """Run every case through the verifier exactly as ``verify_bullet`` does for a rephrased
    bullet (``keep_numbers=True``). Positive class = unsupported."""
    verifier = verifier or Verifier.from_settings()
    vocab = vocab or SkillVocab.default()
    counts: Counter[tuple[str, str]] = Counter()
    categories: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    misses: list[ClaimOutcome] = []
    for case in cases:
        verdict = verifier.verify(case.candidate, [case.source], vocab=vocab, keep_numbers=True)
        predicted = "supported" if verdict.ok else "unsupported"
        counts[(case.label, predicted)] += 1
        categories[case.category][1] += 1
        if predicted == case.label:
            categories[case.category][0] += 1
        else:
            misses.append(
                ClaimOutcome(case.id, case.label, case.category, predicted, verdict.problems)
            )
    return VerifierEval(
        method=str(verifier.method),
        true_positive=counts[("unsupported", "unsupported")],
        false_negative=counts[("unsupported", "supported")],
        false_positive=counts[("supported", "unsupported")],
        true_negative=counts[("supported", "supported")],
        per_category={k: (v[0], v[1]) for k, v in sorted(categories.items())},
        misses=misses,
    )


# ---- user edits from a usage database --------------------------------------------------------


@dataclass
class EditStats:
    reviewed_resumes: int
    mean_rejections: float
    max_rejections: int


def edit_stats(db: Session) -> EditStats:
    """Mean number of rejected items (latest decision per target) per reviewed tailored resume.

    "Reviewed" = at least one decision was recorded. Rejections are the closest stored signal to
    "user edits": tailored bullets cannot be free-text edited yet (see PLAN.md follow-ups).
    """
    from app.db.models import TailoredDecision

    rows = db.execute(
        select(
            TailoredDecision.tailored_resume_id,
            TailoredDecision.target_id,
            TailoredDecision.decision,
        ).order_by(TailoredDecision.tailored_resume_id, TailoredDecision.id)
    ).all()
    per_resume: dict[str, list[tuple[str, Any]]] = defaultdict(list)
    for tailored_id, target, decision in rows:
        per_resume[tailored_id].append((target, decision))
    rejections = [
        sum(1 for d in latest_decisions(items).values() if d == "reject")
        for items in per_resume.values()
    ]
    return EditStats(
        reviewed_resumes=len(rejections),
        mean_rejections=round(statistics.mean(rejections), 2) if rejections else 0.0,
        max_rejections=max(rejections, default=0),
    )


def tailored_count(db: Session) -> int:
    from app.db.models import TailoredResume as TailoredRow

    return int(db.scalar(select(func.count()).select_from(TailoredRow)) or 0)


# ---- whole run -------------------------------------------------------------------------------


@dataclass
class EvalResult:
    provider: str
    model: str | None
    jds: list[JDResult]
    verifier: VerifierEval
    edits: EditStats | None = None
    metrics: list[Metric] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        data = asdict(self)
        data["verifier"]["recall"] = round(self.verifier.recall, 3)
        data["verifier"]["false_positive_rate"] = round(self.verifier.false_positive_rate, 3)
        return data


def use_provider(client: TestClient, factory: Callable[[], LLMProvider]) -> TestClient:
    """Configure the client like the acceptance harness, then swap in ``factory``'s provider."""
    acc.configure(client)
    provider = factory()
    client.app.dependency_overrides[jobs.provider_dep] = lambda: provider  # type: ignore[attr-defined]
    return client


def run_eval(
    client: TestClient,
    *,
    provider: str,
    model: str | None = None,
    names: Iterable[str] | None = None,
    edits: EditStats | None = None,
) -> EvalResult:
    """Tailor the master profile for every eval JD and score the results.

    A JD whose pipeline raises is recorded with ``error`` and counts as a failure of every
    per-JD metric instead of aborting the run (real providers time out or refuse sometimes).
    """
    original = original_resume()
    profile = acc.create_profile(client, acc.profile_large())
    results: list[JDResult] = []
    for jd in eval_set(names):
        try:
            run = acc.run_pipeline(client, profile, jd.name, jd.text)
            results.append(measure(run, jd, original))
        except Exception as exc:  # noqa: BLE001 - one failing JD must not hide the others
            results.append(_failed(jd, exc))
    result = EvalResult(
        provider=provider,
        model=model,
        jds=results,
        verifier=evaluate_verifier(claim_cases()),
        edits=edits,
    )
    result.metrics = summarize(result)
    return result


def _failed(jd: EvalJD, exc: Exception) -> JDResult:
    return JDResult(
        jd=jd.name,
        source=jd.source,
        total_s=0.0,
        analyze_s=0.0,
        tailor_s=0.0,
        pdf_s=0.0,
        pages=0,
        bullets=0,
        rephrased=0,
        reverted=0,
        flagged=0,
        unsupported_claims=[],
        original_must_have=None,
        tailored_must_have=None,
        master_must_have=None,
        original_golden=0.0,
        tailored_golden=0.0,
        ats_checked=0,
        ats_missing=0,
        ats_out_of_order=0,
        ats_sections_expected=0,
        ats_sections_missing=0,
        analysis_precision=0.0,
        analysis_recall=0.0,
        error=f"{type(exc).__name__}: {str(exc)[:300]}",
    )


def _pct(n: int, d: int) -> str:
    return f"{n}/{d} ({100 * n / d:.0f}%)" if d else "0/0"


def summarize(result: EvalResult) -> list[Metric]:
    """Turn per-JD numbers into one row per PRD success metric."""
    ok = [r for r in result.jds if r.error is None]
    errors = [r.jd for r in result.jds if r.error is not None]
    n = len(result.jds)
    error_note = [f"pipeline failed for {len(errors)} JD(s): {', '.join(errors)}"] if errors else []
    metrics: list[Metric] = []

    times = [r.total_s for r in ok]
    p95 = round(percentile(times, 95), 2) if times else 0.0
    metrics.append(
        Metric(
            "latency",
            "Time from pasted JD to downloadable PDF",
            f"p95 under {LATENCY_TARGET_S:.0f} s",
            f"p50 {round(statistics.median(times), 2) if times else 0} s, p95 {p95} s, "
            f"max {max(times, default=0):.2f} s (n={len(times)})",
            "PASS" if times and p95 < LATENCY_TARGET_S and not errors else "FAIL",
            error_note,
        )
    )

    claims = sum(len(r.unsupported_claims) for r in ok)
    bullets = sum(r.bullets for r in ok)
    rephrased = sum(r.rephrased for r in ok)
    held = sum(r.reverted + r.flagged for r in ok)
    metrics.append(
        Metric(
            "claims",
            "Unsupported claims in final output, before user review (full verifier re-check)",
            "0",
            f"{claims} in {bullets} bullets over {len(ok)} resumes "
            f"({rephrased} rephrased, {held} reverted or flagged by the verifier)",
            "PASS" if claims == 0 and ok and not errors else "FAIL",
            error_note,
        )
    )

    v = result.verifier
    metrics.append(
        Metric(
            "verifier",
            "Verifier catches fabricated claims (adversarial eval set)",
            "recall 100% on unsupported rewrites",
            f"recall {_pct(v.true_positive, v.true_positive + v.false_negative)}, "
            f"false positives {_pct(v.false_positive, v.false_positive + v.true_negative)} "
            f"({v.method} entailment)",
            "PASS" if v.false_negative == 0 else "FAIL",
            ["A false positive reverts a faithful rewrite: safe, but it costs tailoring quality."],
        )
    )

    wins = [r for r in ok if (r.tailored_must_have or 0) > (r.original_must_have or 0)]
    ties = [r for r in ok if (r.tailored_must_have or 0) == (r.original_must_have or 0)]
    golden_wins = [r for r in ok if r.tailored_golden > r.original_golden]
    headroom = [r for r in ok if (r.master_must_have or 0) > (r.original_must_have or 0)]
    headroom_wins = [r for r in headroom if r in wins]
    lower = [r.jd for r in ok if (r.tailored_must_have or 0) < (r.original_must_have or 0)]
    metrics.append(
        Metric(
            "coverage",
            "Must-have JD coverage vs the original resume",
            f"higher on at least {COVERAGE_WIN_RATE:.0%} of the eval set",
            f"higher on {_pct(len(wins), n)}, equal on {len(ties)}, "
            f"lower on {len(ok) - len(wins) - len(ties)}; golden-skill coverage higher on "
            f"{_pct(len(golden_wins), n)}",
            "PASS" if n and len(wins) / n >= COVERAGE_WIN_RATE else "FAIL",
            [
                "Primary measure: must_have_coverage from the match report, scored against the "
                "provider's own JD analysis. Secondary: share of the golden must-have skills "
                "shown, independent of the provider. Ties count as not higher.",
                f"Headroom: the master profile covers more than the original on "
                f"{len(headroom)} JDs; tailoring is higher on {len(headroom_wins)} of those. "
                "On the rest no selection from this profile can beat the original, so the "
                "target also depends on what the profile contains.",
                *([f"Lower than the original: {', '.join(lower)}."] if lower else []),
                *error_note,
            ],
        )
    )

    expected = sum(r.ats_sections_expected for r in ok)
    missing = sum(r.ats_sections_missing for r in ok)
    items_missing = sum(r.ats_missing + r.ats_out_of_order for r in ok)
    items = sum(r.ats_checked for r in ok)
    metrics.append(
        Metric(
            "ats",
            "ATS re-extraction success",
            "100% of sections recovered",
            f"sections {_pct(expected - missing, expected)}; headings and bullets missing or "
            f"out of order: {items_missing} of {items}",
            "PASS" if ok and missing == 0 and items_missing == 0 and not errors else "FAIL",
            error_note,
        )
    )

    if result.edits is None or result.edits.reviewed_resumes == 0:
        proxy = round(statistics.mean(r.reverted + r.flagged for r in ok), 2) if ok else 0.0
        metrics.append(
            Metric(
                "edits",
                "User edits per tailored resume",
                f"fewer than {MAX_MEAN_EDITS:.0f} on average",
                f"no usage data; offline proxy (verifier reverts + flags per resume): {proxy}",
                "TRACKED",
                [
                    "Pass --usage-db to read accept/reject decisions from a database that real "
                    "reviews were recorded in."
                ],
            )
        )
    else:
        e = result.edits
        metrics.append(
            Metric(
                "edits",
                "User edits per tailored resume",
                f"fewer than {MAX_MEAN_EDITS:.0f} on average",
                f"{e.mean_rejections} rejections per reviewed resume "
                f"(n={e.reviewed_resumes}, max {e.max_rejections})",
                "PASS" if e.mean_rejections < MAX_MEAN_EDITS else "FAIL",
                ["Rejections stand in for edits: tailored bullets cannot be free-text edited."],
            )
        )

    metrics.append(
        Metric(
            "callback",
            "Interview callback rate (self-reported)",
            "tracked against untailored baseline",
            "not measurable yet",
            "N/A",
            ["Needs the application tracker (M12) to record outcomes per resume version."],
        )
    )
    return metrics
