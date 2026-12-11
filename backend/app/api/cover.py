"""Cover letters (FR-13): generate from a stored tailored resume, read, download PDF / TXT."""

import logging
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import Db, provider_dep, rate_limit_dep, recorder_dep
from app.api.errors import ApiError
from app.api.render import PaperQuery
from app.api.tailor import verifier_dep
from app.core.telemetry import InMemoryRunRecorder, RunRecorder
from app.cover.engine import CoverInvariantError
from app.cover.render import render_cover_pdf
from app.cover.schemas import CoverLetter, CoverReport
from app.db.models import CoverLetter as CoverLetterRow
from app.llm.base import LLMProvider
from app.render.typst import RenderBusyError, RenderError, typst_available
from app.services import cover_letters as service
from app.services.tailoring import JobNotAnalyzedError, JobNotFoundError, TailoredNotFoundError
from app.services.telemetry import flush_runs
from app.verify.verifier import Verifier

logger = logging.getLogger(__name__)
router = APIRouter(tags=["cover"])

_NOT_FOUND = "Cover letter not found."


class CoverLetterResponse(BaseModel):
    cover_letter_id: str
    letter: CoverLetter
    report: CoverReport


class CoverLetterSummaryOut(BaseModel):
    id: str
    tailored_resume_id: str
    created_at: datetime


class CoverLetterOut(CoverLetterSummaryOut):
    letter: CoverLetter
    report: CoverReport


def _out(row: CoverLetterRow) -> CoverLetterOut:
    return CoverLetterOut(
        id=row.id,
        tailored_resume_id=row.tailored_resume_id,
        created_at=row.created_at,
        letter=service.stored_letter(row),
        report=service.stored_report(row),
    )


def _get(db: Session, cover_id: str) -> CoverLetterRow:
    try:
        return service.get_cover_letter(db, cover_id)
    except service.CoverLetterNotFoundError as exc:
        raise ApiError(404, _NOT_FOUND, code="cover_letter_not_found") from exc


def _filename(row: CoverLetterRow, ext: str) -> str:
    return f'attachment; filename="cover-letter-{row.id[:8]}.{ext}"'


@router.post(
    "/tailored/{tailored_id}/cover-letter",
    response_model=CoverLetterResponse,
    dependencies=[Depends(rate_limit_dep)],
)
def create_cover_letter(
    tailored_id: str,
    provider: Annotated[LLMProvider, Depends(provider_dep)],
    recorder: Annotated[RunRecorder, Depends(recorder_dep)],
    verifier: Annotated[Verifier, Depends(verifier_dep)],
    db: Db,
) -> CoverLetterResponse:
    # Short transactions: read the inputs, end the read transaction, run the LLM work without a
    # connection held, then write the letter (and telemetry) afterwards.
    buffer = InMemoryRunRecorder()
    try:
        inputs = service.load_cover_inputs(db, tailored_id)
    except TailoredNotFoundError as exc:
        raise ApiError(404, "Tailored resume not found.", code="tailored_not_found") from exc
    except JobNotFoundError as exc:
        raise ApiError(404, "Job not found.", code="job_not_found") from exc
    except JobNotAnalyzedError as exc:
        raise ApiError(
            409, "The job has no analysis yet. Analyze the job first.", code="job_not_analyzed"
        ) from exc
    db.commit()  # ends the read-only transaction; the inputs are plain data now
    try:
        result = service.run_cover_letter(
            inputs, provider=provider, recorder=buffer, verifier=verifier
        )
    except CoverInvariantError as exc:
        logger.error("cover letter failed its grounding invariant: %s", exc)
        flush_runs(buffer.records, recorder, db)
        raise ApiError(
            500,
            "The cover letter failed an internal grounding check.",
            code="grounding_check_failed",
        ) from exc
    except Exception:
        flush_runs(buffer.records, recorder, db)  # keep the telemetry, then propagate
        raise
    row = service.store_cover_letter(db, inputs.tailored_id, result)
    db.commit()
    response = CoverLetterResponse(
        cover_letter_id=row.id, letter=result.letter, report=result.report
    )
    flush_runs(buffer.records, recorder, db)
    return response


@router.get("/tailored/{tailored_id}/cover-letters", response_model=list[CoverLetterSummaryOut])
def list_cover_letters(tailored_id: str, db: Db) -> list[CoverLetterSummaryOut]:
    return [
        CoverLetterSummaryOut(
            id=row.id, tailored_resume_id=row.tailored_resume_id, created_at=row.created_at
        )
        for row in service.list_cover_letters(db, tailored_id)
    ]


@router.get("/cover-letters/{cover_id}", response_model=CoverLetterOut)
def get_cover_letter(cover_id: str, db: Db) -> CoverLetterOut:
    return _out(_get(db, cover_id))


@router.get(
    "/cover-letters/{cover_id}/pdf",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
)
def export_cover_letter_pdf(cover_id: str, db: Db, paper: PaperQuery = "us-letter") -> Response:
    row = _get(db, cover_id)
    letter = service.stored_letter(row)
    filename = _filename(row, "pdf")
    db.commit()  # ends the read-only transaction before the Typst render (up to seconds)
    if not typst_available():
        raise ApiError(
            503,
            "PDF rendering is unavailable: the typst CLI is not installed.",
            code="render_unavailable",
        )
    try:
        pdf = render_cover_pdf(letter, paper=paper)
    except RenderBusyError as exc:
        raise ApiError(503, str(exc), code="render_busy") from exc
    except RenderError as exc:
        raise ApiError(
            422, f"Could not render the cover letter: {exc}", code="render_failed"
        ) from exc
    return Response(pdf, media_type="application/pdf", headers={"Content-Disposition": filename})


@router.get(
    "/cover-letters/{cover_id}/txt",
    response_class=Response,
    responses={200: {"content": {"text/plain": {}}}},
)
def export_cover_letter_txt(cover_id: str, db: Db) -> Response:
    row = _get(db, cover_id)
    return Response(
        service.stored_letter(row).to_text(),
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": _filename(row, "txt")},
    )
