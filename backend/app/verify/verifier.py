"""The verifier (FR-10): one entry point that checks a candidate text against its source text(s).

Checks, in order (all always run, so the verdict lists every problem):

``numbers``
    every number token of the candidate is supported by a source
    (:func:`app.grounding.facts.unsupported_numbers`: kind-, sign- and unit-aware, number words
    included); in ``rephrase`` mode with ``keep_numbers`` every source number is also kept.
``skills``
    every skill the vocabulary finds in the candidate is found in a source.
``rephrase``
    closed-vocabulary rephrase: in ``rephrase`` mode every content word is justified by the
    source or the closed synonym table, no scope/seniority word is new
    (:func:`app.grounding.rephrase.unjustified_words`) and no hedged or other people's claim
    becomes the author's own (:func:`app.grounding.rephrase.agency_problems`); in
    ``extractive`` mode every sentence is such a rephrase of ONE source sentence
    (:func:`app.grounding.rephrase.summary_problems`).
``relations``
    numbers keep their from/to roles and their direction, and no negation is added or dropped
    (:mod:`app.verify.relations`).
``entailment``
    source |= candidate: an NLI cross-encoder (``method="nli"``) when one is configured,
    otherwise :class:`app.verify.nli.LexicalEntailment` (``method="lexical"``).

``ok`` is true only if every check passed.
"""

from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, Field

from app.core.config import Settings, get_settings
from app.grounding.facts import extract_skills, unsupported_numbers
from app.grounding.rephrase import agency_problems, summary_problems, unjustified_words
from app.grounding.skills_vocab import SkillVocab
from app.verify.nli import (
    EntailmentMethod,
    EntailmentResult,
    LexicalEntailment,
    NLIModel,
    get_nli_model,
    model_entailment,
)
from app.verify.relations import negation_problems, number_relation_problems

CheckName = Literal["numbers", "skills", "rephrase", "relations", "entailment"]
VerifyMode = Literal["rephrase", "extractive"]
CHECK_ORDER: tuple[CheckName, ...] = ("numbers", "skills", "rephrase", "relations", "entailment")


class CheckResult(BaseModel):
    name: CheckName
    passed: bool
    detail: str
    """One line: ``"ok"`` or the problems joined with ``"; "``."""
    problems: list[str] = Field(default_factory=list)


class Verdict(BaseModel):
    ok: bool
    method: EntailmentMethod
    """Which entailment method ran: ``nli`` (cross-encoder) or ``lexical`` (fallback)."""
    mode: VerifyMode
    checks: list[CheckResult]
    entailment_score: float | None = None

    @property
    def problems(self) -> list[str]:
        """Every failed check's problems, prefixed with the check name."""
        return [f"{c.name}: {p}" for c in self.checks if not c.passed for p in c.problems]

    def failed(self) -> list[CheckName]:
        return [c.name for c in self.checks if not c.passed]


def _result(name: CheckName, problems: list[str]) -> CheckResult:
    return CheckResult(
        name=name,
        passed=not problems,
        detail="ok" if not problems else "; ".join(problems),
        problems=problems,
    )


class Verifier:
    """Checks candidate texts against their sources (see module docstring).

    ``nli`` is an optional :class:`app.verify.nli.NLIModel`; without one the deterministic
    lexical entailment is used. ``threshold`` is the minimum entailment probability.
    """

    def __init__(self, nli: NLIModel | None = None, threshold: float = 0.5) -> None:
        self.nli = nli
        self.threshold = threshold
        self._lexical = LexicalEntailment()

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> "Verifier":
        """NLI cross-encoder if the ``ml`` extra and a locally cached model exist, else lexical."""
        settings = settings or get_settings()
        return cls(get_nli_model(settings.nli_model), settings.nli_threshold)

    @property
    def method(self) -> EntailmentMethod:
        return "nli" if self.nli is not None else "lexical"

    def verify(
        self,
        candidate: str,
        sources: Sequence[str],
        *,
        vocab: SkillVocab | None = None,
        mode: VerifyMode | None = None,
        keep_numbers: bool = False,
    ) -> Verdict:
        """Verify ``candidate`` against ``sources``.

        ``mode`` defaults to ``rephrase`` for one source and ``extractive`` for several.
        ``keep_numbers`` (``rephrase`` mode only) also fails a candidate that drops a number
        of its source - used by tailoring, where a rephrase must keep every metric.
        """
        vocab = vocab or SkillVocab.default()
        texts = [s for s in sources if s.strip()]
        mode = mode or ("rephrase" if len(texts) == 1 else "extractive")

        numbers = [
            f"number '{t}' is not in the source"
            for t in unsupported_numbers(candidate, texts, vocab)
        ]
        if mode == "rephrase" and keep_numbers and texts:
            numbers += [
                f"number '{t}' from the source is missing"
                for t in unsupported_numbers(texts[0], [candidate], vocab)
            ]

        source_skills = {skill for text in texts for skill in extract_skills(text, vocab)}
        skills = [
            f"skill '{skill}' is not in the source"
            for skill in extract_skills(candidate, vocab)
            if skill not in source_skills
        ]

        if not texts:
            rephrase = ["no source text"]
        elif mode == "rephrase":
            scope, new = unjustified_words(candidate, texts[0], vocab)
            rephrase = [f"scope word '{w}' is not in the source" for w in scope]
            rephrase += [f"word '{w}' is not in the source" for w in new]
            rephrase += agency_problems(candidate, texts[0], vocab)
        else:
            rephrase = summary_problems(candidate, texts, vocab)

        relations = number_relation_problems(candidate, texts, vocab)
        relations += negation_problems(candidate, texts)

        entailment = self._entailment(candidate, texts, vocab)
        checks = [
            _result("numbers", numbers),
            _result("skills", skills),
            _result("rephrase", rephrase),
            _result("relations", relations),
            _result("entailment", entailment.problems),
        ]
        return Verdict(
            ok=all(c.passed for c in checks),
            method=entailment.method,
            mode=mode,
            checks=checks,
            entailment_score=entailment.score,
        )

    def _entailment(
        self, candidate: str, texts: Sequence[str], vocab: SkillVocab
    ) -> EntailmentResult:
        if self.nli is not None:
            return model_entailment(self.nli, candidate, texts, self.threshold)
        return self._lexical.check(candidate, texts, vocab)
