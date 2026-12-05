"""Cover letter contracts (FR-13).

The LLM only returns :class:`LLMCoverOutput`: an ordered list of body sentences, each citing
the profile sources it restates. The engine builds the :class:`CoverLetter` itself: greeting,
opening ("I am applying for the <title> role at <company>."), thanks, sign-off and signature
are a small closed set of ``template`` sentences made from the sanitised job title / company
and the profile name. Every other sentence is ``factual``: it cites at least one source and
passed the verifier against exactly those sources.
"""

from typing import Annotated, Literal

from pydantic import BaseModel, Field, model_validator

from app.schemas.common import StrictModel

MAX_LLM_SENTENCES = 12
"""Schema bound on the model's reply; the engine keeps at most :data:`MAX_BODY_SENTENCES`."""
MAX_BODY_SENTENCES = 8
MIN_BODY_SENTENCES = 2
"""Fewer verified sentences than this and the engine falls back to a deterministic letter."""
MAX_SOURCES_PER_SENTENCE = 5
MAX_SENTENCE_CHARS = 400
_LLM_TEXT_MAX = 2000

SentenceKind = Literal["template", "factual"]


class LLMCoverSentence(StrictModel):
    source_ids: Annotated[
        list[Annotated[str, Field(max_length=64)]], Field(max_length=MAX_SOURCES_PER_SENTENCE)
    ] = Field(default_factory=list)
    """Profile bullet / entry IDs or ``"summary"`` the sentence restates. A sentence without
    sources is dropped by the engine (it is not rejected here, so it can be reported)."""
    text: Annotated[str, Field(max_length=_LLM_TEXT_MAX)]
    new_paragraph: bool = False
    """Start a new body paragraph with this sentence."""


class LLMCoverOutput(StrictModel):
    sentences: Annotated[list[LLMCoverSentence], Field(min_length=1, max_length=MAX_LLM_SENTENCES)]


class CoverSentence(StrictModel):
    kind: SentenceKind
    text: Annotated[str, Field(min_length=1, max_length=600)]
    source_ids: Annotated[list[str], Field(max_length=MAX_SOURCES_PER_SENTENCE)] = Field(
        default_factory=list
    )

    @model_validator(mode="after")
    def _citations_match_kind(self) -> "CoverSentence":
        if self.kind == "factual" and not self.source_ids:
            raise ValueError("a factual sentence must cite at least one source")
        if self.kind == "template" and self.source_ids:
            raise ValueError("a template sentence cites no source")
        return self


class CoverParagraph(StrictModel):
    sentences: Annotated[list[CoverSentence], Field(min_length=1, max_length=MAX_BODY_SENTENCES)]


class CoverLetter(StrictModel):
    job_title: Annotated[str, Field(max_length=200)] = ""
    """Sanitised job title (from the JD analysis: untrusted, plain data only)."""
    company: Annotated[str, Field(max_length=200)] = ""
    """Sanitised company name (from the JD analysis: untrusted, plain data only)."""
    name: Annotated[str, Field(max_length=200)] = ""
    """The profile name (``basics.name``)."""
    greeting: Annotated[str, Field(max_length=300)]
    paragraphs: Annotated[list[CoverParagraph], Field(min_length=1, max_length=8)]
    closing: Annotated[str, Field(max_length=100)]
    signature: Annotated[str, Field(max_length=200)] = ""

    def sentences(self) -> list[CoverSentence]:
        return [s for p in self.paragraphs for s in p.sentences]

    def factual(self) -> list[CoverSentence]:
        return [s for s in self.sentences() if s.kind == "factual"]

    def to_text(self) -> str:
        """Plain-text form (the TXT download)."""
        blocks = [self.greeting]
        blocks += [" ".join(s.text for s in p.sentences) for p in self.paragraphs]
        sign = self.closing + ("\n" + self.signature if self.signature else "")
        blocks.append(sign)
        return "\n\n".join(blocks) + "\n"


class DroppedSentence(BaseModel):
    index: int
    """Position in the model's reply (0-based)."""
    text: str
    source_ids: list[str]
    reasons: list[str]


class CoverReport(BaseModel):
    status: Literal["ok", "fallback"]
    fallback_reason: str | None = None
    """``llm_error`` or ``too_few_verified_sentences`` when ``status`` is ``fallback``."""
    method: str
    """Entailment method the verifier used (``nli`` or ``lexical``)."""
    proposed: int = 0
    """Sentences the model proposed."""
    verified: int = 0
    """Factual sentences in the letter (every one passed the verifier)."""
    dropped: list[DroppedSentence] = Field(default_factory=list)

    def verifier_result(self) -> dict[str, int | str]:
        return {
            "proposed": self.proposed,
            "verified": self.verified,
            "dropped": len(self.dropped),
            "method": self.method,
            "status": self.status,
        }
