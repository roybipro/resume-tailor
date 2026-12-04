"""``POST /profiles/parse``: upload a resume (PDF/DOCX) and get a parsed master profile back.

Nothing is persisted to the database yet (M2 adds that). The original file is stored encrypted
so the client can refer to it by ``upload_id``.
"""

from typing import Annotated

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from pydantic import BaseModel

from app.core.config import get_settings
from app.parsing.extract import (
    FileTooLargeError,
    UnreadableFileError,
    UnsupportedFileError,
    extract_text,
)
from app.parsing.heuristic import parse_resume
from app.parsing.storage import save_upload
from app.schemas.profile import MasterProfile

router = APIRouter(prefix="/profiles/parse", tags=["profiles"])

_MULTIPART_OVERHEAD = 64 * 1024
"""Allowance on ``Content-Length`` for multipart boundaries and part headers."""


class ParseResponse(BaseModel):
    upload_id: str
    profile: MasterProfile
    warnings: list[str]


def _too_large() -> HTTPException:
    limit = get_settings().max_upload_mb
    return HTTPException(status_code=413, detail=f"The file exceeds the {limit} MB limit.")


@router.post("", response_model=ParseResponse)
def parse_upload(request: Request, file: Annotated[UploadFile, File()]) -> ParseResponse:
    limit = get_settings().max_upload_mb * 1024 * 1024
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > limit + _MULTIPART_OVERHEAD:
        raise _too_large()
    data = file.file.read(limit + 1)  # never buffer more than limit + 1 bytes
    try:
        doc = extract_text(data, file.filename or "", file.content_type)
    except FileTooLargeError as exc:
        raise _too_large() from exc
    except UnsupportedFileError as exc:
        raise HTTPException(status_code=415, detail=str(exc)) from exc
    except UnreadableFileError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    result = parse_resume(doc)
    return ParseResponse(
        upload_id=save_upload(data), profile=result.profile, warnings=result.warnings
    )
