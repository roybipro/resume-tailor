"""PDF rendering endpoints (FR-7)."""

import logging
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Response
from pydantic import BaseModel

from app.api.errors import ApiError
from app.render.ats import AtsReport, ats_check
from app.render.typst import (
    TEMPLATE_INFO,
    RenderBusyError,
    RenderError,
    render_pdf,
    typst_available,
)
from app.schemas.tailored import TailoredResume

logger = logging.getLogger("app.api.render")
router = APIRouter(prefix="/render", tags=["render"])

TemplateQuery = Annotated[Literal["classic", "modern", "compact"], Query()]
PaperQuery = Annotated[Literal["us-letter", "a4"], Query()]


def render_or_http_error(resume: TailoredResume, template: str, paper: str) -> bytes:
    if not typst_available():
        raise ApiError(
            503,
            "PDF rendering is unavailable: the typst CLI is not installed.",
            code="render_unavailable",
        )
    try:
        return render_pdf(resume, template=template, paper=paper)
    except RenderBusyError as exc:
        raise ApiError(503, str(exc), code="render_busy") from exc
    except RenderError as exc:
        raise ApiError(422, f"Could not render the resume: {exc}", code="render_failed") from exc


class TemplateOut(BaseModel):
    name: Literal["classic", "modern", "compact"]
    description: str


@router.get("/templates")
def list_templates() -> list[TemplateOut]:
    return [TemplateOut(name=n, description=d) for n, d in TEMPLATE_INFO.items()]


@router.post("/pdf", response_class=Response, responses={200: {"content": {"application/pdf": {}}}})
def render_pdf_endpoint(
    resume: TailoredResume, template: TemplateQuery = "classic", paper: PaperQuery = "us-letter"
) -> Response:
    pdf = render_or_http_error(resume, template, paper)
    return Response(
        pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": 'attachment; filename="resume.pdf"'},
    )


@router.post("/ats-check")
def ats_check_endpoint(
    resume: TailoredResume, template: TemplateQuery = "classic", paper: PaperQuery = "us-letter"
) -> AtsReport:
    pdf = render_or_http_error(resume, template, paper)
    try:
        return ats_check(pdf, resume)
    except Exception as exc:  # pypdf raises many unrelated types on odd PDFs
        logger.warning("ATS check failed: %s", type(exc).__name__)
        raise ApiError(
            422, "The rendered PDF could not be analysed.", code="ats_check_failed"
        ) from exc
