"""ATS re-extraction check: can a parser recover every heading, entry title and bullet?

The PDF text is extracted with pypdf (the same library the upload parser uses), normalised
(whitespace, ligatures, hyphenation, smart quotes, bullet glyphs) and every expected item is
searched for sequentially and without overlap: each item must start at or after the end of the
previous match, so a short item cannot be satisfied by text that belongs to another item. An item
that is only found in unconsumed text before the cursor is reported as ``out_of_order``.
"""

import io
import re
import unicodedata

from pydantic import BaseModel
from pypdf import PdfReader

from app.parsing.extract import extract_text
from app.schemas.tailored import TailoredResume

_TRANSLATE = str.maketrans(
    {
        "ﬁ": "fi",
        "ﬂ": "fl",
        "ﬀ": "ff",
        "ﬃ": "ffi",
        "ﬄ": "ffl",
        "ﬅ": "st",
        "ﬆ": "st",
        "‘": "'",
        "’": "'",
        "‚": "'",
        "“": '"',
        "”": '"',
        "„": '"',
        "–": "-",
        "—": "-",
        "−": "-",
        "‐": "-",
        "‑": "-",
        "•": " ",
        "▪": " ",
        "◦": " ",
        "∙": " ",
        "·": " ",
        "\xa0": " ",
        "­": "",
        "​": "",
    }
)
_HYPHEN_BREAK = re.compile(r"(\w)-\s*\n\s*(\w)")
_NON_TEXT = re.compile(r"\s+")
# Zero-width and direction marks (incl. the emoji ZWJ) that the upload parser strips; dropping
# them on both sides keeps sequences such as "👩‍💻" matchable after DOCX re-extraction.
_ZERO_WIDTH = re.compile("[\u200b-\u200f\ufeff]")


def normalise(text: str) -> str:
    """Casefolded, whitespace-collapsed text with ligatures, quotes, dashes and bullets unified."""
    text = _HYPHEN_BREAK.sub(r"\1\2", text)
    text = _ZERO_WIDTH.sub("", unicodedata.normalize("NFC", text).translate(_TRANSLATE))
    # Hyphens are dropped on both sides so "well-known" matches however the line was broken.
    return _NON_TEXT.sub("", text).replace("-", "").casefold()


class AtsItem(BaseModel):
    kind: str
    text: str
    found: bool
    in_order: bool = True


class AtsReport(BaseModel):
    ok: bool
    page_count: int
    checked: int
    missing: list[AtsItem]
    out_of_order: list[AtsItem]


def extract_pdf_text(pdf: bytes) -> tuple[str, int]:
    reader = PdfReader(io.BytesIO(pdf))
    pages = [page.extract_text() or "" for page in reader.pages]
    return "\n".join(pages), len(pages)


def _expected_items(resume: TailoredResume) -> list[tuple[str, str]]:
    items: list[tuple[str, str]] = []
    if resume.basics.name:
        items.append(("name", resume.basics.name))
    if resume.summary is not None:
        items.append(("heading", "Summary"))
        items.append(("summary", resume.summary.text))
    for section in resume.sections:
        if not section.entries:
            continue  # the template skips empty sections
        items.append(("heading", section.title))
        for entry in section.entries:
            if entry.title:
                items.append(("entry", entry.title))
            if entry.subtitle:
                items.append(("subtitle", entry.subtitle))
            if entry.skills:
                items.append(("skills", ", ".join(entry.skills)))
            items.extend(("bullet", b.text) for b in entry.bullets)
    return items


def _match_items(
    raw: str, expected: list[tuple[str, str]]
) -> tuple[str, list[AtsItem], list[AtsItem]]:
    """Sequentially match ``expected`` in ``raw``; return (normalised text, missing, misordered)."""
    haystack = normalise(raw)
    masked = haystack  # same text with already-matched spans blanked out
    cursor = 0
    missing: list[AtsItem] = []
    misordered: list[AtsItem] = []
    for kind, text in expected:
        needle = normalise(text)
        if not needle:
            continue
        at = haystack.find(needle, cursor)
        if at >= 0 and masked.startswith(needle, at):
            end = at + len(needle)
            masked = masked[:at] + "\0" * len(needle) + masked[end:]
            cursor = end
        elif (earlier := masked.find(needle)) >= 0:
            end = earlier + len(needle)
            masked = masked[:earlier] + "\0" * len(needle) + masked[end:]
            misordered.append(AtsItem(kind=kind, text=text, found=True, in_order=False))
        else:
            missing.append(AtsItem(kind=kind, text=text, found=False))
    return haystack, missing, misordered


def ats_check(pdf: bytes, resume: TailoredResume) -> AtsReport:
    """Verify headings, entry titles, skills and bullets are recoverable, in order, from ``pdf``."""
    raw, pages = extract_pdf_text(pdf)
    expected = _expected_items(resume)
    haystack, missing, misordered = _match_items(raw, expected)
    return AtsReport(
        ok=not missing and not misordered and pages >= 1 and bool(haystack),
        page_count=pages,
        checked=len(expected),
        missing=missing,
        out_of_order=misordered,
    )


def docx_ats_check(data: bytes, resume: TailoredResume) -> AtsReport:
    """Re-extract a DOCX with the upload parser and verify every item is recovered in order.

    Also requires the name and section headings to carry a real ``Heading`` style and bullets
    to be list paragraphs, since that is what makes a DOCX machine-readable.
    """
    doc = extract_text(data, "resume.docx", None)
    expected = _expected_items(resume)
    haystack, missing, misordered = _match_items(doc.text, expected)
    headings = {normalise(x.text) for x in doc.lines if (x.style or "").startswith("Heading")}
    listed = {normalise(x.text) for x in doc.lines if x.is_list}
    for kind, text in expected:
        if kind in ("name", "heading") and normalise(text) not in headings:
            missing.append(AtsItem(kind=f"{kind}_style", text=text, found=False))
        elif kind == "bullet" and normalise(text) not in listed:
            missing.append(AtsItem(kind="bullet_style", text=text, found=False))
    return AtsReport(
        ok=not missing and not misordered and bool(haystack),
        page_count=doc.page_count,
        checked=len(expected),
        missing=missing,
        out_of_order=misordered,
    )
