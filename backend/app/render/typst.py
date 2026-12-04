"""Render a :class:`TailoredResume` to PDF with the ``typst`` CLI.

User text never becomes Typst source: the resume is written to ``data.json`` and the bundled
template reads it with ``json(...)``, so markup such as ``#import`` or ``]`` renders literally.
Each render uses a throw-away temp directory (``--root``) that is deleted afterwards; nothing is
cached on disk. Typst has no network access unless a template imports a package, and ours does
not.
"""

import io
import json
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from pypdf import PdfReader

from app.schemas.tailored import TailoredResume

Template = Literal["classic"]
Paper = Literal["us-letter", "a4"]

TEMPLATES: tuple[str, ...] = ("classic",)
PAPERS: tuple[str, ...] = ("us-letter", "a4")
RENDER_TIMEOUT_SECONDS = 20.0

_TEMPLATE_DIR = Path(__file__).parent / "templates"
_PAPER_TO_TYPST = {"us-letter": "us-letter", "a4": "a4"}


class RenderError(Exception):
    """Rendering failed; the message is safe to show to API clients."""


def typst_binary() -> str | None:
    return shutil.which("typst")


def typst_available() -> bool:
    return typst_binary() is not None


def _summarise_stderr(stderr: str, limit: int = 400) -> str:
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    text = " ".join(lines[:4])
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
    payload = json.dumps(
        {"paper": _PAPER_TO_TYPST[paper], "resume": resume.model_dump(mode="json")},
        ensure_ascii=False,
    )
    with tempfile.TemporaryDirectory(prefix="rt-render-") as tmp:
        root = Path(tmp)
        (root / "data.json").write_text(payload, "utf-8")
        (root / "main.typ").write_text(template_path.read_text("utf-8"), "utf-8")
        out = root / "out.pdf"
        try:
            proc = subprocess.run(  # noqa: S603 - fixed argv, no shell, no user text in args
                [binary, "compile", "--root", str(root), "--diagnostic-format", "short"]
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
            raise RenderError(f"Typst failed: {_summarise_stderr(proc.stderr)}")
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
