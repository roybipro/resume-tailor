"""Success metrics from the PRD that the app tracks itself: user edits per tailored resume and
the self-reported interview callback rate."""

from fastapi import APIRouter
from pydantic import BaseModel

from app.api.deps import Db
from app.services import metrics as service

router = APIRouter(prefix="/metrics", tags=["metrics"])


class EditMetricsOut(BaseModel):
    tailored_resumes: int
    edited_resumes: int
    total_edits: int
    """Saved bullet edits (reverts not counted); editing one bullet twice counts twice."""
    avg_edits_per_resume: float | None
    """``total_edits / tailored_resumes``; null with no tailored resumes."""
    target_avg_below: float


class CallbackMetricsOut(BaseModel):
    applications_sent: int
    """Applications past ``draft``."""
    callbacks: int
    callback_rate: float | None
    """``callbacks / applications_sent``; null with nothing sent."""


class SuccessMetricsOut(BaseModel):
    edits: EditMetricsOut
    callbacks: CallbackMetricsOut


@router.get("", response_model=SuccessMetricsOut)
def get_metrics(db: Db) -> SuccessMetricsOut:
    m = service.success_metrics(db)
    return SuccessMetricsOut(
        edits=EditMetricsOut(**m.edits.__dict__),
        callbacks=CallbackMetricsOut(**m.callbacks.__dict__),
    )
