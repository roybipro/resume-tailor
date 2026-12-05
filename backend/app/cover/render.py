"""Render a :class:`CoverLetter` to PDF with the ``typst`` CLI (template ``cover.typ``).

Same rules as :mod:`app.render.typst`: the letter is written to ``data.json`` and the bundled
template reads it with ``json(...)``, so no user or JD text ever becomes Typst source. Each
render uses a throw-away temp directory that is deleted afterwards.
"""

import json
import logging
import subprocess
import tempfile
import threading
from pathlib import Path

from app.core.config import get_settings
from app.cover.schemas import CoverLetter
from app.render.typst import (
    RenderBusyError,
    RenderError,
    font_path_args,
    stage_template,
    typst_binary,
)

PAPERS: tuple[str, ...] = ("us-letter", "a4")
RENDER_TIMEOUT_SECONDS = 20.0
RENDER_QUEUE_TIMEOUT_SECONDS = 10.0
TEMPLATE_PATH = Path(__file__).resolve().parent.parent / "render" / "templates" / "cover.typ"

logger = logging.getLogger("app.cover.render")
_SLOTS = threading.BoundedSemaphore(max(1, get_settings().render_max_concurrency))


def render_cover_pdf(letter: CoverLetter, *, paper: str = "us-letter") -> bytes:
    """Render ``letter`` to PDF bytes. Raises ``RenderError`` / ``RenderBusyError``."""
    if paper not in PAPERS:
        raise RenderError(f"Unknown paper size '{paper}'.")
    binary = typst_binary()
    if binary is None:
        raise RenderError("The typst CLI is not installed.")
    payload = json.dumps(
        {"paper": paper, "letter": letter.model_dump(mode="json")}, ensure_ascii=False
    )
    if not _SLOTS.acquire(timeout=RENDER_QUEUE_TIMEOUT_SECONDS):
        raise RenderBusyError("The renderer is busy; try again shortly.")
    try:
        return _compile(binary, payload)
    finally:
        _SLOTS.release()


def _compile(binary: str, payload: str) -> bytes:
    with tempfile.TemporaryDirectory(prefix="rt-cover-") as tmp:
        root = Path(tmp)
        (root / "data.json").write_text(payload, "utf-8")
        stage_template(root, TEMPLATE_PATH)
        out = root / "out.pdf"
        try:
            proc = subprocess.run(  # noqa: S603 - fixed argv, no shell, no user text in args
                [binary, "compile", "--root", str(root), "--diagnostic-format", "short"]
                + font_path_args()
                + [str(root / "main.typ"), str(out)],
                capture_output=True,
                text=True,
                timeout=RENDER_TIMEOUT_SECONDS,
                cwd=root,
                env={"PATH": "/usr/bin:/bin", "HOME": str(root), "SOURCE_DATE_EPOCH": "0"},
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise RenderError(
                f"Rendering timed out after {RENDER_TIMEOUT_SECONDS:g} seconds."
            ) from exc
        except OSError as exc:
            raise RenderError("The typst CLI could not be started.") from exc
        if proc.returncode != 0 or not out.exists():
            stderr = " ".join(proc.stderr.split())[:400].replace(str(root), "<tmp>")
            logger.warning("typst compile failed (exit %s): %s", proc.returncode, stderr)
            raise RenderError("The cover letter could not be compiled to PDF.")
        return out.read_bytes()
