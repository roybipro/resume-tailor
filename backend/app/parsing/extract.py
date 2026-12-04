"""Text extraction for uploaded resumes (PDF and DOCX).

The file type is decided by magic bytes, never by extension or the client's content type
(those are only used to add a warning when they disagree). Hard limits protect the server:
upload size (``settings.max_upload_mb``), decompressed DOCX size (zip bombs), PDF page count,
and extracted line count/length. Anything that cannot be read raises a typed error that the
API maps to an HTTP status.
"""

import io
import re
import unicodedata
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal

from docx import Document
from docx.table import Table
from docx.text.paragraph import Paragraph
from pypdf import PdfReader

from app.core.config import get_settings

MAX_PDF_PAGES = 20
MAX_DOCX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024
MAX_DOCX_ENTRIES = 2000
MAX_LINES = 5000
MAX_LINE_CHARS = 2000

_PDF_MAGIC = b"%PDF-"
_ZIP_MAGIC = b"PK\x03\x04"
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f​-‏  ﻿]")

_LIGATURES = str.maketrans(
    {"ﬁ": "fi", "ﬂ": "fl", "ﬀ": "ff", "ﬃ": "ffi", "ﬄ": "ffl", "ﬅ": "st", "ﬆ": "st"}
)

FileKind = Literal["pdf", "docx"]


class ExtractError(Exception):
    """Base class for upload extraction failures."""


class UnsupportedFileError(ExtractError):
    """The file is not a PDF or a DOCX."""


class FileTooLargeError(ExtractError):
    """The upload exceeds the size limit."""


class UnreadableFileError(ExtractError):
    """The file looks like a PDF/DOCX but cannot be read (corrupt, encrypted, empty, bomb)."""


@dataclass(frozen=True)
class ExtractedLine:
    """One visual line (PDF) or paragraph line (DOCX) of text.

    ``style`` is the DOCX paragraph style name (``"Heading 2"``, ``"List Bullet"``) and
    ``is_list`` is true for DOCX list items; both are ``None``/``False`` for PDFs.
    """

    text: str
    style: str | None = None
    is_list: bool = False


@dataclass(frozen=True)
class ExtractedDoc:
    kind: FileKind
    lines: tuple[ExtractedLine, ...]
    page_count: int = 1
    warnings: tuple[str, ...] = ()

    @property
    def text(self) -> str:
        return "\n".join(line.text for line in self.lines)


def _clean(text: str) -> str:
    """Expand ligatures, NFC-normalise, drop control characters, collapse whitespace.

    NFKC is avoided on purpose: it would turn ``R²`` into ``R2`` and change what a number means.
    """
    text = unicodedata.normalize("NFC", text.translate(_LIGATURES))
    text = _CONTROL_RE.sub("", text.replace("\t", " ").replace("\xa0", " "))
    return " ".join(text.split())


def _finish(
    kind: FileKind, raw: list[ExtractedLine], pages: int, warnings: list[str]
) -> ExtractedDoc:
    lines: list[ExtractedLine] = []
    for line in raw:
        text = _clean(line.text)
        if text:
            lines.append(ExtractedLine(text[:MAX_LINE_CHARS], line.style, line.is_list))
    if not lines:
        raise UnreadableFileError("No extractable text found (is this a scanned or empty file?)")
    if len(lines) > MAX_LINES:
        lines = lines[:MAX_LINES]
        warnings.append(f"The file is very long; only the first {MAX_LINES} lines were read.")
    return ExtractedDoc(kind, tuple(lines), pages, tuple(warnings))


def _extract_pdf(data: bytes) -> ExtractedDoc:
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise UnreadableFileError("The PDF is password-protected; remove the password first.")
        pages = len(reader.pages)
        if pages > MAX_PDF_PAGES:
            raise UnreadableFileError(f"The PDF has {pages} pages; the limit is {MAX_PDF_PAGES}.")
        raw: list[ExtractedLine] = []
        for page in reader.pages:
            raw.extend(ExtractedLine(t) for t in (page.extract_text() or "").splitlines())
    except ExtractError:
        raise
    except Exception as exc:  # pypdf raises many unrelated types on malformed input
        raise UnreadableFileError("The PDF is corrupt or could not be read.") from exc
    return _finish("pdf", raw, pages, [])


def _check_zip(zf: zipfile.ZipFile) -> None:
    infos = zf.infolist()
    if len(infos) > MAX_DOCX_ENTRIES:
        raise UnreadableFileError("The DOCX contains too many parts.")
    if sum(info.file_size for info in infos) > MAX_DOCX_UNCOMPRESSED_BYTES:
        raise UnreadableFileError("The DOCX expands to an unreasonable size.")


def _is_list_paragraph(paragraph: Paragraph, style: str) -> bool:
    if style.lower().startswith("list"):
        return True
    props = paragraph._p.pPr  # noqa: SLF001 - python-docx has no public numbering accessor
    return props is not None and props.numPr is not None


def _paragraph_lines(paragraph: Paragraph) -> Iterator[ExtractedLine]:
    style = paragraph.style.name if paragraph.style is not None else None
    is_list = _is_list_paragraph(paragraph, style or "")
    for i, part in enumerate(paragraph.text.split("\n")):
        yield ExtractedLine(part, style, is_list and i == 0)


def _table_lines(table: Table) -> Iterator[ExtractedLine]:
    for row in table.rows:
        seen: set[int] = set()
        for cell in row.cells:
            if id(cell._tc) in seen:  # noqa: SLF001 - merged cells repeat the same element
                continue
            seen.add(id(cell._tc))  # noqa: SLF001
            for paragraph in cell.paragraphs:
                yield from _paragraph_lines(paragraph)


def _extract_docx(data: bytes) -> ExtractedDoc:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            _check_zip(zf)
        document = Document(io.BytesIO(data))
        raw: list[ExtractedLine] = []
        for block in document.iter_inner_content():
            if isinstance(block, Paragraph):
                raw.extend(_paragraph_lines(block))
            else:
                raw.extend(_table_lines(block))
    except ExtractError:
        raise
    except Exception as exc:  # zipfile/python-docx/lxml raise many types on malformed input
        raise UnreadableFileError("The DOCX is corrupt or could not be read.") from exc
    return _finish("docx", raw, 1, [])


def _is_docx(data: bytes) -> bool:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            return "word/document.xml" in zf.namelist()
    except zipfile.BadZipFile as exc:
        raise UnreadableFileError("The file is a corrupt ZIP/DOCX archive.") from exc


def _extension_warning(kind: FileKind, filename: str, content_type: str | None) -> str | None:
    name = filename.lower()
    declared = (
        {".pdf": "pdf", ".docx": "docx"}.get(name[name.rfind(".") :]) if "." in name else None
    )
    if declared is not None and declared != kind:
        return f"The file extension suggests {declared.upper()} but the content is {kind.upper()}."
    if content_type and "pdf" in content_type.lower() and kind != "pdf":
        return f"The declared type is PDF but the content is {kind.upper()}."
    return None


def extract_text(data: bytes, filename: str, content_type: str | None) -> ExtractedDoc:
    """Extract text lines from a PDF or DOCX upload.

    Raises :class:`FileTooLargeError`, :class:`UnsupportedFileError` or
    :class:`UnreadableFileError`.
    """
    limit = get_settings().max_upload_mb * 1024 * 1024
    if len(data) > limit:
        raise FileTooLargeError(f"The file exceeds the {get_settings().max_upload_mb} MB limit.")
    if data.startswith(_PDF_MAGIC):
        doc = _extract_pdf(data)
    elif data.startswith(_ZIP_MAGIC) and _is_docx(data):
        doc = _extract_docx(data)
    elif data.startswith(_OLE_MAGIC):
        raise UnsupportedFileError("Legacy .doc files are not supported; save as DOCX or PDF.")
    else:
        raise UnsupportedFileError("Only PDF and DOCX files are supported.")
    note = _extension_warning(doc.kind, filename, content_type)
    if note is None:
        return doc
    return ExtractedDoc(doc.kind, doc.lines, doc.page_count, (*doc.warnings, note))
