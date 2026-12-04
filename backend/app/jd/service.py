"""JD analysis pipeline: sanitize -> cache -> LLM (structured) -> grounding post-validation."""

import hashlib
import re
import time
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
from app.llm.base import LLMError, LLMProvider, Message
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


class InMemoryJDCache:
    def __init__(self) -> None:
        self._data: dict[str, JDAnalysis] = {}

    def get(self, key: str) -> JDAnalysis | None:
        hit = self._data.get(key)
        return hit.model_copy(deep=True) if hit else None

    def set(self, key: str, value: JDAnalysis) -> None:
        self._data[key] = value.model_copy(deep=True)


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


def analyze_jd(
    text: str,
    *,
    title: str | None = None,
    company: str | None = None,
    provider: LLMProvider,
    cache: JDCache,
    recorder: RunRecorder,
    job_id: str | None = None,
) -> JDAnalysis:
    """Raises ``JDTooShortError`` (bad input) or ``LLMError`` (provider trouble)."""
    jd = sanitize_jd(text)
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
        return cached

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
        record("error", started, error=type(exc).__name__)
        raise
    analysis = ground_analysis(result.parsed, jd.text, title=title, company=company)
    cache.set(key, analysis)
    record(
        "ok",
        started,
        input_tokens=result.usage.input_tokens,
        output_tokens=result.usage.output_tokens,
    )
    return analysis
