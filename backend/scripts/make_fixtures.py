"""Rebuild the synthetic one-page resume fixtures (PDF and DOCX) from ``profile_sample.json``.

Usage (from ``backend/``)::

    uv run python scripts/make_fixtures.py

Writes ``tests/fixtures/resume_sample.{typ,pdf,docx}``. The DOCX is built with python-docx and
the PDF by compiling the generated Typst source with the ``typst`` CLI. Both render the same
fictional person ("Alex Rivera"), so parser tests can compare against the profile JSON.
"""

import json
import os
import shutil
import subprocess
import sys
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

from docx import Document
from docx.enum.text import WD_TAB_ALIGNMENT
from docx.shared import Inches, Pt

FIXTURES = Path(__file__).resolve().parents[1] / "tests" / "fixtures"
FIXED_TIME = datetime(2025, 1, 1)
SECTIONS = (
    ("Summary", "summary"),
    ("Experience", "experience"),
    ("Projects", "projects"),
    ("Skills", "skills"),
    ("Education", "education"),
    ("Publications", "publications"),
)


def _bare(url: str) -> str:
    return url.removeprefix("https://").removeprefix("http://")


def _dates(entry: dict[str, Any]) -> str:
    start, end = entry.get("start"), entry.get("end")
    return f"{start} – {end}" if start and end else (start or end or "")


def _contact(basics: dict[str, Any]) -> str:
    parts = [basics["email"], basics["phone"], basics["location"]]
    parts += [_bare(link["url"]) for link in basics["links"]]
    return " | ".join(p for p in parts if p)


def _headings(profile: dict[str, Any]) -> dict[str, list[tuple[str, str, list[str], str | None]]]:
    """Per section: ``(left heading text, dates, bullets, technologies line)``."""
    out: dict[str, list[tuple[str, str, list[str], str | None]]] = {}
    out["experience"] = [
        (
            " | ".join([e["title"], e["company"], e["location"]]),
            _dates(e),
            [b["text"] for b in e["bullets"]],
            None,
        )
        for e in profile["experience"]
    ]
    out["projects"] = [
        (
            " | ".join(
                p
                for p in [e["name"], e.get("role"), _bare(e["url"]) if e.get("url") else None]
                if p
            ),
            _dates(e),
            [b["text"] for b in e["bullets"]],
            "Technologies: " + ", ".join(e["technologies"]),
        )
        for e in profile["projects"]
    ]
    out["education"] = [
        (
            f"{e['institution']} | {e['degree']} {e['field']} | GPA {e['gpa']}",
            _dates(e),
            [b["text"] for b in e["bullets"]],
            None,
        )
        for e in profile["education"]
    ]
    return out


def _publication(pub: dict[str, Any]) -> str:
    return f"{pub['title']}. {', '.join(pub['authors'])}. {pub['venue']}, {pub['year']}."


def _skill_line(group: dict[str, Any]) -> str:
    return f"{group['category']}: {', '.join(group['items'])}"


def build_docx(profile: dict[str, Any], path: Path) -> None:
    doc = Document()
    section = doc.sections[0]
    section.left_margin = section.right_margin = Inches(0.7)
    section.top_margin = section.bottom_margin = Inches(0.5)
    normal = doc.styles["Normal"]
    normal.font.name, normal.font.size = "Calibri", Pt(10)
    normal.paragraph_format.space_after = Pt(1)
    for name, size in (("Title", 20), ("Heading 1", 12), ("Heading 2", 10)):
        doc.styles[name].font.size = Pt(size)
        doc.styles[name].paragraph_format.space_before = Pt(4)
        doc.styles[name].paragraph_format.space_after = Pt(1)
    doc.styles["List Bullet"].font.size = Pt(10)
    doc.styles["List Bullet"].paragraph_format.space_after = Pt(0)
    text_width = section.page_width - section.left_margin - section.right_margin

    basics = profile["basics"]
    doc.add_paragraph(basics["name"], style="Title")
    doc.add_paragraph(_contact(basics))
    heads = _headings(profile)
    for title, key in SECTIONS:
        doc.add_paragraph(title, style="Heading 1")
        if key == "summary":
            doc.add_paragraph(profile["summary"])
        elif key == "skills":
            for group in profile["skills"]:
                doc.add_paragraph(_skill_line(group))
        elif key == "publications":
            for pub in profile["publications"]:
                doc.add_paragraph(_publication(pub))
        else:
            for left, dates, bullets, tech in heads[key]:
                para = doc.add_paragraph(style="Heading 2")
                para.paragraph_format.tab_stops.add_tab_stop(text_width, WD_TAB_ALIGNMENT.RIGHT)
                para.add_run(f"{left}\t{dates}")
                if tech:
                    doc.add_paragraph(tech)
                for bullet in bullets:
                    doc.add_paragraph(bullet, style="List Bullet")
    props = doc.core_properties
    props.author = props.last_modified_by = "Alex Rivera"
    props.title = "Resume"
    props.created = props.modified = FIXED_TIME
    doc.save(str(path))
    _normalize_zip_times(path)


def _normalize_zip_times(path: Path) -> None:
    """Rewrite the archive with fixed timestamps so rebuilds are byte-identical."""
    tmp = path.with_suffix(".tmp")
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            new = zipfile.ZipInfo(info.filename, (1980, 1, 1, 0, 0, 0))
            new.compress_type = zipfile.ZIP_DEFLATED
            new.external_attr = info.external_attr
            dst.writestr(new, src.read(info.filename))
    tmp.replace(path)


def _lit(text: str) -> str:
    """Typst string literal embedded in markup, so no character needs markup escaping."""
    return '#"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def build_typst_source(profile: dict[str, Any]) -> str:
    basics = profile["basics"]
    heads = _headings(profile)
    lines = [
        "// Generated by scripts/make_fixtures.py from profile_sample.json. Do not edit by hand.",
        '#set page(paper: "us-letter", margin: (x: 0.7in, y: 0.5in))',
        "#set text(size: 9.5pt)",
        "#set par(spacing: 0.45em, leading: 0.5em)",
        "#set list(marker: [•], spacing: 0.35em, body-indent: 0.4em)",
        f'#align(center)[#text(size: 20pt, weight: "bold")[{_lit(basics["name"])}]]',
        f"#align(center)[{_lit(_contact(basics))}]",
    ]
    for title, key in SECTIONS:
        lines += [
            "#v(0.3em)",
            f'#text(size: 11pt, weight: "bold")[{_lit(title.upper())}]',
            "#v(-0.5em)",
            "#line(length: 100%, stroke: 0.5pt)",
        ]
        if key == "summary":
            lines.append(_lit(profile["summary"]))
        elif key == "skills":
            lines += [_lit(_skill_line(g)) + "\\" for g in profile["skills"]]
        elif key == "publications":
            lines += [_lit(_publication(p)) for p in profile["publications"]]
        else:
            for left, dates, bullets, tech in heads[key]:
                lines.append(f'#text(weight: "bold")[{_lit(left)}] #h(1fr) {_lit(dates)} \\')
                if tech:
                    lines.append(f"#emph[{_lit(tech)}]")
                lines += ["#list(", *[f"  [{_lit(b)}]," for b in bullets], ")"]
    return "\n".join(lines) + "\n"


def main() -> int:
    profile = json.loads((FIXTURES / "profile_sample.json").read_text("utf-8"))
    build_docx(profile, FIXTURES / "resume_sample.docx")
    source = FIXTURES / "resume_sample.typ"
    source.write_text(build_typst_source(profile), "utf-8")
    typst = shutil.which("typst") or "/opt/homebrew/bin/typst"
    env = {**os.environ, "SOURCE_DATE_EPOCH": str(int(FIXED_TIME.timestamp()))}
    subprocess.run(
        [typst, "compile", str(source), str(FIXTURES / "resume_sample.pdf")], check=True, env=env
    )
    print("wrote resume_sample.typ, resume_sample.pdf, resume_sample.docx")
    return 0


if __name__ == "__main__":
    sys.exit(main())
