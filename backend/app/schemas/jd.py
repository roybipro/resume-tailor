"""Job-description analysis contract. Produced by an LLM from untrusted JD text, so every
list and string is bounded: absurd sizes are rejected rather than truncated."""

from typing import Annotated, Any, Literal

from pydantic import Field, field_validator, model_validator

from app.schemas.common import RequiredId, ShortText, SkillName, StrictModel, dedupe_casefold

Seniority = Literal["intern", "junior", "mid", "senior", "lead", "unknown"]

MAX_REQUIREMENTS = 30
MAX_RESPONSIBILITIES = 30
MAX_KEYWORDS = 60

RequirementText = Annotated[str, Field(min_length=1, max_length=300)]


class Requirement(StrictModel):
    """One requirement line from the JD, e.g. ``"3+ years of Python"``."""

    id: RequiredId
    text: RequirementText
    skills: Annotated[list[SkillName], Field(max_length=20)] = Field(default_factory=list)

    @field_validator("skills")
    @classmethod
    def _dedupe(cls, value: list[str]) -> list[str]:
        return dedupe_casefold(value)


class JDAnalysis(StrictModel):
    title: ShortText = ""
    company: ShortText = ""
    seniority: Seniority = "unknown"
    must_haves: Annotated[list[Requirement], Field(max_length=MAX_REQUIREMENTS)] = Field(
        default_factory=list
    )
    nice_to_haves: Annotated[list[Requirement], Field(max_length=MAX_REQUIREMENTS)] = Field(
        default_factory=list
    )
    responsibilities: Annotated[list[RequirementText], Field(max_length=MAX_RESPONSIBILITIES)] = (
        Field(default_factory=list)
    )
    keywords: Annotated[list[SkillName], Field(max_length=MAX_KEYWORDS)] = Field(
        default_factory=list
    )

    @field_validator("seniority", mode="before")
    @classmethod
    def _lower_seniority(cls, value: Any) -> Any:
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("keywords")
    @classmethod
    def _dedupe_keywords(cls, value: list[str]) -> list[str]:
        return dedupe_casefold(value)

    @model_validator(mode="after")
    def _requirement_ids_unique(self) -> "JDAnalysis":
        ids = [r.id for r in (*self.must_haves, *self.nice_to_haves)]
        duplicates = sorted({i for i in ids if ids.count(i) > 1})
        if duplicates:
            raise ValueError(f"duplicate requirement IDs: {', '.join(duplicates)}")
        return self

    def requirements(self) -> list[tuple[Literal["must", "nice"], Requirement]]:
        """All requirements tagged with their priority, must-haves first."""
        return [("must", r) for r in self.must_haves] + [("nice", r) for r in self.nice_to_haves]
