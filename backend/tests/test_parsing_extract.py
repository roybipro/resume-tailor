import io
import zipfile

import pytest

from app.parsing.extract import (
    ExtractedDoc,
    FileTooLargeError,
    UnreadableFileError,
    UnsupportedFileError,
    extract_text,
)
from tests.conftest import FIXTURES


def _read(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def test_pdf_lines_preserve_breaks() -> None:
    doc = extract_text(_read("resume_sample.pdf"), "resume_sample.pdf", "application/pdf")
    assert doc.kind == "pdf"
    assert doc.page_count == 1
    texts = [line.text for line in doc.lines]
    assert texts[0] == "Alex Rivera"
    assert "EXPERIENCE" in texts
    assert any(t.startswith("• Reduced p95 API latency") for t in texts)
    assert doc.warnings == ()


def test_docx_keeps_style_names_and_list_flags() -> None:
    doc = extract_text(_read("resume_sample.docx"), "resume_sample.docx", None)
    assert doc.kind == "docx"
    by_text = {line.text: line for line in doc.lines}
    assert by_text["Experience"].style == "Heading 1"
    bullet = next(line for line in doc.lines if line.text.startswith("Reduced p95 API latency"))
    assert bullet.is_list and bullet.style == "List Bullet"
    heading = next(line for line in doc.lines if line.text.startswith("Machine Learning Eng"))
    assert heading.style == "Heading 2" and not heading.is_list
    assert "Jun 2024 – Present" in heading.text


def test_type_is_detected_by_content_not_extension() -> None:
    doc = extract_text(_read("resume_sample.pdf"), "resume.docx", "application/octet-stream")
    assert doc.kind == "pdf"
    assert any("extension" in w for w in doc.warnings)


def test_plain_text_renamed_pdf_is_unsupported() -> None:
    with pytest.raises(UnsupportedFileError):
        extract_text(b"hello, I am a text file", "resume.pdf", "application/pdf")


def test_zip_without_word_document_is_unsupported() -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr("xl/workbook.xml", "<x/>")
    with pytest.raises(UnsupportedFileError):
        extract_text(buffer.getvalue(), "sheet.docx", None)


def test_legacy_doc_is_unsupported() -> None:
    with pytest.raises(UnsupportedFileError, match="DOCX"):
        extract_text(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 100, "old.doc", None)


def test_size_limit_enforced() -> None:
    limit = 5 * 1024 * 1024
    with pytest.raises(FileTooLargeError):
        extract_text(b"%PDF-" + b"0" * limit, "big.pdf", None)


def test_corrupt_pdf_is_unreadable() -> None:
    with pytest.raises(UnreadableFileError):
        extract_text(b"%PDF-1.7\nthis is definitely not a pdf", "bad.pdf", None)


def test_truncated_pdf_is_unreadable() -> None:
    with pytest.raises(UnreadableFileError):
        extract_text(_read("resume_sample.pdf")[:300], "cut.pdf", None)


def test_corrupt_docx_is_unreadable() -> None:
    with pytest.raises(UnreadableFileError):
        extract_text(b"PK\x03\x04 not really a zip", "bad.docx", None)


def test_docx_missing_parts_is_unreadable() -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr("word/document.xml", "<not-a-document/>")
    with pytest.raises(UnreadableFileError):
        extract_text(buffer.getvalue(), "broken.docx", None)


def test_zip_bomb_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.parsing.extract.MAX_DOCX_UNCOMPRESSED_BYTES", 10_000)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", "<w:document/>")
        zf.writestr("word/padding.bin", b"\0" * 1_000_000)
    assert len(buffer.getvalue()) < 10_000  # tiny on the wire, huge when expanded
    with pytest.raises(UnreadableFileError, match="unreasonable size"):
        extract_text(buffer.getvalue(), "bomb.docx", None)


def test_pdf_without_text_is_unreadable() -> None:
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    buffer = io.BytesIO()
    writer.write(buffer)
    with pytest.raises(UnreadableFileError, match="No extractable text"):
        extract_text(buffer.getvalue(), "scan.pdf", None)


def test_encrypted_pdf_is_unreadable() -> None:
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.encrypt("secret")
    buffer = io.BytesIO()
    writer.write(buffer)
    with pytest.raises(UnreadableFileError, match="password"):
        extract_text(buffer.getvalue(), "locked.pdf", None)


def test_text_property_joins_lines() -> None:
    doc = extract_text(_read("resume_sample.docx"), "r.docx", None)
    assert isinstance(doc, ExtractedDoc)
    assert doc.text.splitlines()[0] == "Alex Rivera"
