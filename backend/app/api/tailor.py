"""``POST /tailor`` (FR-6) plus read access to stored, immutable tailored resumes."""

import logging
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, Field

from app.api.deps import Db, provider_dep, rate_limit_dep, recorder_dep
from app.api.errors import ApiError
from app.api.pagination import PageParams, set_total_count
from app.api.render import PaperQuery, TemplateQuery, render_or_http_error
from app.core.config import get_settings
from app.core.telemetry import InMemoryRunRecorder, RunRecorder
from app.db.models import TailoredResume as TailoredResumeRow
from app.llm.base import LLMProvider
from app.render.docx import DOCX_MEDIA_TYPE, render_docx
from app.render.typst import RenderError, make_page_counter, typst_available
from app.schemas.common import RequiredId, StrictModel
from app.schemas.tailored import TailoredResume
from app.services import decisions as decisions_service
from app.services import tailoring as service
from app.services.profiles import ProfileNotFoundError, VersionNotFoundError
from app.services.telemetry import flush_runs
from app.tailor.budget import PageCounter
from app.tailor.engine import DropKind, TailorInvariantError, TailorReport
from app.tailor.retrieval import DenseReranker, get_dense_reranker
from app.verify.policy import VerificationReport
from app.verify.verifier import Verifier

logger = logging.getLogger(__name__)
router = APIRouter(tags=["tailor"])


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
    # Short transactions: read the inputs, end the read transaction, run the slow work (LLM
    # calls, Typst page counting) without a connection held, then write the results at once.
    # Runs are buffered and written (with the tailored row, or alone on failure) afterwards.
    buffer = InMemoryRunRecorder()
    try:
        inputs = service.load_tailor_inputs(db, profile_id=body.profile_id, job_id=body.job_id)
    except (ProfileNotFoundError, VersionNotFoundError) as exc:
        raise ApiError(404, "Profile not found.", code="profile_not_found") from exc
    except service.JobNotFoundError as exc:
        raise ApiError(404, "Job not found.", code="job_not_found") from exc
    except service.JobNotAnalyzedError as exc:
        raise ApiError(
            409, "The job has no analysis yet. Analyze the job first.", code="job_not_analyzed"
        ) from exc
    db.commit()  # ends the read-only transaction; the inputs are plain data now
    try:
        result = service.run_tailoring(
            inputs,
            max_pages=body.max_pages,
            provider=provider,
            recorder=buffer,
            page_counter=page_counter,
            reranker=reranker,
            verifier=verifier,
            policy=get_settings().verifier_mode,
        )
    except TailorInvariantError as exc:
        logger.error("tailoring failed its grounding invariant: %s", exc)
        flush_runs(buffer.records, recorder, db)
        raise ApiError(
            500, "Tailoring failed an internal grounding check.", code="grounding_check_failed"
        ) from exc
    except Exception:
        flush_runs(buffer.records, recorder, db)  # keep the telemetry, then propagate
        raise
    row = service.store_tailored(db, inputs, result)
    db.commit()
    # Built before telemetry so a failed (rolled-back) telemetry write cannot affect it.
    response = TailorResponse(
        tailored_id=row.id,
        resume=result.resume,
        report=_report(result.status, result.report),
    )
    flush_runs(buffer.records, recorder, db)
    return response


@router.get("/tailored", response_model=list[TailoredSummaryOut])
def list_tailored(
    db: Db,
    page: PageParams,
    response: Response,
    job_id: Annotated[str | None, Query(max_length=64)] = None,
) -> list[TailoredSummaryOut]:
    set_total_count(response, service.count_tailored(db, job_id))
    rows = service.list_tailored(db, job_id, limit=page.limit, offset=page.offset)
    return [_summary(row) for row in rows]


@router.get("/tailored/{tailored_id}", response_model=TailoredOut)
def get_tailored(tailored_id: str, db: Db) -> TailoredOut:
    try:
        row = service.get_tailored(db, tailored_id)
    except service.TailoredNotFoundError as exc:
        raise ApiError(404, "Tailored resume not found.", code="tailored_not_found") from exc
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
        raise ApiError(404, "Tailored resume not found.", code="tailored_not_found") from exc
    resume = decisions_service.exportable_resume(db, row)
    db.commit()  # ends the read-only transaction before the render; the resume is plain data
    try:
        data = render_docx(resume, paper=paper)
    except RenderError as exc:
        raise ApiError(422, f"Could not render the resume: {exc}", code="render_failed") from exc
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
        raise ApiError(404, "Tailored resume not found.", code="tailored_not_found") from exc
    resume = decisions_service.exportable_resume(db, row)
    db.commit()  # ends the read-only transaction before the Typst render (up to seconds)
    pdf = render_or_http_error(resume, template, paper)
    return Response(
        pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="resume-{tailored_id[:8]}.pdf"'},
    )
