import io
import shutil

import pytest
from docx import Document
from fastapi.testclient import TestClient

from app.parsing.extract import extract_text
from app.render.ats import ats_check, docx_ats_check, extract_pdf_text, normalise
from app.render.docx import render_docx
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
