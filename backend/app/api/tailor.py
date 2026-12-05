"""``POST /tailor`` (FR-6) plus read access to stored, immutable tailored resumes."""

import logging
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.jobs import provider_dep, rate_limit_dep, recorder_dep
from app.api.render import PaperQuery, TemplateQuery, render_or_http_error
from app.core.config import get_settings
from app.core.telemetry import InMemoryRunRecorder, RunRecorder
from app.db.models import TailoredResume as TailoredResumeRow
from app.db.session import get_db
from app.llm.base import LLMProvider
from app.render.docx import DOCX_MEDIA_TYPE, render_docx
from app.render.typst import RenderError, make_page_counter, typst_available
from app.schemas.common import RequiredId, StrictModel
from app.schemas.tailored import TailoredResume
from app.services import decisions as decisions_service
from app.services import tailoring as service
from app.services.profiles import ProfileNotFoundError, VersionNotFoundError
from app.tailor.budget import PageCounter
from app.tailor.engine import DropKind, TailorInvariantError, TailorReport
from app.tailor.retrieval import DenseReranker, get_dense_reranker
from app.verify.policy import VerificationReport
from app.verify.verifier import Verifier

logger = logging.getLogger(__name__)
router = APIRouter(tags=["tailor"])
Db = Annotated[Session, Depends(get_db)]


class TailorRequest(StrictModel):
    profile_id: RequiredId
    job_id: RequiredId
    max_pages: Literal[1, 2] = 1
    template: Literal["classic", "modern", "compact"] = "classic"
    """Template used to count pages for the page budget; not stored (pick it again on export)."""


class DroppedOut(BaseModel):
    id: str
    kind: DropKind
    reason: str


class ReportOut(BaseModel):
    """What the engine did. ``reverted`` bullets failed verification and show the original
    text; ``flagged`` bullets (``flag`` policy) keep unverified text that is never exported
    unless accepted. ``verification`` holds the verifier's counts, method and failures."""

    status: Literal["ok", "fallback"]
    dropped: list[DroppedOut]
    reverted: list[str]
    rephrased: list[str]
    unchanged: list[str]
    flagged: list[str] = Field(default_factory=list)
    summary_source: Literal["llm", "profile", "none"]
    summary_flags: list[str] = Field(default_factory=list)
    verification: VerificationReport | None = None


class TailorResponse(BaseModel):
    tailored_id: str
    resume: TailoredResume
    report: ReportOut


class TailoredSummaryOut(BaseModel):
    id: str
    job_id: str
    profile_version_id: str
    created_at: datetime


class TailoredOut(TailoredSummaryOut):
    resume: TailoredResume
    report: ReportOut | None = None
    """The stored tailoring report; ``None`` for resumes stored before reports were kept."""


def page_counter_dep(body: TailorRequest) -> PageCounter | None:
    """Count pages with the real Typst renderer, using the template the user picked; fall back
    to the line estimate without Typst."""
    return make_page_counter(body.template) if typst_available() else None


def reranker_dep() -> DenseReranker | None:
    """Dense re-ranking only when ``sentence-transformers`` and a locally cached model exist."""
    return get_dense_reranker()


def verifier_dep() -> Verifier:
    """NLI cross-encoder only when ``sentence-transformers`` and a locally cached model exist;
    otherwise the deterministic lexical verifier."""
    return Verifier.from_settings()


def _report(status: Literal["ok", "fallback"], report: TailorReport) -> ReportOut:
    return ReportOut.model_validate(report.to_json(status))


def _stored_report(row: TailoredResumeRow) -> ReportOut | None:
    return ReportOut.model_validate(row.report) if row.report else None


def _summary(row: TailoredResumeRow) -> TailoredSummaryOut:
    return TailoredSummaryOut(
        id=row.id,
        job_id=row.job_id,
        profile_version_id=row.profile_version_id,
        created_at=row.created_at,
    )


def _flush_runs(buffer: InMemoryRunRecorder, recorder: RunRecorder, db: Session) -> None:
    """Write buffered runs. Telemetry is best effort: a failure is logged, never raised."""
    try:
        for run in buffer.records:
            recorder.record(run)
    except Exception:
        logger.exception("failed to record tailoring telemetry")
        db.rollback()


@router.post("/tailor", response_model=TailorResponse, dependencies=[Depends(rate_limit_dep)])
def tailor(
    body: TailorRequest,
    provider: Annotated[LLMProvider, Depends(provider_dep)],
    recorder: Annotated[RunRecorder, Depends(recorder_dep)],
    page_counter: Annotated[PageCounter | None, Depends(page_counter_dep)],
    reranker: Annotated[DenseReranker | None, Depends(reranker_dep)],
    verifier: Annotated[Verifier, Depends(verifier_dep)],
    db: Db,
) -> TailorResponse:
    # Runs are buffered and written after the tailored row commits (the DB recorder commits).
    buffer = InMemoryRunRecorder()
    try:
        outcome = service.tailor_for_job(
            db,
            profile_id=body.profile_id,
            job_id=body.job_id,
            max_pages=body.max_pages,
            provider=provider,
            recorder=buffer,
            page_counter=page_counter,
            reranker=reranker,
            verifier=verifier,
            policy=get_settings().verifier_mode,
        )
    except (ProfileNotFoundError, VersionNotFoundError) as exc:
        raise HTTPException(status_code=404, detail="Profile not found.") from exc
    except service.JobNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Job not found.") from exc
    except service.JobNotAnalyzedError as exc:
        raise HTTPException(
            status_code=409, detail="The job has no analysis yet. Analyze the job first."
        ) from exc
    except TailorInvariantError as exc:
        db.rollback()
        _flush_runs(buffer, recorder, db)
        raise HTTPException(
            status_code=500, detail="Tailoring failed an internal grounding check."
        ) from exc
    db.commit()
    # Built before telemetry so a failed (rolled-back) telemetry write cannot affect it.
    response = TailorResponse(
        tailored_id=outcome.row.id,
        resume=outcome.result.resume,
        report=_report(outcome.result.status, outcome.result.report),
    )
    _flush_runs(buffer, recorder, db)
    return response


@router.get("/tailored", response_model=list[TailoredSummaryOut])
def list_tailored(
    db: Db, job_id: Annotated[str | None, Query(max_length=64)] = None
) -> list[TailoredSummaryOut]:
    return [_summary(row) for row in service.list_tailored(db, job_id)]


@router.get("/tailored/{tailored_id}", response_model=TailoredOut)
def get_tailored(tailored_id: str, db: Db) -> TailoredOut:
    try:
        row = service.get_tailored(db, tailored_id)
    except service.TailoredNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Tailored resume not found.") from exc
    return TailoredOut(
        **_summary(row).model_dump(),
        resume=service.stored_resume(row),
        report=_stored_report(row),
    )


@router.get(
    "/tailored/{tailored_id}/docx",
    response_class=Response,
    responses={200: {"content": {DOCX_MEDIA_TYPE: {}}}},
)
def export_tailored_docx(tailored_id: str, db: Db, paper: PaperQuery = "us-letter") -> Response:
    """Export a stored tailored resume as an ATS-friendly DOCX (FR-12), from the same
    exportable view as the PDF so flagged or rejected text never leaks."""
    try:
        row = service.get_tailored(db, tailored_id)
    except service.TailoredNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Tailored resume not found.") from exc
    try:
        data = render_docx(decisions_service.exportable_resume(db, row), paper=paper)
    except RenderError as exc:
        raise HTTPException(422, f"Could not render the resume: {exc}") from exc
    return Response(
        data,
        media_type=DOCX_MEDIA_TYPE,
        headers={"Content-Disposition": f'attachment; filename="resume-{tailored_id[:8]}.docx"'},
    )


@router.get(
    "/tailored/{tailored_id}/pdf",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
)
def export_tailored_pdf(
    tailored_id: str,
    db: Db,
    template: TemplateQuery = "classic",
    paper: PaperQuery = "us-letter",
) -> Response:
    """Render a stored tailored resume to PDF (FR-7).

    Rendered from :func:`app.verify.policy.export_view`: a flagged bullet or summary is shown
    with its original text unless the user accepted it (NFR Accuracy); rejected changes show the
    original text (FR-9)."""
    try:
        row = service.get_tailored(db, tailored_id)
    except service.TailoredNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Tailored resume not found.") from exc
    pdf = render_or_http_error(decisions_service.exportable_resume(db, row), template, paper)
    return Response(
        pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="resume-{tailored_id[:8]}.pdf"'},
    )
