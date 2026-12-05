"""Render a :class:`TailoredResume` to PDF with the ``typst`` CLI.

User text never becomes Typst source: the resume is written to ``data.json`` and the bundled
template reads it with ``json(...)``, so markup such as ``#import`` or ``]`` renders literally.
Each render uses a throw-away temp directory (``--root``) that is deleted afterwards; nothing is
cached on disk. Typst has no network access unless a template imports a package, and ours does
not.
"""

import io
import json
import logging
import os
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from pypdf import PdfReader

from app.core.config import get_settings
from app.schemas.tailored import TailoredResume

Template = Literal["classic", "modern", "compact"]
Paper = Literal["us-letter", "a4"]

TEMPLATE_INFO: dict[str, str] = {
    "classic": "Serif, single column, ruled section headings. The safe default.",
    "modern": "Sans-serif with a subtle accent rule under headings; still single column.",
    "compact": "Tighter spacing, smaller margins and type for dense one-page resumes.",
}
TEMPLATES: tuple[str, ...] = tuple(TEMPLATE_INFO)
PAPERS: tuple[str, ...] = ("us-letter", "a4")
RENDER_TIMEOUT_SECONDS = 20.0
RENDER_QUEUE_TIMEOUT_SECONDS = 10.0
MAX_RESUME_CHARS = 30_000

logger = logging.getLogger("app.render")
_SLOTS = threading.BoundedSemaphore(max(1, get_settings().render_max_concurrency))

_TEMPLATE_DIR = Path(__file__).parent / "templates"
_PAPER_TO_TYPST = {"us-letter": "us-letter", "a4": "a4"}


class RenderError(Exception):
    """Rendering failed; the message is safe to show to API clients."""


class RenderBusyError(Exception):
    """All render slots are in use; the caller should retry later."""


def _total_text_chars(value: object) -> int:
    if isinstance(value, str):
        return len(value)
    if isinstance(value, dict):
        return sum(_total_text_chars(v) for v in value.values())
    if isinstance(value, list):
        return sum(_total_text_chars(v) for v in value)
    return 0


def typst_binary() -> str | None:
    return shutil.which("typst")


def typst_available() -> bool:
    return typst_binary() is not None


def font_path_args() -> list[str]:
    """``--font-path`` arguments for the directories in ``RT_FONT_PATHS`` (os.pathsep separated).

    System fonts stay enabled (``--ignore-system-fonts`` is not passed), so fonts installed by the
    OS packages (e.g. ``fonts-noto-cjk``) are found too; these paths add to them.
    """
    # typst runs with cwd=<temp root>, so relative entries must be made absolute here.
    parts = [x.strip() for x in get_settings().font_paths.split(os.pathsep) if x.strip()]
    return [
        arg for part in parts for arg in ("--font-path", str(Path(part).expanduser().resolve()))
    ]


def stage_template(root: Path, template_path: Path) -> None:
    """Copy the template (as ``main.typ``) and the shared ``fonts.typ`` into the render root."""
    (root / "main.typ").write_text(template_path.read_text("utf-8"), "utf-8")
    (root / "fonts.typ").write_text((_TEMPLATE_DIR / "fonts.typ").read_text("utf-8"), "utf-8")


def _summarise_stderr(stderr: str, root: Path, limit: int = 400) -> str:
    """Short stderr summary for logs only, with the temp dir path removed."""
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    text = " ".join(lines[:4]).replace(str(root), "<tmp>")
    return text[:limit] if text else "no details"


def render_pdf(
    resume: TailoredResume, *, template: str = "classic", paper: str = "us-letter"
) -> bytes:
    """Render ``resume`` to PDF bytes. Raises :class:`RenderError` on any failure."""
    if template not in TEMPLATES:
        raise RenderError(f"Unknown template '{template}'.")
    if paper not in _PAPER_TO_TYPST:
        raise RenderError(f"Unknown paper size '{paper}'.")
    binary = typst_binary()
    if binary is None:
        raise RenderError("The typst CLI is not installed.")
    template_path = _TEMPLATE_DIR / f"{template}.typ"
    dumped = resume.model_dump(mode="json")
    if _total_text_chars(dumped) > MAX_RESUME_CHARS:
        raise RenderError(f"The resume is too long to render (over {MAX_RESUME_CHARS} characters).")
    payload = json.dumps({"paper": _PAPER_TO_TYPST[paper], "resume": dumped}, ensure_ascii=False)
    if not _SLOTS.acquire(timeout=RENDER_QUEUE_TIMEOUT_SECONDS):
        raise RenderBusyError("The renderer is busy; try again shortly.")
    try:
        return _compile(binary, template_path, payload)
    finally:
        _SLOTS.release()


def _compile(binary: str, template_path: Path, payload: str) -> bytes:
    with tempfile.TemporaryDirectory(prefix="rt-render-") as tmp:
        root = Path(tmp)
        (root / "data.json").write_text(payload, "utf-8")
        stage_template(root, template_path)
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
            logger.warning(
                "typst compile failed (exit %s): %s",
                proc.returncode,
                _summarise_stderr(proc.stderr, root),
            )
            raise RenderError("The resume could not be compiled to PDF.")
        return out.read_bytes()


def count_pages(pdf: bytes) -> int:
    try:
        return len(PdfReader(io.BytesIO(pdf)).pages)
    except Exception as exc:  # pypdf raises many unrelated types on malformed input
        raise RenderError("The PDF could not be read.") from exc


def make_page_counter(
    template: str = "classic", paper: str = "us-letter"
) -> Callable[[TailoredResume], int]:
    """Return ``page_counter(resume) -> pages``: renders and counts pages (budget-fitter hook)."""

    def page_counter(resume: TailoredResume) -> int:
        return count_pages(render_pdf(resume, template=template, paper=paper))

    return page_counter
