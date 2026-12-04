"""``POST /verify`` (FR-10): check one candidate text against its source text(s).

Used by the review UI when the user edits a bullet: the same checks the tailoring engine runs,
returned as a structured :class:`app.verify.verifier.Verdict`. Stateless; no data is stored.
"""

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import Field

from app.api.jobs import rate_limit_dep
from app.api.tailor import verifier_dep
from app.schemas.common import StrictModel
from app.verify.verifier import Verdict, Verifier, VerifyMode

router = APIRouter(tags=["verify"])

SourceText = Annotated[str, Field(min_length=1, max_length=2000)]


class VerifyRequest(StrictModel):
    source_texts: Annotated[list[SourceText], Field(min_length=1, max_length=20)]
    candidate: Annotated[str, Field(min_length=1, max_length=1000)]
    mode: VerifyMode | None = None
    """``rephrase`` (default for one source) or ``extractive`` (default for several)."""
    keep_numbers: bool = False
    """``rephrase`` mode: also fail if a number of the source is dropped."""


@router.post("/verify", response_model=Verdict, dependencies=[Depends(rate_limit_dep)])
def verify(body: VerifyRequest, verifier: Annotated[Verifier, Depends(verifier_dep)]) -> Verdict:
    return verifier.verify(
        body.candidate, body.source_texts, mode=body.mode, keep_numbers=body.keep_numbers
    )
