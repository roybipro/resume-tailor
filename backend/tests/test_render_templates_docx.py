import io
import re
import shutil
import zipfile
from pathlib import Path

import pytest
from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import qn
from fastapi.testclient import TestClient

from app.parsing.extract import extract_text
from app.render.ats import ats_check, docx_ats_check, extract_pdf_text, normalise
from app.render.docx import (
    EAST_ASIA_ALT_FONT,
    EAST_ASIA_FONT,
    FONT,
    FONT_JP,
    FONT_KR,
    FONT_TC,
    document_script,
    east_asia_font_for,
    render_docx,
)
from app.render.typst import TEMPLATE_INFO, RenderError, count_pages, make_page_counter, render_pdf
from app.schemas.tailored import TailoredBullet, TailoredResume
from tests.render_support import sample_resume

needs_typst = pytest.mark.skipif(shutil.which("typst") is None, reason="typst is not on PATH")
TEMPLATES = ["classic", "modern", "compact"]


@pytest.fixture(scope="module")
def sample() -> TailoredResume:
    return sample_resume()


def test_registry_lists_three_templates(client: TestClient) -> None:
    res = client.get("/render/templates")
    assert res.status_code == 200
    assert [t["name"] for t in res.json()] == TEMPLATES
    assert all(t["description"] for t in res.json())
    assert list(TEMPLATE_INFO) == TEMPLATES


@needs_typst
@pytest.mark.parametrize("template", TEMPLATES)
@pytest.mark.parametrize("paper", ["us-letter", "a4"])
def test_template_one_page_and_ats(sample: TailoredResume, template: str, paper: str) -> None:
    pdf = render_pdf(sample, template=template, paper=paper)
    assert count_pages(pdf) == 1
    report = ats_check(pdf, sample)
    assert report.ok, report
    assert make_page_counter(template, paper)(sample) == 1


@needs_typst
@pytest.mark.parametrize("template", ["modern", "compact"])
def test_hostile_text_renders_literally(sample: TailoredResume, template: str) -> None:
    hostile = [
        '#import "x": *',
        "stray ] bracket and [ another",
        "cost $5 and $x^2$",
        '#read("/etc/passwd")',
    ]
    resume = sample.model_copy(deep=True)
    entry = resume.sections[0].entries[0]
    entry.bullets = [
        TailoredBullet(source_bullet_id=f"h{i}", text=t, original_text=t)
        for i, t in enumerate(hostile)
    ]
    entry.title = "Acme #emph[Corp] ]"
    text = normalise(extract_pdf_text(render_pdf(resume, template=template))[0])
    for item in [*hostile, entry.title]:
        assert normalise(item) in text, item


@needs_typst
def test_template_endpoints(client: TestClient, sample: TailoredResume) -> None:
    body = sample.model_dump(mode="json")
    for template in TEMPLATES:
        res = client.post(f"/render/pdf?template={template}", json=body)
        assert res.status_code == 200 and res.content.startswith(b"%PDF-")


def test_docx_recovers_headings_and_bullets(sample: TailoredResume) -> None:
    data = render_docx(sample)
    report = docx_ats_check(data, sample)
    assert report.ok, report
    assert report.checked > 10 and report.missing == [] and report.out_of_order == []
    doc = Document(io.BytesIO(data))
    styles = [p.style.name for p in doc.paragraphs if p.style is not None]
    assert "Heading 1" in styles and "Heading 2" in styles and "List Bullet" in styles
    assert doc.tables == [] and len(doc.sections) == 1
    assert not doc.sections[0].header.paragraphs[0].text
    assert sum(s == "List Bullet" for s in styles) == len(list(sample.iter_bullets()))


def test_docx_ats_detects_missing_text(sample: TailoredResume) -> None:
    other = sample.model_copy(deep=True)
    bullet = other.sections[0].entries[0].bullets[0]
    bullet.text = bullet.original_text = "Totally absent bullet zzqx"
    assert not docx_ats_check(render_docx(sample), other).ok


def test_docx_paper_sizes_and_errors(sample: TailoredResume) -> None:
    letter = Document(io.BytesIO(render_docx(sample))).sections[0]
    a4 = Document(io.BytesIO(render_docx(sample, paper="a4"))).sections[0]
    assert letter.page_width != a4.page_width
    with pytest.raises(RenderError):
        render_docx(sample, paper="legal")


def test_docx_hostile_text_is_plain(sample: TailoredResume) -> None:
    resume = sample.model_copy(deep=True)
    entry = resume.sections[0].entries[0]
    text = '<w:p>&amp; #import "x" ] \x07 end'
    entry.bullets = [TailoredBullet(source_bullet_id="h", text=text, original_text=text)]
    data = render_docx(resume)
    assert "\x07" not in extract_text(data, "r.docx", None).text
    assert docx_ats_check(data, resume) is not None


_DOCX_STYLES = ("Normal", "Heading 1", "Heading 2", "List Bullet")


def _docx_part(data: bytes, name: str) -> object:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return parse_xml(zf.read(name))


def _cjk_emoji_resume(sample: TailoredResume) -> TailoredResume:
    resume = sample.model_copy(deep=True)
    resume.basics.name = "王小明 日本語 한국어"
    bullet = resume.sections[0].entries[0].bullets[0]
    text = "Built 中文系统 and 日本語のツール with 한국어 support 🚀✅"
    bullet.text = bullet.original_text = text
    resume.sections[0].entries[0].title = "株式会社テスト 👩‍💻"
    return resume


def test_docx_names_east_asia_font_explicitly(sample: TailoredResume) -> None:
    data = render_docx(sample)
    styles = _docx_part(data, "word/styles.xml")
    defaults = styles.find(f"{qn('w:docDefaults')}/{qn('w:rPrDefault')}/{qn('w:rPr')}")
    assert defaults is not None
    targets = [("docDefaults", defaults)]
    for style in styles.findall(qn("w:style")):
        name = style.find(qn("w:name"))
        if name is not None and name.get(qn("w:val")) in {"Normal", "heading 1", "heading 2"}:
            targets.append((name.get(qn("w:val")), style.find(qn("w:rPr"))))
        if style.get(qn("w:styleId")) == "ListBullet":
            targets.append(("List Bullet", style.find(qn("w:rPr"))))
    assert len(targets) == 1 + len(_DOCX_STYLES), [t[0] for t in targets]
    for label, rpr in targets:
        fonts = rpr.find(qn("w:rFonts"))
        assert fonts is not None, label
        assert fonts.get(qn("w:eastAsia")) == EAST_ASIA_FONT, label
        assert fonts.get(qn("w:ascii")) == fonts.get(qn("w:hAnsi")) == FONT, label
        for attr in ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme"):
            assert fonts.get(qn(attr)) is None, (label, attr)

    table = _docx_part(data, "word/fontTable.xml")
    entries = [f for f in table.findall(qn("w:font")) if f.get(qn("w:name")) == EAST_ASIA_FONT]
    assert len(entries) == 1
    alt = entries[0].find(qn("w:altName"))
    assert alt is not None and alt.get(qn("w:val")) == EAST_ASIA_ALT_FONT


def test_docx_font_table_registers_only_used_families(sample: TailoredResume) -> None:
    def names(data: bytes) -> dict[str, str]:
        table = _docx_part(data, "word/fontTable.xml")
        return {
            f.get(qn("w:name")): f.find(qn("w:altName")).get(qn("w:val"))
            for f in table.findall(qn("w:font"))
            if f.find(qn("w:altName")) is not None
        }

    plain = {k: v for k, v in names(render_docx(sample)).items() if k.startswith("Noto")}
    assert plain == {EAST_ASIA_FONT: EAST_ASIA_ALT_FONT}
    resume = _script_resume(sample)
    registered = {k: v for k, v in names(render_docx(resume)).items() if k.startswith("Noto")}
    assert registered[FONT_JP] == "Yu Gothic"
    assert registered[FONT_KR] == "Malgun Gothic"
    assert FONT_TC not in registered  # no Traditional hint is passed by render_docx


def test_docx_east_asia_fonts_match_pdf_fallback() -> None:
    fonts_typ = Path(__file__).parents[1] / "app/render/templates/fonts.typ"
    match = re.search(r"#let cjk-fonts = \(([^)]*)\)", fonts_typ.read_text())
    assert match is not None
    pdf_fonts = re.findall(r'"([^"]+)"', match.group(1))
    assert pdf_fonts[0] == EAST_ASIA_FONT
    assert pdf_fonts[:3] == [EAST_ASIA_FONT, FONT_JP, FONT_KR]  # same SC, JP, KR order


@pytest.mark.parametrize(
    ("text", "hint", "expected"),
    [
        ("日本語のツール", None, (FONT_JP, "ja-JP")),
        ("カタカナ", None, (FONT_JP, "ja-JP")),
        ("ﾃｽﾄ", None, (FONT_JP, "ja-JP")),  # halfwidth katakana
        ("한국어", None, (FONT_KR, "ko-KR")),
        ("ㅎㅏㄴ", None, (FONT_KR, "ko-KR")),  # compatibility jamo
        ("\u1112\u1161\u11ab", None, (FONT_KR, "ko-KR")),  # conjoining jamo
        ("中文系统", None, (EAST_ASIA_FONT, "zh-CN")),
        ("中文系统", "zh-CN", (EAST_ASIA_FONT, "zh-CN")),
        ("中文系統", "zh-Hant", (FONT_TC, "zh-TW")),
        ("中文系統", "zh_tw", (FONT_TC, "zh-TW")),
        ("中文系統", "zh-HK", (FONT_TC, "zh-TW")),
        ("中文系統", "zh-MO", (FONT_TC, "zh-TW")),
        ("中文 with カナ", "zh-Hant", (FONT_JP, "ja-JP")),  # kana beats Han and the hint
        ("漢字 한글", None, (FONT_KR, "ko-KR")),  # Hangul beats Han
        ("Built 中文 tool", None, (EAST_ASIA_FONT, "zh-CN")),
        ("株式会社", None, (EAST_ASIA_FONT, "zh-CN")),  # Han-only alone: SC
        ("⺀⻆", None, (EAST_ASIA_FONT, "zh-CN")),  # CJK radicals
        ("々〇〡〸", None, (EAST_ASIA_FONT, "zh-CN")),  # iteration mark, ideographic zero, numerals
        ("\U00030000", None, (EAST_ASIA_FONT, "zh-CN")),  # extension G
        ("㈀㉠", None, (FONT_KR, "ko-KR")),  # parenthesized / circled Hangul
        ("ラーメン", None, (FONT_JP, "ja-JP")),  # long vowel mark is kana
        ("A・B", None, None),  # katakana middle dot is shared punctuation, not kana
        ("・", "zh-Hant", None),
        ("東京", "zh-Hant", (FONT_TC, "zh-TW")),
        ("Plain Latin, digits 123 🚀", "zh-Hant", None),
        ("", None, None),
    ],
)
def test_east_asia_font_for(text: str, hint: str | None, expected: tuple[str, str] | None) -> None:
    assert east_asia_font_for(text, hint) == expected


def test_east_asia_font_for_han_only_uses_document_default() -> None:
    jp, kr = (FONT_JP, "ja-JP"), (FONT_KR, "ko-KR")
    assert east_asia_font_for("株式会社", default=jp) == jp
    assert east_asia_font_for("東京", "zh-Hant", default=kr) == kr  # default beats the hint
    assert east_asia_font_for("한국어", default=jp) == kr  # own script wins
    assert east_asia_font_for("カナ", default=kr) == jp
    assert east_asia_font_for("Latin only", default=jp) is None


def test_document_script() -> None:
    assert document_script(["中文", "plain"]) is None
    assert document_script(["日本語のテスト"]) == (FONT_JP, "ja-JP")
    assert document_script(["한국어 한국어", "かな"]) == (FONT_KR, "ko-KR")
    assert document_script(["かな", "한글"]) == (FONT_JP, "ja-JP")  # tie prefers JP
    assert document_script(["・", "中文"]) is None


_SCRIPT_BULLETS = {
    "ja": "日本語のツールを開発しました",
    "ko": "한국어 지원 기능을 구축했습니다",
    "zh": "构建了中文系统",
    "mixed": "Built 中文系统 and shipped to production",
    "latin": "Reduced latency by 40% across services",
}


def _script_resume(sample: TailoredResume) -> TailoredResume:
    resume = sample.model_copy(deep=True)
    resume.sections[0].entries[0].bullets = [
        TailoredBullet(source_bullet_id=key, text=text, original_text=text)
        for key, text in _SCRIPT_BULLETS.items()
    ]
    return resume


def _run_props(data: bytes, text: str) -> tuple[str | None, str | None]:
    """Return (rFonts eastAsia, lang eastAsia) of the single run whose text is ``text``."""
    runs = [r for p in Document(io.BytesIO(data)).paragraphs for r in p.runs if r.text == text]
    assert len(runs) == 1, text
    rpr = runs[0]._r.rPr
    fonts = None if rpr is None else rpr.find(qn("w:rFonts"))
    lang = None if rpr is None else rpr.find(qn("w:lang"))
    return (
        None if fonts is None else fonts.get(qn("w:eastAsia")),
        None if lang is None else lang.get(qn("w:eastAsia")),
    )


def _han_resume(sample: TailoredResume, extra: str) -> TailoredResume:
    resume = sample.model_copy(deep=True)
    texts = ["株式会社 東京", extra, "Built tools in 中文 and shipped"]
    resume.sections[0].entries[0].bullets = [
        TailoredBullet(source_bullet_id=str(i), text=t, original_text=t)
        for i, t in enumerate(texts)
    ]
    return resume


@pytest.mark.parametrize(
    ("extra", "script"),
    [
        ("日本語のツールを開発", (FONT_JP, "ja-JP")),
        ("한국어 지원 기능을 구축했습니다", (FONT_KR, "ko-KR")),
        ("构建了中文系统", (EAST_ASIA_FONT, "zh-CN")),
    ],
)
def test_docx_han_only_runs_follow_document_script(
    sample: TailoredResume, extra: str, script: tuple[str, str]
) -> None:
    data = render_docx(_han_resume(sample, extra))
    assert _run_props(data, "株式会社 東京") == script
    assert _run_props(data, "Built tools in 中文 and shipped") == script
    assert _run_props(data, extra) == script
    names = {f.get(qn("w:name")) for f in _docx_part(data, "word/fontTable.xml")}
    assert script[0] in names


def test_docx_picks_east_asia_font_and_lang_per_run(sample: TailoredResume) -> None:
    resume = _script_resume(sample)
    data = render_docx(resume)
    # The document has both kana and Hangul: runs with their own kana/Hangul keep that script.
    assert _run_props(data, _SCRIPT_BULLETS["ja"]) == (FONT_JP, "ja-JP")
    assert _run_props(data, _SCRIPT_BULLETS["ko"]) == (FONT_KR, "ko-KR")
    assert _run_props(data, _SCRIPT_BULLETS["latin"]) == (None, None)
    # Latin-only runs elsewhere in the document carry no CJK font or language override either,
    # and no run carries w:hint (it would widen quotes, dashes and ellipses in mixed runs).
    for para in Document(io.BytesIO(data)).paragraphs:
        for run in para.runs:
            rpr = run._r.rPr
            if rpr is not None and rpr.find(qn("w:rFonts")) is not None:
                assert rpr.find(qn("w:rFonts")).get(qn("w:hint")) is None, run.text
            if run.text.isascii() and rpr is not None:
                assert rpr.find(qn("w:lang")) is None, run.text
                fonts = rpr.find(qn("w:rFonts"))
                assert fonts is None or fonts.get(qn("w:eastAsia")) is None, run.text
    # The full text round-trips exactly, in DOCX storage and through ATS re-extraction.
    doc_text = [p.text for p in Document(io.BytesIO(data)).paragraphs]
    for text in _SCRIPT_BULLETS.values():
        assert text in doc_text
    report = docx_ats_check(data, resume)
    assert report.ok, (report.missing, report.out_of_order)
    extracted = extract_text(data, "r.docx", None).text
    for text in _SCRIPT_BULLETS.values():
        assert text in extracted


def test_docx_cjk_run_property_order(sample: TailoredResume) -> None:
    resume = sample.model_copy(deep=True)
    resume.sections[0].entries[0].title = "株式会社テスト"
    data = render_docx(resume)
    runs = [r for p in Document(io.BytesIO(data)).paragraphs for r in p.runs]
    run = next(r for r in runs if r.text == "株式会社テスト")
    tags = [child.tag for child in run._r.rPr]
    assert tags == [qn("w:rFonts"), qn("w:b"), qn("w:lang")]


def test_docx_cjk_heading_and_bold_runs_get_script_font(sample: TailoredResume) -> None:
    resume = _cjk_emoji_resume(sample)
    data = render_docx(resume)
    assert _run_props(data, "王小明 日本語 한국어") == (FONT_KR, "ko-KR")  # Hangul beats Han
    assert _run_props(data, "株式会社テスト 👩‍💻") == (FONT_JP, "ja-JP")


def test_docx_cjk_and_emoji_round_trip(sample: TailoredResume) -> None:
    resume = _cjk_emoji_resume(sample)
    data = render_docx(resume)
    report = docx_ats_check(data, resume)
    assert report.ok, (report.missing, report.out_of_order)
    text = extract_text(data, "r.docx", None).text
    for needle in ("王小明 日本語 한국어", "中文系统", "日本語のツール", "🚀✅"):
        assert needle in text, needle
    # The upload parser drops zero-width joiners; the ATS normaliser does the same on both sides.
    assert "株式会社テスト 👩💻" in text
    assert normalise("株式会社テスト 👩‍💻") in normalise(text)
    # The DOCX itself stores the text verbatim, ZWJ included.
    doc = Document(io.BytesIO(data))
    assert doc.paragraphs[0].text == "王小明 日本語 한국어"
    assert any(p.text == "株式会社テスト 👩‍💻" for p in doc.paragraphs)


def test_ats_normalise_ignores_zero_width_characters() -> None:
    assert normalise("a‍b​c﻿d‎") == normalise("abcd")
