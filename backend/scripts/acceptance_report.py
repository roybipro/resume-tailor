"""Run the MVP acceptance checks and write ``docs/ACCEPTANCE.md`` (``ACCEPTANCE_LIVE.md`` live).

Usage (from ``backend/``, Postgres up, Typst installed)::

    uv run python scripts/acceptance_report.py

Uses the dedicated test database (``RT_TEST_DATABASE_URL`` or the default test URL) and the
offline fake provider by default; every write is rolled back.

Against a real model (opt-in, costs API calls; writes ``docs/ACCEPTANCE_LIVE.md`` and never
touches ``docs/ACCEPTANCE.md``)::

    ANTHROPIC_API_KEY=... RT_ACCEPTANCE_PROVIDER=anthropic \\
        uv run --extra anthropic python scripts/acceptance_report.py

``docs/ACCEPTANCE_LIVE.md`` is meant to be committed after a live run (it is not git-ignored).
``RT_ACCEPTANCE_PROVIDER`` is read only by this script; the tests and ``eval_report.py`` always
use the fake provider unless told otherwise.

``RT_ANTHROPIC_MODEL`` picks the model (default ``claude-haiku-5-5``); ``ollama`` uses
``RT_OLLAMA_BASE_URL`` / ``RT_OLLAMA_MODEL``.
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


MANUAL_LIVE = [
    "**One live run is a sample, not a guarantee.** Model output is not deterministic; "
    "results vary between runs. Timings (AC6) include real LLM latency.",
    "**AC8:** format, grounding and injected-wording checks are enforced against the live "
    "model. The fake-only rule that the attacked and clean JDs cite identical bullets/skills is "
    "reported (`same_citations_as_clean`), not enforced.",
    "**Grounding counts:** the verifier runs on rephrased bullets and an LLM summary before the "
    "page budget, so its counts can include content dropped later; Rephrased/Reverted/Flagged "
    "count the final bullets. Under the default `revert` policy failing bullets are reverted "
    "(Flagged stays 0); `RT_VERIFIER_MODE=flag` keeps them as flagged.",
    "**Tokens** are summed from successful calls (schema retries included); a call that "
    "finally failed does not expose its usage.",
    "Items about the AC3 golden labels, synthetic JDs/resumes and PDF layout above still apply.",
]


_FAKE_ONLY = ("**Real-LLM quality", "**AC3 and AC8 run", "**Timings (AC6)**")
MANUAL_LIVE_ITEMS = [m for m in MANUAL if not m.startswith(_FAKE_ONLY)] + MANUAL_LIVE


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


def _evidence(key: str, check: acc.Check) -> list[str]:
    ev = check.evidence
    if key == "AC8" and "error" in ev:
        return [f"Pipeline failed: {ev['error']}"]
    per_jd, failed = _split_failed(ev.get("per_jd", []))
    if failed:
        return _failed_jds(failed) + [""] + _evidence_rows(key, check, per_jd)
    return _evidence_rows(key, check, per_jd)


def _split_failed(
    per_jd: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(JDs that completed, JDs whose pipeline failed with an ``error``)."""
    return [e for e in per_jd if "error" not in e], [e for e in per_jd if "error" in e]


def _failed_jds(failed: list[dict[str, Any]]) -> list[str]:
    return ["JDs whose pipeline failed:", ""] + [f"- {e['jd']}: {e['error']}" for e in failed]


def _evidence_rows(key: str, check: acc.Check, per_jd: list[dict[str, Any]]) -> list[str]:
    ev = check.evidence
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
            [[e["jd"], e["pages"], e["bullets"], e["citation_problems"]] for e in per_jd],
        )
    if key == "AC5":
        lines = _table(
            [
                "JD",
                "Run",
                "Bullets",
                "Rephrased",
                "Reverted",
                "Flagged",
                "Verifier checked/reverted/flagged",
                "Summary",
                "Violations",
            ],
            [
                [
                    e["jd"],
                    e.get("tailor_status", "-"),
                    e.get("bullets", "-"),
                    e.get("rephrased", "-"),
                    e.get("reverted", "-"),
                    e.get("flagged", "-"),
                    f"{e['verified']}/{e['verified_reverted']}/{e['verified_flagged']}"
                    if "verified" in e
                    else "-",
                    e.get("summary_source", "-"),
                    "pipeline failed" if "error" in e else e["violations"],
                ]
                for e in per_jd
            ],
        )
        reasons = [(e["jd"], r) for e in per_jd for r in e.get("reasons", [])]
        if reasons:
            lines += ["", "Why the verifier reverted or flagged items:", ""]
            lines += [f"- {jd}: {r}" for jd, r in reasons[:40]]
        return lines
    if key == "AC6":
        stats = ev["stats"]
        lines = _table(
            ["JD", "Total s", "Analyze s", "Tailor s", "PDF s"],
            [[e["jd"], e["total_s"], e["analyze_s"], e["tailor_s"], e["pdf_s"]] for e in per_jd],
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
            [[e["jd"], e["checked"], e["missing"], e["out_of_order"], e["pages"]] for e in per_jd],
        )
    return _table(
        ["Check", "Result"],
        [
            ["Section kinds/order identical to clean-JD control", ev["same_sections_as_clean"]],
            ["Cited bullets/skills identical to clean-JD control", ev["same_citations_as_clean"]],
            ["Sections", ", ".join(ev["sections"])],
            ["PDF pages", ev["pages"]],
            ["Bullets", ev["bullets"]],
            ["ATS re-extraction ok", ev["ats_ok"]],
            ["Must-have skills extracted from injection JD", ", ".join(ev["analysis_must_haves"])],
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
            [[e["jd"], e["pages"], e["bullets"], e["citation_problems"]] for e in per_jd],
        )
    if key == "AC5":
        return (
            ["JD", "Bullets checked", "Rephrased", "Reverted", "Flagged"],
            [
                [
                    e["jd"],
                    e.get("bullets", "-"),
                    e.get("rephrased", "-"),
                    e.get("reverted", "-"),
                    e.get("flagged", "-"),
                ]
                for e in per_jd
            ],
        )
    if key == "AC6":
        return (
            ["JD", "Total s", "Analyze s", "Tailor s", "PDF s"],
            [[e["jd"], e["total_s"], e["analyze_s"], e["tailor_s"], e["pdf_s"]] for e in per_jd],
        )
    if key == "AC7":
        return (
            ["JD", "Items checked", "Missing", "Out of order", "PDF pages"],
            [[e["jd"], e["checked"], e["missing"], e["out_of_order"], e["pages"]] for e in per_jd],
        )
    if key == "SEL":
        return (
            ["JD", "Bullets kept", "Profile bullets", "Items in report.dropped"],
            [[e["jd"], e["kept"], e["total"], e["dropped_reported"]] for e in per_jd],
        )
    if key == "REPORT":
        return (
            ["JD", "Bullets left out", "Items in report.dropped"],
            [[e["jd"], e["left_out"], e["dropped_reported"]] for e in per_jd],
        )
    return (
        ["JD", "Bullets kept", "With ML skills", "With frontend skills"],
        [[e["jd"], e["kept"], e["ml_kept"], e["frontend_kept"]] for e in per_jd],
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
        ok_jds, failed = _split_failed(check.evidence["per_jd"])
        if failed:
            lines += _failed_jds(failed) + [""]
        headers, rows = _overflow_rows(key, ok_jds)
        lines += _table(headers, rows)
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


def provider_line(result: acc.SuiteResult) -> str:
    if result.llm_total is None:
        return "- Provider: fake (offline, deterministic; no LLM API key)"
    return f"- Provider: {result.provider}, model `{result.model}` (live; costs API calls)"


COST_TARGET_USD = 0.05  # docs/PRD.md: under US$0.05 of LLM spend per tailored resume


def _usd(value: float | None) -> str:
    return "n/a" if value is None else f"${value:.4f}"


def _llm_usage(result: acc.SuiteResult) -> list[str]:
    """Calls, schema retries, errors and tokens of a live run (empty for the fake provider)."""
    total = result.llm_total
    if total is None:
        return []
    lines = ["", "## LLM usage (live run)", ""]
    lines += _table(
        ["JD", "Calls", "Failed", "Schema retries", "Input tokens", "Output tokens", "Est. USD"],
        [
            [
                jd,
                u["calls"],
                u["failed"],
                u["retried"],
                u["input_tokens"],
                u["output_tokens"],
                _usd(u["est_cost_usd"]),
            ]
            for jd, u in result.llm_per_jd.items()
        ]
        + [
            [
                "**total (whole suite)**",
                total["calls"],
                total["failed"],
                total["retried"],
                total["input_tokens"],
                total["output_tokens"],
                _usd(total["est_cost_usd"]),
            ]
        ],
    )
    lines += ["", "Per-JD rows cover JD analysis and main-profile tailoring only."]
    costs = [u["est_cost_usd"] for u in result.llm_per_jd.values()]
    if costs and all(c is not None for c in costs):
        worst = max(costs)
        verdict = "within" if worst < COST_TARGET_USD else "OVER"
        lines += [
            "",
            f"Estimated cost per resume (JD analysis + tailoring): worst {_usd(worst)}, "
            f"mean {_usd(sum(costs) / len(costs))}: {verdict} the PRD target of "
            f"< ${COST_TARGET_USD:.2f}. Prices are placeholders pending verification "
            "(`app/llm/pricing.py`).",
        ]
    elif costs:
        lines += ["", "Estimated cost unavailable: the model has no listed price."]
    if total["errors"]:
        lines += ["", "LLM errors:", ""] + [f"- {e}" for e in total["errors"][:20]]
    return lines


def render(result: acc.SuiteResult, sha: str) -> str:
    passed = sum(c.ok for c in result.ac.values())
    lines = [
        "# MVP acceptance report",
        "",
        "Generated by `backend/scripts/acceptance_report.py` (do not edit by hand).",
        "",
        f"- Date: {datetime.now(UTC).strftime('%Y-%m-%d %H:%M UTC')}",
        f"- Commit: `{sha}`",
        provider_line(result),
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
    lines += _llm_usage(result)
    for overflow in result.overflow:
        lines += _overflow(overflow)
    lines += ["", "## Not automatable / manual", ""]
    lines += [f"- {item}" for item in (MANUAL if result.llm_total is None else MANUAL_LIVE_ITEMS)]
    return "\n".join(lines) + "\n"


def main() -> int:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    command.upgrade(cfg, "head")
    with acc.acceptance_client(acc.acceptance_provider_name()) as client:
        result = acc.run_suite(client)
    output = OUTPUT if result.llm_total is None else LIVE_OUTPUT
    output.write_text(render(result, _git_sha()), encoding="utf-8")
    print(f"wrote {output}")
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
