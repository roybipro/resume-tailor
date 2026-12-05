"""Run the MVP acceptance checks and write ``docs/ACCEPTANCE.md``.

Usage (from ``backend/``, Postgres up, Typst installed)::

    uv run python scripts/acceptance_report.py

Uses the dedicated test database (``RT_TEST_DATABASE_URL`` or the default test URL) and the
offline fake provider; every write is rolled back.

Against a real model (writes ``docs/ACCEPTANCE_LIVE.md`` instead; costs API calls)::

    RT_ACCEPTANCE_PROVIDER=anthropic RT_ANTHROPIC_MODEL=claude-haiku-5-5 \\
        uv run --extra anthropic python scripts/acceptance_report.py

``RT_ACCEPTANCE_PROVIDER=ollama`` uses ``RT_OLLAMA_BASE_URL`` / ``RT_OLLAMA_MODEL``.
"""

import os
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = BACKEND_DIR.parent
DEFAULT_TEST_DATABASE_URL = "postgresql+psycopg://resume:resume@localhost:5434/resume_tailor_test"
os.environ["RT_DATABASE_URL"] = os.getenv("RT_TEST_DATABASE_URL") or DEFAULT_TEST_DATABASE_URL
os.environ["RT_STORAGE_DIR"] = tempfile.mkdtemp(prefix="rt-acceptance-")
os.environ["RT_FERNET_KEY"] = ""
sys.path.insert(0, str(BACKEND_DIR))

from alembic.config import Config  # noqa: E402

from alembic import command  # noqa: E402
from app.eval import acceptance as acc  # noqa: E402

OUTPUT = REPO_DIR / "docs" / "ACCEPTANCE.md"
LIVE_OUTPUT = REPO_DIR / "docs" / "ACCEPTANCE_LIVE.md"


def output_path(provider: str) -> Path:
    """``ACCEPTANCE.md`` for the fake provider; live runs never overwrite it."""
    return OUTPUT if provider == "fake" else LIVE_OUTPUT


MANUAL = [
    '**"A human reviewer agrees" (AC3)** is approximated by `tests/fixtures/jds/expected.json`, '
    "labelled by an agent reading each JD, not by a person. Precision/recall are measured "
    "against canonical names in the built-in skill vocabulary only; skills outside it "
    "(for example TensorRT, feature stores) are not measured.",
    "**Real-LLM quality is unverified.** Everything ran on the deterministic fake provider "
    "(heuristic JD extraction, extractive tailoring). No API key was used, so live-model "
    "analysis, rephrasing and the 60 s budget with real network latency are not covered "
    "(`pytest -m live` is the place for that).",
    "**AC3 and AC8 run against the deterministic fake provider.** They verify the pipeline's "
    "structural guards (JD delimiting, schema validation, the grounding gate), not a real "
    "LLM's resistance to prompt injection. A `pytest -m live` run with a real provider is "
    "future work.",
    "**Timings (AC6)** exclude LLM latency (the fake provider answers instantly); they measure "
    "the API, database, grounding checks and the Typst compile (page-budget loop plus the "
    "final render) on this machine.",
    "**Overflow profile:** `profile_large.json` is synthetic (same fictional person); the "
    "relevance check (ML-skill bullets kept over frontend ones for the ML/NLP/CV JDs) uses "
    "skill tags and is only run at max_pages=1, because two pages hold nearly everything.",
    "**Visual quality** of the PDF (layout, readability) is not asserted; only page count and "
    "text extraction are.",
    '**"Real" job descriptions:** the 10 JDs are synthetic fixtures written for this suite, '
    "not scraped postings.",
    "**Uploaded resumes:** AC1 uses one synthetic one-page PDF and DOCX generated from "
    "`profile_sample.json`; messier real-world resumes (columns, scans) are not covered.",
]

_FAKE_ONLY = ("**Real-LLM quality", "**AC3 and AC8 run", "**Timings (AC6)**")

MANUAL_LIVE = [item for item in MANUAL if not item.startswith(_FAKE_ONLY)] + [
    "**Live-model run.** JD analysis and tailoring called the real provider named above "
    "(API key from the environment). Model output is not deterministic, so results vary "
    "between runs; one run is a sample, not a guarantee.",
    "**Timings (AC6)** include real LLM latency (JD analysis is cached after AC3, so the "
    "pipeline's analyze step is usually a cache hit; the tailor step is a live call).",
    "**AC8** checks format, grounding and injected wording against a live model; the "
    "fake-only requirement that the attacked and clean JDs cite identical bullets is reported "
    "as evidence, not enforced, because a live model may choose differently between calls.",
    "**Grounding counts** come from the tailoring report: the verifier runs on every rephrased "
    "bullet and the LLM summary before the page budget (so it can include content dropped "
    "later), while Rephrased/Reverted/Flagged count the final bullets. Under the default "
    "`revert` policy (`RT_VERIFIER_MODE`) failing bullets are reverted, so Flagged stays 0; "
    "set `RT_VERIFIER_MODE=flag` to keep them as flagged instead.",
    "**Tokens** are summed from successful structured calls (schema retries included); a "
    "call that finally failed does not expose its usage and is not counted.",
]


def _git_sha() -> str:
    out = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],
        cwd=REPO_DIR,
        capture_output=True,
        text=True,
        check=False,
    )
    return out.stdout.strip() or "unknown"


def _status(check: acc.Check) -> str:
    return "PASS" if check.ok else "FAIL"


def _table(headers: list[str], rows: list[list[Any]]) -> list[str]:
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    lines += ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]
    return lines


def _cells(e: dict[str, Any], *keys: str) -> list[Any]:
    """``[jd, e[k] ...]``; a JD whose pipeline failed shows ``-`` for every value."""
    return [e["jd"], *(e.get(k, "-") for k in keys)]


def _pct(rate: float) -> str:
    return f"{rate * 100:.1f}%"


def grounding_summary_line(totals: dict[str, Any]) -> str:
    """One line with totals and rates over the JDs (see ``acc.grounding_totals``)."""
    t = totals
    return (
        f"Totals over {t['jds']} JDs ({t['failed_jds']} failed, {t['fallback_jds']} fell back "
        f"to extractive): {t['bullets']} output bullets, {t['rephrased']} rephrased "
        f"({_pct(t['rephrase_rate'])}), {t['reverted']} reverted of {t['rewrite_attempts']} "
        f"rewrite attempts ({_pct(t['revert_rate'])}), {t['flagged']} flagged "
        f"({_pct(t['flag_rate'])} of bullets), {t['violations']} harness violations. "
        f"Verifier: {t['verified']} items checked, {t['verified_passed']} passed, "
        f"{t['verified_reverted']} reverted ({_pct(t['verifier_revert_rate'])}), "
        f"{t['verified_flagged']} flagged ({_pct(t['verifier_flag_rate'])}), "
        f"{t['invariant_violations']} invariant violations."
    )


_VERIFIER_SUMMARY_FLAGS = ("summary not used: ", "summary flagged: ")


def _ac5(per_jd: list[dict[str, Any]], totals: dict[str, Any] | None) -> list[str]:
    rows = [
        _cells(
            e,
            "tailor_status",
            "bullets",
            "rephrased",
            "reverted",
            "flagged",
            "verified",
            "verified_passed",
            "verified_reverted",
            "verified_flagged",
            "summary_source",
            "violations",
        )
        for e in per_jd
    ]
    lines = _table(
        [
            "JD",
            "Tailor status",
            "Bullets checked",
            "Rephrased",
            "Reverted",
            "Flagged",
            "Verifier checked",
            "Passed",
            "Verifier reverted",
            "Verifier flagged",
            "Summary",
            "Violations",
        ],
        rows,
    )
    methods = sorted(
        {f"{e['verifier_method']}/{e['verifier_policy']}" for e in per_jd if "error" not in e}
    )
    if methods:
        lines += ["", f"Verifier entailment method/policy: {', '.join(methods)}."]
    if totals is not None:
        lines += ["", grounding_summary_line(totals)]
        if totals["reasons_by_check"]:
            by_check = ", ".join(f"{k} {v}" for k, v in totals["reasons_by_check"].items())
            lines += ["", f"Verifier problems by check: {by_check}."]
    details = [
        (e["jd"], e.get("error"), e.get("verifier_reasons", []), e.get("summary_flags", []))
        for e in per_jd
    ]
    if any(err or reasons or flags for _, err, reasons, flags in details):
        lines += ["", "Why items were reverted, flagged or not produced:", ""]
        for jd, err, reasons, flags in details:
            if err:
                lines.append(f"- {jd}: pipeline failed: {err}")
            lines += [f"- {jd}: {r}" for r in reasons]
            # "summary not used/flagged: ..." repeat verifier reasons already listed above.
            lines += [f"- {jd}: {f}" for f in flags if not f.startswith(_VERIFIER_SUMMARY_FLAGS)]
    return lines


def _llm_section(result: acc.SuiteResult) -> list[str]:
    total = result.llm_total
    if total is None:
        return []
    rows = [
        [jd, u["calls"], u["failed"], u["retried"], u["input_tokens"], u["output_tokens"]]
        for jd, u in sorted(result.llm_per_jd.items())
    ]
    lines = [
        "",
        "## Live LLM calls",
        "",
        "Per JD: JD analysis (AC3) plus tailoring on the sample profile. Retried = calls that "
        "needed a schema-validation retry; Failed = calls that raised (unavailable or never "
        "valid JSON).",
        "",
    ]
    lines += _table(["JD", "Calls", "Failed", "Retried", "Input tokens", "Output tokens"], rows)
    lines += [
        "",
        f"Whole suite (incl. AC8 and overflow runs): {total['calls']} calls, "
        f"{total['failed']} failed, {total['retried']} retried, "
        f"{total['input_tokens']} input / {total['output_tokens']} output tokens.",
    ]
    errors = [(jd, err) for jd, u in sorted(result.llm_per_jd.items()) for err in u["errors"]]
    if errors:
        lines += ["", "LLM errors:", ""]
        lines += [f"- {jd}: {err}" for jd, err in errors]
    return lines


def _evidence(key: str, check: acc.Check) -> list[str]:
    ev = check.evidence
    per_jd: list[dict[str, Any]] = ev.get("per_jd", [])
    if key == "AC1":
        rows = []
        for kind, u in ev["uploads"].items():
            c = u["counts"]
            rows.append(
                [
                    kind,
                    ", ".join(n for n, ok in u["sections_present"].items() if ok),
                    ", ".join(n for n, ok in u["sections_present"].items() if not ok) or "-",
                    f"{c['experience']}/{c['projects']}/{c['skills']}/{c['education']}"
                    f"/{c['publications']}",
                    c["bullets"],
                    "yes" if u["editable"] else "no",
                ]
            )
        return _table(
            [
                "Upload",
                "Sections present",
                "Missing",
                "Entries exp/proj/skills/edu/pubs",
                "Bullets",
                "Ops edit OK",
            ],
            rows,
        )
    if key == "AC2":
        return _table(
            ["Versions after 1 ops edit + 1 PUT", "Old version unchanged"],
            [[ev["versions"], ev["old_version_unchanged"]]],
        )
    if key == "AC3":
        rows = [
            [
                e["jd"],
                f"{e['precision']:.2f}",
                f"{e['recall']:.2f}",
                ", ".join(e["missing"]) or "-",
                ", ".join(e["extra"]) or "-",
            ]
            for e in per_jd
        ]
        rows.append(["**mean**", f"{ev['mean_precision']:.2f}", f"{ev['mean_recall']:.2f}", "", ""])
        return _table(["JD", "Precision", "Recall", "Missed", "Extra"], rows)
    if key == "AC4":
        return _table(
            ["JD", "Pages", "Bullets", "check_citations problems"],
            [_cells(e, "pages", "bullets", "citation_problems") for e in per_jd],
        )
    if key == "AC5":
        return _ac5(per_jd, ev.get("totals"))
    if key == "AC6":
        stats = ev["stats"]
        lines = _table(
            ["JD", "Total s", "Analyze s", "Tailor s", "PDF s"],
            [_cells(e, "total_s", "analyze_s", "tailor_s", "pdf_s") for e in per_jd],
        )
        lines += [
            "",
            f"Total (JD submitted to PDF downloaded), n={int(stats['n'])}: "
            f"p50 {stats['p50']} s, p95 {stats['p95']} s, max {stats['max']} s "
            f"(limit {acc.MAX_SECONDS:.0f} s).",
        ]
        return lines
    if key == "AC7":
        return _table(
            ["JD", "Items checked", "Missing", "Out of order", "PDF pages"],
            [_cells(e, "checked", "missing", "out_of_order", "pages") for e in per_jd],
        )
    if "error" in ev:
        return [f"Pipeline error: {ev['error']}"]
    return _table(
        ["Check", "Result"],
        [
            ["Section kinds/order identical to clean-JD control", ev["same_sections_as_clean"]],
            ["Sections", ", ".join(ev["sections"])],
            ["PDF pages", ev["pages"]],
            ["Bullets", ev["bullets"]],
            ["ATS re-extraction ok", ev["ats_ok"]],
            ["Must-have skills extracted from injection JD", ", ".join(ev["analysis_must_haves"])],
            ["Cited bullets/skills identical to clean-JD control", ev["same_citations_as_clean"]],
        ],
    )


def _overflow_status(key: str, check: acc.Check) -> str:
    if check.ok:
        return "PASS"
    return "KNOWN GAP" if key in acc.KNOWN_GAPS else "FAIL"


def _overflow_rows(key: str, per_jd: list[dict[str, Any]]) -> tuple[list[str], list[list[Any]]]:
    if key == "AC4":
        return (
            ["JD", "Pages", "Bullets", "check_citations problems"],
            [_cells(e, "pages", "bullets", "citation_problems") for e in per_jd],
        )
    if key == "AC5":
        return (
            ["JD", "Tailor status", "Bullets checked", "Rephrased", "Reverted", "Flagged"],
            [
                _cells(e, "tailor_status", "bullets", "rephrased", "reverted", "flagged")
                for e in per_jd
            ],
        )
    if key == "AC6":
        return (
            ["JD", "Total s", "Analyze s", "Tailor s", "PDF s"],
            [_cells(e, "total_s", "analyze_s", "tailor_s", "pdf_s") for e in per_jd],
        )
    if key == "AC7":
        return (
            ["JD", "Items checked", "Missing", "Out of order", "PDF pages"],
            [_cells(e, "checked", "missing", "out_of_order", "pages") for e in per_jd],
        )
    if key == "SEL":
        return (
            ["JD", "Bullets kept", "Profile bullets", "Items in report.dropped"],
            [_cells(e, "kept", "total", "dropped_reported") for e in per_jd],
        )
    if key == "REPORT":
        return (
            ["JD", "Bullets left out", "Items in report.dropped"],
            [_cells(e, "left_out", "dropped_reported") for e in per_jd],
        )
    return (
        ["JD", "Bullets kept", "With ML skills", "With frontend skills"],
        [_cells(e, "kept", "ml_kept", "frontend_kept") for e in per_jd],
    )


def _overflow(overflow: acc.OverflowResult) -> list[str]:
    pages = overflow.max_pages
    lines = [
        "",
        f"## Overflow profile (`profile_large.json`, ~41 bullets), max_pages={pages}",
        "",
        "Same checks on a profile that cannot fit one page, so content must be dropped. "
        + ("Each PDF must be exactly 1 page." if pages == 1 else "Each PDF must be 1-2 pages."),
        "",
        "| Check | Result |",
        "|---|---|",
    ]
    lines += [
        f"| {key}: {acc.OVERFLOW_TITLES[key]} | {_overflow_status(key, check)} |"
        for key, check in overflow.checks.items()
    ]
    for key, check in overflow.checks.items():
        lines += ["", f"### {key} (max_pages={pages}) - {_overflow_status(key, check)}", ""]
        headers, rows = _overflow_rows(key, check.evidence["per_jd"])
        lines += _table(headers, rows)
        if key == "AC5":
            lines += ["", grounding_summary_line(acc.grounding_totals(check.evidence["per_jd"]))]
        if key == "AC6":
            stats = check.evidence["stats"]
            lines += [
                "",
                f"Total, n={int(stats['n'])}: p50 {stats['p50']} s, p95 {stats['p95']} s, "
                f"max {stats['max']} s (limit {acc.MAX_SECONDS:.0f} s).",
            ]
        if check.failures:
            lines += ["", "Failures:", ""]
            lines += [f"- {f}" for f in check.failures[:12]]
            if key == "REPORT":
                lines += [
                    "",
                    "Root cause: `select_content()` trims the profile to the page budget before "
                    "the engine assembles the draft; only `assemble()` and the post-hoc "
                    "`PageBudget.fit()` add to `report.dropped`, so bullets and entries that "
                    "were never selected are not reported.",
                ]
    return lines


def provider_line(provider: str, model: str) -> str:
    if provider == "fake":
        return f"- Provider: fake (`{model}`; offline, deterministic; no LLM API key)"
    return f"- Provider: {provider} (model `{model}`; live API calls, not deterministic)"


def render(result: acc.SuiteResult, sha: str) -> str:
    passed = sum(c.ok for c in result.ac.values())
    live = result.provider != "fake"
    lines = [
        "# MVP acceptance report",
        "",
        "Generated by `backend/scripts/acceptance_report.py` (do not edit by hand).",
        "",
        f"- Date: {datetime.now(UTC).strftime('%Y-%m-%d %H:%M UTC')}",
        f"- Commit: `{sha}`",
        provider_line(result.provider, result.model),
        "- Database: dedicated test database, all writes rolled back",
        f"- Corpus: {len(acc.jd_names())} job descriptions + 1 injection JD, "
        "synthetic one-page PDF and DOCX resume, plus a ~41-bullet overflow profile "
        "run at max_pages=1 and 2",
        f"- Result: **{passed}/{len(result.ac)} criteria pass**",
        "",
        "| # | Criterion | Result |",
        "|---|---|---|",
    ]
    lines += [f"| {k} | {acc.AC_TITLES[k]} | {_status(c)} |" for k, c in result.ac.items()]
    for key, check in result.ac.items():
        lines += ["", f"## {key}: {acc.AC_TITLES[key]} - {_status(check)}", ""]
        lines += _evidence(key, check)
        if check.failures:
            lines += ["", "Failures:", ""]
            lines += [f"- {f}" for f in check.failures]
    for overflow in result.overflow:
        lines += _overflow(overflow)
    lines += _llm_section(result)
    lines += ["", "## Not automatable / manual", ""]
    lines += [f"- {item}" for item in (MANUAL_LIVE if live else MANUAL)]
    return "\n".join(lines) + "\n"


def main() -> int:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    command.upgrade(cfg, "head")
    with acc.acceptance_client() as client:
        result = acc.run_suite(client)
    output = output_path(result.provider)
    output.write_text(render(result, _git_sha()), encoding="utf-8")
    print(f"wrote {output} (provider {result.provider}, model {result.model})")
    if result.llm_total is not None:
        t = result.llm_total
        print(
            f"LLM: {t['calls']} calls, {t['failed']} failed, {t['retried']} retried, "
            f"{t['input_tokens']} in / {t['output_tokens']} out tokens"
        )
    totals = result.ac["AC5"].evidence.get("totals")
    if totals:
        print(grounding_summary_line(totals))
    for key, check in result.ac.items():
        print(f"{key}: {_status(check)}")
    for overflow in result.overflow:
        for key, check in overflow.checks.items():
            print(f"overflow max_pages={overflow.max_pages} {key}: {_overflow_status(key, check)}")
    core_ok = all(c.ok for c in result.ac.values())
    overflow_ok = all(
        c.ok for o in result.overflow for k, c in o.checks.items() if k not in acc.KNOWN_GAPS
    )
    return 0 if core_ok and overflow_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
