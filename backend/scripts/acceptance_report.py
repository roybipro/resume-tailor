"""Run the MVP acceptance checks and write ``docs/ACCEPTANCE.md``.

Usage (from ``backend/``, Postgres up, Typst installed)::

    uv run python scripts/acceptance_report.py

Uses the dedicated test database (``RT_TEST_DATABASE_URL`` or the default test URL) and the
offline fake provider; every write is rolled back.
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
            [[e["jd"], e["pages"], e["bullets"], e["citation_problems"]] for e in per_jd],
        )
    if key == "AC5":
        return _table(
            ["JD", "Bullets checked", "Rephrased", "Reverted", "Violations"],
            [[e["jd"], e["bullets"], e["rephrased"], e["reverted"], 0] for e in per_jd]
            if check.ok
            else [
                [e["jd"], e["bullets"], e["rephrased"], e["reverted"], "see failures"]
                for e in per_jd
            ],
        )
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
            ["JD", "Bullets checked", "Rephrased", "Reverted"],
            [[e["jd"], e["bullets"], e["rephrased"], e["reverted"]] for e in per_jd],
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
        headers, rows = _overflow_rows(key, check.evidence["per_jd"])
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


def render(result: acc.SuiteResult, sha: str) -> str:
    passed = sum(c.ok for c in result.ac.values())
    lines = [
        "# MVP acceptance report",
        "",
        "Generated by `backend/scripts/acceptance_report.py` (do not edit by hand).",
        "",
        f"- Date: {datetime.now(UTC).strftime('%Y-%m-%d %H:%M UTC')}",
        f"- Commit: `{sha}`",
        "- Provider: fake (offline, deterministic; no LLM API key)",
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
    lines += ["", "## Not automatable / manual", ""]
    lines += [f"- {item}" for item in MANUAL]
    return "\n".join(lines) + "\n"


def main() -> int:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    command.upgrade(cfg, "head")
    with acc.acceptance_client() as client:
        result = acc.run_suite(client)
    OUTPUT.write_text(render(result, _git_sha()), encoding="utf-8")
    print(f"wrote {OUTPUT}")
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
