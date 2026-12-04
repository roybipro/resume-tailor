import shutil
import time

import pytest

from app.render import typst as typst_mod
from app.render.ats import ats_check, extract_pdf_text, normalise
from app.render.typst import RenderError, count_pages, make_page_counter, render_pdf
from app.schemas.tailored import TailoredBullet, TailoredResume
from tests.render_support import sample_resume

pytestmark = pytest.mark.skipif(
    shutil.which("typst") is None, reason="the typst CLI is not on PATH"
)


@pytest.fixture(scope="module")
def sample() -> TailoredResume:
    return sample_resume()


def test_sample_renders_to_one_page(sample: TailoredResume) -> None:
    start = time.perf_counter()
    pdf = render_pdf(sample)
    print(f"render time: {time.perf_counter() - start:.2f}s")
    assert pdf.startswith(b"%PDF-")
    assert count_pages(pdf) == 1


def test_a4_renders_to_one_page(sample: TailoredResume) -> None:
    assert count_pages(render_pdf(sample, paper="a4")) == 1


def test_ats_check_recovers_everything(sample: TailoredResume) -> None:
    pdf = render_pdf(sample)
    report = ats_check(pdf, sample)
    assert report.missing == []
    assert report.out_of_order == []
    assert report.ok
    assert report.page_count == 1
    assert report.checked > 10
    text = normalise(extract_pdf_text(pdf)[0])
    for section in sample.sections:
        assert normalise(section.title) in text


def test_ats_check_reports_missing_text(sample: TailoredResume) -> None:
    pdf = render_pdf(sample)
    other = sample.model_copy(deep=True)
    bullet = other.sections[0].entries[0].bullets[0]
    bullet.text = bullet.original_text = "A bullet that is definitely not in the PDF zzqx"
    report = ats_check(pdf, other)
    assert not report.ok
    assert [i.kind for i in report.missing] == ["bullet"]


def test_hostile_text_renders_literally(sample: TailoredResume) -> None:
    hostile = [
        '#import "x": *',
        "stray ] bracket and [ another",
        "cost $5 and $x^2$",
        "see @ref and <label>",
        "back\\slash and \\n",
        "*bold* _emph_ `raw` = heading",
        "Zürich, 東京",
        '#read("/etc/passwd")',
    ]
    resume = sample.model_copy(deep=True)
    entry = resume.sections[0].entries[0]
    entry.bullets = [
        TailoredBullet(source_bullet_id=f"h{i}", text=t, original_text=t)
        for i, t in enumerate(hostile)
    ]
    entry.title = "Acme #emph[Corp] ]"
    pdf = render_pdf(resume)
    assert count_pages(pdf) >= 1
    text = normalise(extract_pdf_text(pdf)[0])
    # CJK and emoji need a font that has the glyphs; Typst falls back to system fonts, so on a
    # machine without CJK fonts they can be dropped. Everything else must survive verbatim.
    for item in hostile:
        if item == "Zürich, 東京":
            assert normalise("Zürich,") in text
            continue
        assert normalise(item) in text, item
    assert normalise("Acme #emph[Corp] ]") in text
    assert "root" not in text or "/etc/passwd" in text  # file was not read


def test_emoji_does_not_break_rendering(sample: TailoredResume) -> None:
    resume = sample.model_copy(deep=True)
    bullet = resume.sections[0].entries[0].bullets[0]
    bullet.text = bullet.original_text = "Shipped it \U0001f680 on time"
    pdf = render_pdf(resume)
    assert normalise("Shipped it") in normalise(extract_pdf_text(pdf)[0])


def test_oversized_resume_renders_multiple_pages(sample: TailoredResume) -> None:
    big = sample.model_copy(deep=True)
    for section in big.sections:
        for entry in section.entries:
            entry.bullets = entry.bullets * 4
    assert count_pages(render_pdf(big)) > 1
    assert make_page_counter("classic", "us-letter")(big) > 1
    assert make_page_counter()(sample) == 1


def test_unknown_template_and_paper(sample: TailoredResume) -> None:
    with pytest.raises(RenderError):
        render_pdf(sample, template="nope")
    with pytest.raises(RenderError):
        render_pdf(sample, paper="legal")


def test_count_pages_rejects_garbage() -> None:
    with pytest.raises(RenderError):
        count_pages(b"not a pdf")


def test_timeout_is_a_render_error(sample: TailoredResume, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(typst_mod, "RENDER_TIMEOUT_SECONDS", 0.001)
    with pytest.raises(RenderError, match="timed out"):
        render_pdf(sample)


def test_missing_binary_is_a_render_error(
    sample: TailoredResume, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(typst_mod, "typst_binary", lambda: None)
    assert not typst_mod.typst_available()
    with pytest.raises(RenderError, match="not installed"):
        render_pdf(sample)
