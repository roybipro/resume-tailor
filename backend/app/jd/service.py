"""JD analysis pipeline: sanitize -> cache -> LLM (structured) -> grounding post-validation."""

import hashlib
import re
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Protocol

from app.core.telemetry import RunRecord, RunRecorder
from app.grounding.facts import extract_skills
from app.jd.prompts import (
    JD_PROMPT_VERSION,
    build_system_prompt,
    build_user_message,
    new_boundary,
)
from app.jd.sanitize import hash_jd, sanitize_jd
from app.llm.base import LLMError, LLMOutputError, LLMProvider, Message
from app.llm.pricing import telemetry_fields
from app.schemas.jd import (
    MAX_KEYWORDS,
    MAX_REQUIREMENTS,
    MAX_RESPONSIBILITIES,
    JDAnalysis,
    Requirement,
)

JD_MAX_TOKENS = 3000


class JDCache(Protocol):
    def get(self, key: str) -> JDAnalysis | None: ...

    def set(self, key: str, value: JDAnalysis) -> None: ...


DEFAULT_CACHE_ENTRIES = 256


class EmptyAnalysisError(LLMOutputError):
    """The model returned an analysis with no requirements or responsibilities."""


@dataclass(frozen=True)
class JDAnalysisResult:
    jd_hash: str
    analysis: JDAnalysis


class InMemoryJDCache:
    """Bounded LRU cache (least recently used entry is evicted past ``max_entries``)."""

    def __init__(self, max_entries: int = DEFAULT_CACHE_ENTRIES) -> None:
        if max_entries < 1:
            raise ValueError("max_entries must be >= 1")
        self._max = max_entries
        self._data: OrderedDict[str, JDAnalysis] = OrderedDict()

    def __len__(self) -> int:
        return len(self._data)

    def get(self, key: str) -> JDAnalysis | None:
        hit = self._data.get(key)
        if hit is None:
            return None
        self._data.move_to_end(key)
        return hit.model_copy(deep=True)

    def set(self, key: str, value: JDAnalysis) -> None:
        self._data[key] = value.model_copy(deep=True)
        self._data.move_to_end(key)
        while len(self._data) > self._max:
            self._data.popitem(last=False)


def cache_key(text: str, provider: LLMProvider, title: str | None, company: str | None) -> str:
    parts = [hash_jd(text), JD_PROMPT_VERSION, provider.name, provider.model]
    parts += [" ".join((title or "").split()), " ".join((company or "").split())]
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()


def _appears(term: str, text: str, vocab_hits: set[str]) -> bool:
    if term.casefold() in vocab_hits:
        return True
    pattern = rf"(?<![A-Za-z0-9]){re.escape(term)}(?![A-Za-z0-9])"
    return re.search(pattern, text, re.IGNORECASE) is not None


def ground_analysis(
    analysis: JDAnalysis, jd_text: str, *, title: str | None, company: str | None
) -> JDAnalysis:
    """Drop skills/keywords that are not in the JD, dedupe, renumber requirement ids."""
    vocab_hits = {s.casefold() for s in extract_skills(jd_text)}

    def keep(terms: list[str]) -> list[str]:
        return [t for t in terms if _appears(t, jd_text, vocab_hits)]

    seen_text: set[str] = set()
    counter = 0

    def clean(reqs: list[Requirement]) -> list[Requirement]:
        nonlocal counter
        out: list[Requirement] = []
        for r in reqs:
            key = " ".join(r.text.casefold().split())
            if key in seen_text:
                continue
            seen_text.add(key)
            counter += 1
            out.append(Requirement(id=f"req_{counter}", text=r.text, skills=keep(r.skills)))
        return out[:MAX_REQUIREMENTS]

    must = clean(analysis.must_haves)
    nice = clean(analysis.nice_to_haves)
    resp = list(dict.fromkeys(analysis.responsibilities))[:MAX_RESPONSIBILITIES]
    keywords = list(dict.fromkeys(k for k in keep(analysis.keywords)))[:MAX_KEYWORDS]
    return JDAnalysis(
        title=" ".join((title or "").split())[:200] or analysis.title,
        company=" ".join((company or "").split())[:200] or analysis.company,
        seniority=analysis.seniority,
        must_haves=must,
        nice_to_haves=nice,
        responsibilities=resp,
        keywords=keywords,
    )


def analyze_jd(text: str, **kwargs: object) -> JDAnalysis:
    """Convenience wrapper around :func:`analyze_jd_result` returning only the analysis."""
    return analyze_jd_result(text, **kwargs).analysis  # type: ignore[arg-type]


def analyze_jd_result(
    text: str,
    *,
    title: str | None = None,
    company: str | None = None,
    provider: LLMProvider,
    cache: JDCache,
    recorder: RunRecorder,
    job_id: str | None = None,
) -> JDAnalysisResult:
    """Raises ``JDTooShortError`` (bad input) or ``LLMError`` (provider trouble)."""
    jd = sanitize_jd(text)
    jd_hash = hash_jd(jd.text)
    key = cache_key(jd.text, provider, title, company)

    def record(status: str, started: float, **extra: object) -> None:
        recorder.record(
            RunRecord(
                kind="jd_analysis",
                prompt_version=JD_PROMPT_VERSION,
                provider=provider.name,
                model=provider.model,
                latency_ms=int((time.perf_counter() - started) * 1000),
                status=status,  # type: ignore[arg-type]
                job_id=job_id,
                **extra,  # type: ignore[arg-type]
            )
        )

    started = time.perf_counter()
    cached = cache.get(key)
    if cached is not None:
        record("cache_hit", started)
        return JDAnalysisResult(jd_hash, cached)

    boundary = new_boundary()
    while boundary in jd.text:  # astronomically unlikely, but keep the delimiter unguessable
        boundary = new_boundary()
    try:
        result = provider.complete_json(
            system=build_system_prompt(boundary),
            messages=[
                Message("user", build_user_message(jd.text, boundary, title=title, company=company))
            ],
            schema=JDAnalysis,
            max_tokens=JD_MAX_TOKENS,
            temperature=0,
        )
    except LLMError as exc:
        record(
            "error",
            started,
            error=type(exc).__name__,
            **telemetry_fields(provider.model, exc.usage),
        )
        raise
    analysis = ground_analysis(result.parsed, jd.text, title=title, company=company)
    if not (analysis.must_haves or analysis.nice_to_haves or analysis.responsibilities):
        record(
            "error",
            started,
            error=EmptyAnalysisError.__name__,
            **telemetry_fields(result.model or provider.model, result.usage),
        )
        raise EmptyAnalysisError("the analysis contained no requirements or responsibilities")
    cache.set(key, analysis)
    record(
        "ok",
        started,
        **telemetry_fields(result.model or provider.model, result.usage),
    )
    return JDAnalysisResult(jd_hash, analysis)
