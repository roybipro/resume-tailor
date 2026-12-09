"""Render a :class:`TailoredResume` to an ATS-friendly DOCX (FR-12).

Structure only, no layout tricks: the name is a ``Heading 1``, section titles are ``Heading 2``,
bullets are ``List Bullet`` paragraphs, and everything else is a plain paragraph in a standard
font. No tables, text boxes, columns, images, headers or footers; links are plain text.

Fonts are named explicitly instead of coming from the Word theme: Latin text uses ``FONT`` and
CJK text uses ``EAST_ASIA_FONT``, the first CJK family of the PDF fallback list in
``templates/fonts.typ``. The font table gives it a ``w:altName`` so Word substitutes a common
system CJK font where Noto is not installed. Emoji are left to Word's own glyph fallback.
"""

import io
import re
from typing import Any

from docx import Document
from docx.document import Document as DocumentObject
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.opc.oxml import serialize_part_xml
from docx.oxml import parse_xml
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor

from app.render.typst import RenderError
from app.schemas.tailored import TailoredEntry, TailoredResume

DOCX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
FONT = "Calibri"
# Matches the first CJK family in templates/fonts.typ (the PDF fallback list from PR #42).
EAST_ASIA_FONT = "Noto Sans CJK SC"
# Substitute Word uses when EAST_ASIA_FONT is missing (ships with Windows; Word for Mac maps it).
EAST_ASIA_ALT_FONT = "Microsoft YaHei"
_THEME_FONT_ATTRS = ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme")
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
    _set_explicit_fonts(style.element.get_or_add_rPr())  # type: ignore[attr-defined]


def _set_explicit_fonts(rpr: Any, *, keep_cs_theme: bool = False) -> None:
    """Name the Latin and East Asian fonts on ``rpr`` and drop their theme font references.

    Styles also drop ``w:cstheme`` so complex scripts inherit the document default;
    ``keep_cs_theme`` leaves it in place on the document defaults.
    """
    fonts = rpr.find(qn("w:rFonts"))
    if fonts is None:
        fonts = rpr.makeelement(qn("w:rFonts"), {})
        rpr.insert(0, fonts)
    attrs = _THEME_FONT_ATTRS if keep_cs_theme else (*_THEME_FONT_ATTRS, "w:cstheme")
    for attr in attrs:
        if fonts.get(qn(attr)) is not None:
            del fonts.attrib[qn(attr)]
    fonts.set(qn("w:ascii"), FONT)
    fonts.set(qn("w:hAnsi"), FONT)
    fonts.set(qn("w:eastAsia"), EAST_ASIA_FONT)


def _set_document_defaults(doc: DocumentObject) -> None:
    """Apply explicit fonts to ``w:docDefaults`` so unstyled runs never fall back to the theme."""
    styles_el = doc.styles.element
    defaults = styles_el.find(qn("w:docDefaults"))
    if defaults is None:
        defaults = styles_el.makeelement(qn("w:docDefaults"), {})
        styles_el.insert(0, defaults)
    rpr_default = defaults.find(qn("w:rPrDefault"))
    if rpr_default is None:
        rpr_default = defaults.makeelement(qn("w:rPrDefault"), {})
        defaults.insert(0, rpr_default)
    rpr = rpr_default.find(qn("w:rPr"))
    if rpr is None:
        rpr = rpr_default.makeelement(qn("w:rPr"), {})
        rpr_default.append(rpr)
    _set_explicit_fonts(rpr, keep_cs_theme=True)


def _register_east_asia_font(doc: DocumentObject) -> None:
    """Add ``EAST_ASIA_FONT`` to the font table with a common substitute as ``w:altName``."""
    rels = doc.part.rels.values()
    part = next((r.target_part for r in rels if r.reltype.endswith("/fontTable")), None)
    if part is None:
        return
    table = parse_xml(part.blob)
    for font in table.findall(qn("w:font")):
        if font.get(qn("w:name")) == EAST_ASIA_FONT:
            return
    font = table.makeelement(qn("w:font"), {qn("w:name"): EAST_ASIA_FONT})
    for tag, val in (
        ("w:altName", EAST_ASIA_ALT_FONT),
        ("w:charset", "86"),  # GB2312
        ("w:family", "swiss"),
        ("w:pitch", "variable"),
    ):
        font.append(font.makeelement(qn(tag), {qn("w:val"): val}))
    table.append(font)
    part._blob = serialize_part_xml(table)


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
    _set_document_defaults(doc)
    _register_east_asia_font(doc)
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
