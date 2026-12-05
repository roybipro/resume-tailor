"""Match-report contract (FR-8): how well a profile or tailored resume covers a JD."""

from typing import Annotated, Literal

from pydantic import Field

from app.schemas.common import StrictModel

CoverageStatus = Literal["covered", "partial", "missing"]
Priority = Literal["must", "nice"]
MatchSource = Literal["profile", "tailored"]


class SupportingBullet(StrictModel):
    """A bullet that backs a requirement. ``reason`` is ``"skill: PyTorch"`` or ``"text match"``."""

    bullet_id: str
    entry_id: str
    text: str
    reason: str


class RequirementCoverage(StrictModel):
    requirement_id: str
    text: str
    priority: Priority
    status: CoverageStatus
    skills: list[str] = Field(default_factory=list)
    """Canonical skills the requirement asks for."""
    matched_skills: list[str] = Field(default_factory=list)
    """Requirement skills the resume shows directly (bullet text/tags, skills list, projects)."""
    implied_skills: list[str] = Field(default_factory=list)
    """Requirement skills only implied by a more specific skill (weaker evidence)."""
    missing_skills: list[str] = Field(default_factory=list)
    skill_sources: list[str] = Field(default_factory=list)
    """Where skills were found outside bullets, e.g. ``"Skills: PyTorch"``."""
    text_similarity: Annotated[float, Field(ge=0.0, le=1.0)] = 0.0
    """Best normalized BM25 relevance of any bullet to the requirement text."""
    supporting: Annotated[list[SupportingBullet], Field(max_length=3)] = Field(default_factory=list)


class Gap(StrictModel):
    requirement_id: str
    text: str
    priority: Priority
    missing_skills: list[str] = Field(default_factory=list)


class MatchReport(StrictModel):
    source: MatchSource
    job_id: str | None = None
    profile_id: str | None = None
    profile_version_id: str | None = None
    tailored_id: str | None = None
    match_score: Annotated[float, Field(ge=0.0, le=100.0)]
    """Weighted coverage, 0-100 (must-have x2, nice-to-have x1, partial counts half)."""
    keyword_coverage: Annotated[float, Field(ge=0.0, le=100.0)] | None = None
    """Percent of JD keywords found in the resume; ``None`` when the JD lists no keywords."""
    keywords_covered: list[str] = Field(default_factory=list)
    keywords_missing: list[str] = Field(default_factory=list)
    must_have_coverage: Annotated[float, Field(ge=0.0, le=100.0)] | None = None
    covered_count: int
    partial_count: int
    missing_count: int
    requirements: list[RequirementCoverage]
    gaps: list[Gap]
