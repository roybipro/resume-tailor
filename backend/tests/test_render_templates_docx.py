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
from app.render.docx import EAST_ASIA_ALT_FONT, EAST_ASIA_FONT, FONT, render_docx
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


def test_docx_east_asia_font_matches_pdf_fallback() -> None:
    fonts_typ = Path(__file__).parents[1] / "app/render/templates/fonts.typ"
    match = re.search(r"#let cjk-fonts = \(\s*\"([^\"]+)\"", fonts_typ.read_text())
    assert match is not None and match.group(1) == EAST_ASIA_FONT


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
