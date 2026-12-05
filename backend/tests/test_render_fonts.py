"""CJK / emoji fallback, font-path plumbing and render determinism (GitHub issue #40).

The CJK tests skip when no CJK font is installed, unless ``RT_REQUIRE_CJK_FONTS=1`` (set in CI,
where ``fonts-noto-cjk`` is installed), in which case a missing font is a failure.
"""

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from app.core.config import get_settings
from app.cover.render import render_cover_pdf
from app.cover.schemas import CoverLetter
from app.render.ats import ats_check, extract_pdf_text, normalise
from app.render.typst import TEMPLATES, count_pages, font_path_args, render_pdf
from app.schemas.tailored import TailoredResume
from tests.render_support import sample_resume

_REQUIRE = os.environ.get("RT_REQUIRE_CJK_FONTS") == "1"
# With RT_REQUIRE_CJK_FONTS=1 a missing typst must fail, not skip.
pytestmark = pytest.mark.skipif(
    shutil.which("typst") is None and not _REQUIRE, reason="the typst CLI is not on PATH"
)

_CJK_FAMILY = re.compile(
    r"CJK|Source Han|PingFang|Hiragino (Sans|Kaku|Mincho)|Apple SD Gothic|YaHei|Yu Gothic|Malgun",
    re.IGNORECASE,
)
_EMOJI_FAMILY = re.compile(r"Color Emoji|Segoe UI Emoji", re.IGNORECASE)


def _installed_families() -> str:
    binary = shutil.which("typst")
    assert binary is not None, "the typst CLI is not on PATH"
    with tempfile.TemporaryDirectory() as home:  # same minimal env as the renderer
        proc = subprocess.run(  # noqa: S603 - fixed argv
            [binary, "fonts", *font_path_args()],
            capture_output=True,
            text=True,
            check=True,
            cwd=home,
            env={"PATH": "/usr/bin:/bin", "HOME": home, "SOURCE_DATE_EPOCH": "0"},
        )
    return proc.stdout


def _require(pattern: re.Pattern[str], what: str) -> None:
    if pattern.search(_installed_families()):
        return
    msg = f"no {what} font installed (install fonts-noto-cjk / fonts-noto-color-emoji)"
    if _REQUIRE:
        pytest.fail(f"RT_REQUIRE_CJK_FONTS=1 but {msg}")
    pytest.skip(msg)


def _cjk_resume() -> TailoredResume:
    resume = sample_resume().model_copy(deep=True)
    resume.basics.name = "王小明 日本語 한국어"
    bullet = resume.sections[0].entries[0].bullets[0]
    bullet.text = bullet.original_text = "Built 中文系统 and 日本語のツール with 한국어 support"
    return resume


@pytest.mark.parametrize("template", TEMPLATES)
def test_cjk_text_survives_ats_extraction(template: str) -> None:
    _require(_CJK_FAMILY, "CJK")
    resume = _cjk_resume()
    pdf = render_pdf(resume, template=template)
    report = ats_check(pdf, resume)
    assert report.ok, (report.missing, report.out_of_order)
    text = normalise(extract_pdf_text(pdf)[0])
    for needle in ("王小明", "日本語", "한국어", "中文系统", "日本語のツール"):
        assert normalise(needle) in text, needle
    assert count_pages(pdf) == 1


def test_cjk_cover_letter_renders() -> None:
    _require(_CJK_FAMILY, "CJK")
    letter = CoverLetter.model_validate(
        {
            "name": "王小明",
            "greeting": "拝啓 채용 담당자님",
            "paragraphs": [
                {"sentences": [{"kind": "template", "text": "日本語と中文と한국어を書けます。"}]}
            ],
            "closing": "敬具",
            "signature": "王小明",
        }
    )
    pdf = render_cover_pdf(letter)
    text = normalise(extract_pdf_text(pdf)[0])
    assert normalise("日本語と中文と한국어を書けます。") in text


def test_emoji_renders_without_breaking_neighbours() -> None:
    """Emoji are drawn as images or paths (not embedded text fonts) and their extraction is
    font-dependent, so only assert a clean one-page render with intact surrounding text."""
    _require(_EMOJI_FAMILY, "color emoji")
    resume = sample_resume().model_copy(deep=True)
    bullet = resume.sections[0].entries[0].bullets[0]
    bullet.text = bullet.original_text = "Shipped the launch \U0001f680 on time"
    pdf = render_pdf(resume)
    assert count_pages(pdf) == 1
    text = normalise(extract_pdf_text(pdf)[0])
    assert normalise("Shipped the launch") in text
    assert normalise("on time") in text


@pytest.mark.parametrize("template", TEMPLATES)
def test_render_is_byte_deterministic(template: str) -> None:
    resume = sample_resume()
    assert render_pdf(resume, template=template) == render_pdf(resume, template=template)


def test_font_path_args_from_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(get_settings(), "font_paths", f"{tmp_path}{os.pathsep}{tmp_path / 'x'}")
    assert font_path_args() == [
        "--font-path",
        str(tmp_path),
        "--font-path",
        str(tmp_path / "x"),
    ]
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(get_settings(), "font_paths", "rel/fonts")
    assert font_path_args() == ["--font-path", str((tmp_path / "rel/fonts").resolve())]
    monkeypatch.setattr(get_settings(), "font_paths", "")
    assert font_path_args() == []
