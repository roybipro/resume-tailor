"""Render a :class:`TailoredResume` to an ATS-friendly DOCX (FR-12).

Structure only, no layout tricks: the name is a ``Heading 1``, section titles are ``Heading 2``,
bullets are ``List Bullet`` paragraphs, and everything else is a plain paragraph in a standard
font. No tables, text boxes, columns, images, headers or footers; links are plain text.

Fonts are named explicitly instead of coming from the Word theme: Latin text uses ``FONT``.
The East Asian font is chosen per run from the script of its text (:func:`east_asia_font_for`):
kana present -> Noto Sans CJK JP (``ja-JP``), Hangul -> KR (``ko-KR``), otherwise Han-only ->
SC (``zh-CN``), or TC (``zh-TW``) when a Traditional language hint is given. Kana beats Han
(Japanese uses kanji) and Hangul beats Han. A Han-only run inside a document that has kana or
Hangul elsewhere takes the document script (:func:`document_script`: the more frequent of JP and
KR, JP on a tie), so 株式会社 in a Japanese resume is not rendered with SC glyph forms.
The run also gets ``w:lang``/``w:eastAsia`` so Word
picks the matching glyph forms. Text without CJK is left alone and inherits the defaults.

The schemas carry no language field (``TailoredResume`` / ``Profile`` have none), so no hint is
passed by :func:`render_docx` and Han-only text defaults to SC; ``lang_hint`` exists on the helper
for when one is added. Document defaults and styles name SC, the first family of the PDF fallback
list in ``templates/fonts.typ`` (SC, JP, KR, ...; the PDF has no TC entry and no per-script choice,
Typst simply takes the first installed family with the glyph). The font table registers SC plus
only the families actually used, each with a ``w:altName`` so Word substitutes a common system CJK
font where Noto is not installed. Emoji are left to Word's own glyph fallback.
"""

import io
import re
from collections.abc import Iterable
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
FONT_JP = "Noto Sans CJK JP"
FONT_KR = "Noto Sans CJK KR"
FONT_TC = "Noto Sans CJK TC"
# font -> (w:altName, w:charset) for the font table.
_FONT_TABLE: dict[str, tuple[str, str]] = {
    EAST_ASIA_FONT: (EAST_ASIA_ALT_FONT, "86"),  # GB2312
    FONT_JP: ("Yu Gothic", "80"),  # Shift-JIS
    FONT_KR: ("Malgun Gothic", "81"),  # Hangul
    FONT_TC: ("Microsoft JhengHei", "88"),  # Big5
}
# U+30FB (katakana middle dot) is shared punctuation, not kana; U+30FC (long vowel mark) counts.
_KANA = re.compile("[\u3040-\u30fa\u30fc-\u30ff\u31f0-\u31ff\uff66-\uff9f\U0001b000-\U0001b16f]")
_HANGUL = re.compile(
    "[\u1100-\u11ff\u3130-\u318f\u3200-\u321e\u3260-\u327e\ua960-\ua97f\uac00-\ud7ff\uffa0-\uffdc]"
)
_HAN = re.compile(
    "[\u2e80-\u2fdf\u3005\u3007\u3021-\u3029\u3038-\u303b\u3400-\u4dbf\u4e00-\u9fff"
    "\uf900-\ufaff\U00020000-\U0002fa1f\U00030000-\U000323af]"
)
_TRADITIONAL_HINTS = ("zh-hant", "zh-tw", "zh-hk", "zh-mo")
_THEME_FONT_ATTRS = ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme")
_PAGE_INCHES = {"us-letter": (8.5, 11.0), "a4": (8.27, 11.69)}
MAX_RESUME_CHARS = 30_000


_XML_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


def _clean(text: str) -> str:
    """Drop characters that cannot appear in XML (control characters)."""
    return _XML_ILLEGAL.sub("", text)


def east_asia_font_for(
    text: str, lang_hint: str | None = None, default: tuple[str, str] | None = None
) -> tuple[str, str] | None:
    """Return ``(font, w:lang value)`` for the East Asian script of ``text``, or None if no CJK.

    Kana -> JP, else Hangul -> KR. Han-only text uses ``default`` (the document script from
    :func:`document_script`) when given, else SC, or TC when ``lang_hint`` is zh-Hant, zh-TW,
    zh-HK or zh-MO (case and ``_``/``-`` insensitive).
    """
    if _KANA.search(text):
        return FONT_JP, "ja-JP"
    if _HANGUL.search(text):
        return FONT_KR, "ko-KR"
    if _HAN.search(text):
        if default is not None:
            return default
        hint = (lang_hint or "").strip().lower().replace("_", "-")
        if hint.startswith(_TRADITIONAL_HINTS):
            return FONT_TC, "zh-TW"
        return EAST_ASIA_FONT, "zh-CN"
    return None


def document_script(texts: Iterable[str]) -> tuple[str, str] | None:
    """JP or KR if any text has kana or Hangul (the more frequent wins, JP on a tie), else None."""
    kana = hangul = 0
    for text in texts:
        kana += len(_KANA.findall(text))
        hangul += len(_HANGUL.findall(text))
    if not kana and not hangul:
        return None
    return (FONT_KR, "ko-KR") if hangul > kana else (FONT_JP, "ja-JP")


def _document_texts(resume: TailoredResume) -> list[str]:
    """Every string :func:`render_docx` writes, for deciding the document script."""
    basics = resume.basics
    texts = [
        basics.name,
        basics.location,
        basics.email,
        basics.phone,
        *[f"{link.label}: {link.url}" for link in basics.links],
    ]
    if resume.summary is not None:
        texts.append(resume.summary.text)
    for sec in resume.sections:
        texts.append(sec.title)
        for entry in sec.entries:
            texts += [entry.title, _entry_meta(entry), entry.details or "", *entry.skills]
            texts += [bullet.text for bullet in entry.bullets]
    return [_clean(t) for t in texts if t]


def _add_run(
    para: Any,
    text: str,
    used: set[str],
    default: tuple[str, str] | None = None,
    *,
    bold: bool = False,
) -> Any:
    """Append a run, giving it the East Asian font and language of its text when it has CJK."""
    run = para.add_run(_clean(text))
    if bold:
        run.bold = True
    if (choice := east_asia_font_for(run.text, default=default)) is not None:
        font, lang = choice
        used.add(font)
        rpr = run._r.get_or_add_rPr()
        fonts = rpr.get_or_add_rFonts()
        fonts.set(qn("w:eastAsia"), font)
        rpr.append(rpr.makeelement(qn("w:lang"), {qn("w:eastAsia"): lang}))
    return run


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


def _register_east_asia_fonts(doc: DocumentObject, used: set[str]) -> None:
    """Add the default SC font and every font in ``used`` to the font table with ``w:altName``."""
    rels = doc.part.rels.values()
    part = next((r.target_part for r in rels if r.reltype.endswith("/fontTable")), None)
    if part is None:
        return
    table = parse_xml(part.blob)
    existing = {f.get(qn("w:name")) for f in table.findall(qn("w:font"))}
    for name in sorted(used | {EAST_ASIA_FONT}):
        if name in existing:
            continue
        alt, charset = _FONT_TABLE[name]
        font = table.makeelement(qn("w:font"), {qn("w:name"): name})
        for tag, val in (
            ("w:altName", alt),
            ("w:charset", charset),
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

    used: set[str] = set()
    script = document_script(_document_texts(resume))

    def add_para(text: str = "", style: str | None = None) -> Any:
        p = doc.add_paragraph(style=style)
        if text:
            _add_run(p, text, used, script)
        return p

    def heading(text: str, level: int) -> Any:
        p = doc.add_heading(level=level)
        _add_run(p, text, used, script)
        return p

    basics = resume.basics
    if basics.name:
        heading(basics.name, 1).alignment = WD_ALIGN_PARAGRAPH.CENTER
    contact = _present(
        basics.location,
        basics.email,
        basics.phone,
        *[f"{link.label}: {link.url}" for link in basics.links],
    )
    if contact:
        add_para("  |  ".join(contact)).alignment = WD_ALIGN_PARAGRAPH.CENTER

    if resume.summary is not None:
        heading("Summary", 2)
        add_para(resume.summary.text)

    for sec in resume.sections:
        if not sec.entries:
            continue
        heading(sec.title, 2)
        for entry in sec.entries:
            if sec.kind == "skills":
                p = add_para()
                if entry.title:
                    _add_run(p, f"{entry.title}: ", used, script, bold=True)
                _add_run(p, ", ".join(entry.skills), used, script)
                continue
            _add_run(add_para(), entry.title, used, script, bold=True)
            if meta := _entry_meta(entry):
                add_para(meta)
            if entry.details:
                add_para(entry.details)
            if entry.skills:
                p = add_para()
                _add_run(p, "Technologies: ", used, script, bold=True)
                _add_run(p, ", ".join(entry.skills), used, script)
            for bullet in entry.bullets:
                add_para(bullet.text, "List Bullet")

    _register_east_asia_fonts(doc, used)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
