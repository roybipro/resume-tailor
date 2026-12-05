"""Shared helpers for the render tests."""

import json
from pathlib import Path
from typing import Any

from app.eval.unchanged import resume_from_profile
from app.grounding.ids import assign_missing_ids
from app.schemas.profile import MasterProfile
from app.schemas.tailored import TailoredResume

FIXTURES = Path(__file__).parent / "fixtures"
__all__ = ["FIXTURES", "resume_from_profile", "sample_resume"]


def sample_resume() -> TailoredResume:
    data: dict[str, Any] = json.loads((FIXTURES / "profile_sample.json").read_text("utf-8"))
    return resume_from_profile(assign_missing_ids(MasterProfile.model_validate(data)))
