"""``POST /profiles/parse``: upload a resume (PDF/DOCX) and get a parsed master profile back.

Nothing is persisted to the database yet (M2 adds that). The original file is stored encrypted
so the client can refer to it by ``upload_id``.
"""

from typing import Annotated

from fastapi import APIRouter, File, HTTPException, UploadFile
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

PARSE_PATH = "/profiles/parse"
router = APIRouter(prefix=PARSE_PATH, tags=["profiles"])


class ParseResponse(BaseModel):
    upload_id: str
    profile: MasterProfile
    warnings: list[str]


def too_large_detail() -> str:
    return f"The file exceeds the {get_settings().max_upload_mb} MB limit."


def _too_large() -> HTTPException:
    return HTTPException(status_code=413, detail=too_large_detail())


@router.post("", response_model=ParseResponse)
def parse_upload(file: Annotated[UploadFile, File()]) -> ParseResponse:
    # The request body as a whole (streamed or not) is capped by BodySizeLimitMiddleware
    # (see app.main); this caps the file part itself.
    limit = get_settings().max_upload_mb * 1024 * 1024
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
