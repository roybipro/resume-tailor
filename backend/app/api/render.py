"""PDF rendering endpoints (FR-7)."""

from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Response

from app.render.ats import AtsReport, ats_check
from app.render.typst import RenderError, render_pdf, typst_available
from app.schemas.tailored import TailoredResume

router = APIRouter(prefix="/render", tags=["render"])

TemplateQuery = Annotated[Literal["classic"], Query()]
PaperQuery = Annotated[Literal["us-letter", "a4"], Query()]


def _render(resume: TailoredResume, template: str, paper: str) -> bytes:
    if not typst_available():
        raise HTTPException(503, "PDF rendering is unavailable: the typst CLI is not installed.")
    try:
        return render_pdf(resume, template=template, paper=paper)
    except RenderError as exc:
        raise HTTPException(422, f"Could not render the resume: {exc}") from exc


@router.post("/pdf", response_class=Response, responses={200: {"content": {"application/pdf": {}}}})
def render_pdf_endpoint(
    resume: TailoredResume, template: TemplateQuery = "classic", paper: PaperQuery = "us-letter"
) -> Response:
    pdf = _render(resume, template, paper)
    return Response(
        pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": 'attachment; filename="resume.pdf"'},
    )


@router.post("/ats-check")
def ats_check_endpoint(
    resume: TailoredResume, template: TemplateQuery = "classic", paper: PaperQuery = "us-letter"
) -> AtsReport:
    return ats_check(_render(resume, template, paper), resume)
