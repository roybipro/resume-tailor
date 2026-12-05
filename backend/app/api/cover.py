"""Cover letters (FR-13): generate from a stored tailored resume, read, download PDF / TXT."""

import logging
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.jobs import provider_dep, rate_limit_dep, recorder_dep
from app.api.render import PaperQuery
from app.api.tailor import verifier_dep
from app.core.telemetry import InMemoryRunRecorder, RunRecorder
from app.cover.engine import CoverInvariantError
from app.cover.render import render_cover_pdf
from app.cover.schemas import CoverLetter, CoverReport
from app.db.models import CoverLetter as CoverLetterRow
from app.db.session import get_db
from app.llm.base import LLMProvider
from app.render.typst import RenderBusyError, RenderError, typst_available
from app.services import cover_letters as service
from app.services.tailoring import JobNotAnalyzedError, JobNotFoundError, TailoredNotFoundError
from app.verify.verifier import Verifier

logger = logging.getLogger(__name__)
router = APIRouter(tags=["cover"])
Db = Annotated[Session, Depends(get_db)]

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
        raise HTTPException(status_code=404, detail=_NOT_FOUND) from exc


def _flush_runs(buffer: InMemoryRunRecorder, recorder: RunRecorder, db: Session) -> None:
    """Write buffered runs. Telemetry is best effort: a failure is logged, never raised."""
    try:
        for run in buffer.records:
            recorder.record(run)
    except Exception:
        logger.exception("failed to record cover-letter telemetry")
        db.rollback()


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
    buffer = InMemoryRunRecorder()
    try:
        outcome = service.create_cover_letter(
            db, tailored_id, provider=provider, recorder=buffer, verifier=verifier
        )
    except TailoredNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Tailored resume not found.") from exc
    except JobNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Job not found.") from exc
    except JobNotAnalyzedError as exc:
        raise HTTPException(
            status_code=409, detail="The job has no analysis yet. Analyze the job first."
        ) from exc
    except CoverInvariantError as exc:
        db.rollback()
        _flush_runs(buffer, recorder, db)
        raise HTTPException(
            status_code=500, detail="The cover letter failed an internal grounding check."
        ) from exc
    db.commit()
    response = CoverLetterResponse(
        cover_letter_id=outcome.row.id,
        letter=outcome.result.letter,
        report=outcome.result.report,
    )
    _flush_runs(buffer, recorder, db)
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
    if not typst_available():
        raise HTTPException(503, "PDF rendering is unavailable: the typst CLI is not installed.")
    try:
        pdf = render_cover_pdf(service.stored_letter(row), paper=paper)
    except RenderBusyError as exc:
        raise HTTPException(503, str(exc)) from exc
    except RenderError as exc:
        raise HTTPException(422, f"Could not render the cover letter: {exc}") from exc
    return Response(
        pdf, media_type="application/pdf", headers={"Content-Disposition": _filename(row, "pdf")}
    )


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
