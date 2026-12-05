"""Entailment (source |= candidate) for the verifier: an NLI cross-encoder when available,
otherwise a deterministic lexical fallback.

:class:`CrossEncoderNLI` needs the optional ``ml`` extra (``sentence-transformers``) AND the
model already in the local Hugging Face cache: it is loaded with ``local_files_only=True`` and
never downloads anything. :func:`get_nli_model` returns ``None`` when either is missing, and
the verifier then uses :class:`LexicalEntailment`.
"""

import importlib.util
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Literal, Protocol

from app.grounding.rephrase import content_words, split_sentences, unjustified_words
from app.grounding.skills_vocab import SkillVocab
from app.verify.relations import negation_problems, number_relation_problems

logger = logging.getLogger(__name__)

NLILabel = Literal["entailment", "neutral", "contradiction"]
EntailmentMethod = Literal["nli", "lexical"]


@dataclass(frozen=True)
class NLIScores:
    """Class probabilities for one (premise, hypothesis) pair."""

    entailment: float
    neutral: float
    contradiction: float

    @property
    def label(self) -> NLILabel:
        scores: dict[NLILabel, float] = {
            "entailment": self.entailment,
            "neutral": self.neutral,
            "contradiction": self.contradiction,
        }
        return max(scores, key=lambda k: scores[k])


class NLIModel(Protocol):
    """Anything that scores premise -> hypothesis pairs."""

    name: str

    def predict(self, pairs: Sequence[tuple[str, str]]) -> list[NLIScores]: ...


@dataclass(frozen=True)
class EntailmentResult:
    entailed: bool
    method: EntailmentMethod
    score: float
    """Lowest per-sentence score (entailment probability, or lexical coverage)."""
    problems: list[str]


def _excerpt(text: str, limit: int = 60) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _sentences(text: str) -> list[str]:
    return split_sentences(text) or [text]


def model_entailment(
    model: NLIModel, candidate: str, sources: Sequence[str], threshold: float
) -> EntailmentResult:
    """Every candidate sentence must be entailed (prob >= ``threshold``) by some source text.

    The whole joined source is also tried as a premise, so a sentence may rely on several
    source sentences of the same bullet.
    """
    premises = [s for s in sources if s.strip()]
    if len(premises) > 1:
        premises.append(" ".join(premises))
    if not premises:
        return EntailmentResult(False, "nli", 0.0, ["no source text"])
    sentences = _sentences(candidate)
    pairs = [(p, s) for s in sentences for p in premises]
    scores = model.predict(pairs)
    problems: list[str] = []
    lowest = 1.0
    for i, sentence in enumerate(sentences):
        chunk = scores[i * len(premises) : (i + 1) * len(premises)]
        best = max(chunk, key=lambda sc: sc.entailment)
        lowest = min(lowest, best.entailment)
        if best.entailment < threshold:
            problems.append(
                f"sentence '{_excerpt(sentence)}' is not entailed by the source "
                f"({best.label}, entailment {best.entailment:.2f} < {threshold:.2f})"
            )
    return EntailmentResult(not problems, "nli", round(lowest, 4), problems)


class LexicalEntailment:
    """Deterministic stand-in for NLI: content-token containment plus the relation checks.

    A candidate sentence is "entailed" if some source text justifies every one of its content
    words (same word up to inflection, or a closed-table synonym - the rephrase normalisation)
    and no number relation or negation differs from the sources. The score is the lowest
    per-sentence coverage (justified / content words).
    """

    method: EntailmentMethod = "lexical"

    def check(self, candidate: str, sources: Sequence[str], vocab: SkillVocab) -> EntailmentResult:
        texts = [s for s in sources if s.strip()]
        if not texts:
            return EntailmentResult(False, "lexical", 0.0, ["no source text"])
        problems: list[str] = []
        lowest = 1.0
        for sentence in _sentences(candidate):
            words = content_words(sentence, vocab)
            candidates: list[tuple[float, list[str]]] = []
            for text in texts:
                scope, new = unjustified_words(sentence, text, vocab)
                missing = scope + new
                candidates.append((1.0 if not words else 1 - len(missing) / len(words), missing))
                if not missing:
                    break
            best = max(candidates, key=lambda c: c[0])
            lowest = min(lowest, best[0])
            if best[1]:
                listed = ", ".join(f"'{w}'" for w in best[1][:5])
                problems.append(
                    f"sentence '{_excerpt(sentence)}' is not contained in the source "
                    f"(coverage {best[0]:.2f}; unsupported {listed})"
                )
        relations = number_relation_problems(candidate, texts, vocab)
        relations += negation_problems(candidate, texts)
        problems += [f"relation: {p}" for p in relations]
        return EntailmentResult(not problems, "lexical", round(lowest, 4), problems)


_LABEL_KEYS: dict[str, NLILabel] = {
    "entailment": "entailment",
    "entail": "entailment",
    "neutral": "neutral",
    "contradiction": "contradiction",
    "contradict": "contradiction",
}


class CrossEncoderNLI:
    """A sentence-transformers NLI cross-encoder, loaded from the local cache only."""

    def __init__(self, model_name: str, *, local_files_only: bool = True) -> None:
        from sentence_transformers import CrossEncoder

        self.name = model_name
        self._model: Any = CrossEncoder(model_name, local_files_only=local_files_only)
        config = getattr(self._model, "config", None) or getattr(
            getattr(self._model, "model", None), "config", None
        )
        id2label: dict[int, str] = dict(getattr(config, "id2label", {}) or {})
        self._labels: dict[int, NLILabel] = {}
        for index, label in id2label.items():
            key = _LABEL_KEYS.get(str(label).casefold())
            if key is not None:
                self._labels[int(index)] = key
        if set(self._labels.values()) != {"entailment", "neutral", "contradiction"}:
            # The common cross-encoder/nli-* label order.
            self._labels = {0: "contradiction", 1: "entailment", 2: "neutral"}

    def predict(self, pairs: Sequence[tuple[str, str]]) -> list[NLIScores]:
        if not pairs:
            return []
        raw = self._model.predict(list(pairs), apply_softmax=True, show_progress_bar=False)
        out: list[NLIScores] = []
        for row in raw:
            probs = {label: float(row[i]) for i, label in self._labels.items()}
            out.append(NLIScores(probs["entailment"], probs["neutral"], probs["contradiction"]))
        return out


def nli_available() -> bool:
    """True if the optional ``ml`` extra (sentence-transformers) is importable."""
    return importlib.util.find_spec("sentence_transformers") is not None


@lru_cache(maxsize=4)
def get_nli_model(model_name: str) -> NLIModel | None:
    """The process-wide NLI model, or ``None`` if the ``ml`` extra is absent or the model is not
    already in the local cache. Never downloads a model and never raises."""
    if not nli_available():
        return None
    try:
        return CrossEncoderNLI(model_name, local_files_only=True)
    except Exception:  # model missing / offline / incompatible: lexical entailment still works
        logger.warning("NLI model unavailable; using lexical entailment", exc_info=True)
        return None
