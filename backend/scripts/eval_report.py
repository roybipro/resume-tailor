"""Evaluate the tailoring pipeline against the PRD success metrics and write ``docs/EVAL.md``.

Usage (from ``backend/``, Postgres up, Typst installed)::

    uv run python scripts/eval_report.py [--provider fake] [--out ../docs/EVAL.md]

Runs every JD in ``eval/corpus.json`` through the HTTP API on the dedicated test database
(``RT_TEST_DATABASE_URL`` or the default test URL); every write is rolled back. ``--provider
anthropic`` / ``ollama`` call a real LLM and must be chosen explicitly (they need the usual
``ANTHROPIC_API_KEY`` / ``RT_OLLAMA_*`` configuration). Exit status is non-zero only when a PRD
metric misses its MVP target.
"""

import argparse
import os
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = BACKEND_DIR.parent
DEFAULT_TEST_DATABASE_URL = "postgresql+psycopg://resume:resume@localhost:5434/resume_tailor_test"
os.environ["RT_DATABASE_URL"] = os.getenv("RT_TEST_DATABASE_URL") or DEFAULT_TEST_DATABASE_URL
os.environ["RT_STORAGE_DIR"] = tempfile.mkdtemp(prefix="rt-eval-")
os.environ["RT_FERNET_KEY"] = ""
sys.path.insert(0, str(BACKEND_DIR))

from alembic.config import Config  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from alembic import command  # noqa: E402
from app.db.session import engine  # noqa: E402
from app.eval import acceptance as acc  # noqa: E402
from app.eval import metrics  # noqa: E402

DEFAULT_OUTPUT = REPO_DIR / "docs" / "EVAL.md"


def _git_sha() -> str:
    out = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],
        cwd=REPO_DIR,
        capture_output=True,
        text=True,
        check=False,
    )
    return out.stdout.strip() or "unknown"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0] if __doc__ else None)
    parser.add_argument("--provider", choices=metrics.PROVIDERS, default="fake")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--jd", action="append", help="only evaluate this JD id (repeatable)")
    args = parser.parse_args(argv)

    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    command.upgrade(cfg, "head")

    entries = metrics.load_corpus(only=args.jd)
    if not entries:
        print("no JDs selected", file=sys.stderr)
        return 2
    with Session(engine) as session:
        tracked = metrics.tracked_in_app(session)
    with acc.acceptance_client() as client:
        result = metrics.run_eval(client, entries, args.provider)
    rows = metrics.summarize(result.results, tracked)
    report = metrics.render_report(
        result, rows, date=datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"), commit=_git_sha()
    )
    out: Path = args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report, encoding="utf-8")
    print(f"wrote {out}")
    for row in rows:
        print(f"{row.mvp:4} / {row.v12:4}  {row.name}: {row.result}")
    return metrics.exit_code(rows)


if __name__ == "__main__":
    raise SystemExit(main())
