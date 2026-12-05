"""Render a :class:`TailoredResume` to an ATS-friendly DOCX (FR-12).

Structure only, no layout tricks: the name is a ``Heading 1``, section titles are ``Heading 2``,
bullets are ``List Bullet`` paragraphs, and everything else is a plain paragraph in a standard
font. No tables, text boxes, columns, images, headers or footers; links are plain text.
"""

import io
import re

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor

from app.render.typst import RenderError
from app.schemas.tailored import TailoredEntry, TailoredResume

DOCX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
FONT = "Calibri"
_PAGE_INCHES = {"us-letter": (8.5, 11.0), "a4": (8.27, 11.69)}
MAX_RESUME_CHARS = 30_000


_XML_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


def _clean(text: str) -> str:
    """Drop characters that cannot appear in XML (control characters)."""
    return _XML_ILLEGAL.sub("", text)


def _style_font(style: object, size: float, *, bold: bool | None = None) -> None:
    font = style.font  # type: ignore[attr-defined]
    font.name = FONT
    font.size = Pt(size)
    font.color.rgb = RGBColor(0, 0, 0)
    font.italic = False
    if bold is not None:
        font.bold = bold
    rpr = style.element.get_or_add_rPr()  # type: ignore[attr-defined]
    fonts = rpr.find(qn("w:rFonts"))
    if fonts is not None:
        for attr in ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme", "w:cstheme"):
            if fonts.get(qn(attr)) is not None:
                del fonts.attrib[qn(attr)]
        fonts.set(qn("w:ascii"), FONT)
        fonts.set(qn("w:hAnsi"), FONT)


def _present(*items: str | None) -> list[str]:
    return [i for i in items if i]


def _entry_meta(entry: TailoredEntry) -> str:
    dates = " - ".join(_present(entry.start, entry.end))
    return "  |  ".join(
        _present(", ".join(_present(entry.subtitle, entry.location)), dates, entry.url)
    )


def render_docx(resume: TailoredResume, *, paper: str = "us-letter") -> bytes:
    """Render ``resume`` to DOCX bytes. Raises :class:`RenderError` on bad input."""
    if paper not in _PAGE_INCHES:
        raise RenderError(f"Unknown paper size '{paper}'.")
    if len(resume.model_dump_json()) > MAX_RESUME_CHARS * 2:
        raise RenderError(f"The resume is too long to render (over {MAX_RESUME_CHARS} characters).")
    doc = Document()
    section = doc.sections[0]
    width, height = _PAGE_INCHES[paper]
    section.page_width, section.page_height = Inches(width), Inches(height)
    section.left_margin = section.right_margin = Inches(0.8)
    section.top_margin = section.bottom_margin = Inches(0.7)

    styles = doc.styles
    _style_font(styles["Normal"], 10.5)
    _style_font(styles["Heading 1"], 20, bold=True)
    _style_font(styles["Heading 2"], 12, bold=True)
    _style_font(styles["List Bullet"], 10.5)
    for name in ("Heading 1", "Heading 2"):
        fmt = styles[name].paragraph_format
        fmt.space_before = Pt(10 if name == "Heading 2" else 0)
        fmt.space_after = Pt(3)
    styles["Normal"].paragraph_format.space_after = Pt(2)
    styles["List Bullet"].paragraph_format.space_after = Pt(1)
    doc.core_properties.title = f"{resume.basics.name} - Resume" if resume.basics.name else "Resume"

    basics = resume.basics
    if basics.name:
        doc.add_heading(_clean(basics.name), level=1).alignment = WD_ALIGN_PARAGRAPH.CENTER
    contact = _present(
        basics.location,
        basics.email,
        basics.phone,
        *[f"{link.label}: {link.url}" for link in basics.links],
    )
    if contact:
        doc.add_paragraph(_clean("  |  ".join(contact))).alignment = WD_ALIGN_PARAGRAPH.CENTER

    if resume.summary is not None:
        doc.add_heading("Summary", level=2)
        doc.add_paragraph(_clean(resume.summary.text))

    for sec in resume.sections:
        if not sec.entries:
            continue
        doc.add_heading(_clean(sec.title), level=2)
        for entry in sec.entries:
            if sec.kind == "skills":
                para = doc.add_paragraph()
                if entry.title:
                    para.add_run(_clean(f"{entry.title}: ")).bold = True
                para.add_run(_clean(", ".join(entry.skills)))
                continue
            doc.add_paragraph().add_run(_clean(entry.title)).bold = True
            if meta := _entry_meta(entry):
                doc.add_paragraph(_clean(meta))
            if entry.details:
                doc.add_paragraph(_clean(entry.details))
            if entry.skills:
                para = doc.add_paragraph()
                para.add_run("Technologies: ").bold = True
                para.add_run(_clean(", ".join(entry.skills)))
            for bullet in entry.bullets:
                doc.add_paragraph(_clean(bullet.text), style="List Bullet")

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
