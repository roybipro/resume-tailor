"""Cover letter engine (FR-13): sources -> LLM (structured) -> gate + verify -> assemble.

The LLM only returns :class:`LLMCoverOutput` (body sentences with ``source_ids``). The engine:

* keeps a sentence only if it cites at least one source, every cited ID is a source of the
  tailored resume's exportable view (:func:`app.cover.sources.cover_sources`), it is a single
  sentence of reasonable length, not a repeat, and it passes the verifier in ``extractive``
  mode against EXACTLY its cited sources (numbers, skills, closed-vocabulary rephrase, number
  relations / negation, entailment). Failing sentences are DROPPED and listed in the report;
* writes the non-factual sentences itself from a closed template set
  (:mod:`app.cover.template`): greeting, "I am applying for the <title> role at <company>.",
  thanks, sign-off and the profile name. Title, company and name must each pass a strict
  allowlist as a whole, else they are left out (generic opening / unsigned letter);
* if fewer than :data:`MIN_BODY_SENTENCES` sentences survive, or the LLM fails, falls back to a
  deterministic letter whose body is the original text of the top three cited bullets (the
  model's valid citations first, then the resume's own order).

The only free words the verifier is told to ignore are the first-person pronouns "I" and "my"
(:data:`FIRST_PERSON`): a letter restates resume bullets in the first person, and those words
carry no claim. After assembly every factual sentence is re-verified; a failure raises
:class:`CoverInvariantError` (a bug, never a user error).
"""

import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from app.core.telemetry import RunRecord, RunRecorder
from app.cover.prompts import (
    COVER_PROMPT_VERSION,
    build_system_prompt,
    build_user_message,
    new_boundary,
)
from app.cover.schemas import (
    MAX_BODY_SENTENCES,
    MAX_SENTENCE_CHARS,
    MIN_BODY_SENTENCES,
    CoverLetter,
    CoverParagraph,
    CoverReport,
    CoverSentence,
    DroppedSentence,
    LLMCoverOutput,
    LLMCoverSentence,
)
from app.cover.sources import CoverSource, cover_sources
from app.cover.template import (
    CLOSING,
    GREETING,
    THANKS,
    allowed_openings,
    is_safe_field,
    is_safe_name,
    opening_sentence,
    safe_name,
    sanitize_field,
)
from app.grounding.rephrase import split_sentences
from app.grounding.skills_vocab import SkillVocab
from app.llm.base import LLMError, LLMProvider, Message, Usage
from app.llm.pricing import telemetry_fields
from app.schemas.jd import JDAnalysis
from app.schemas.profile import MasterProfile
from app.schemas.tailored import TailoredResume
from app.tailor.edits import BulletEdit
from app.verify.verifier import Verdict, Verifier

COVER_MAX_TOKENS = 2000
MAX_BODY_PARAGRAPHS = 3
FALLBACK_SENTENCES = 3
FIRST_PERSON = re.compile(r"\b(?:I|[Mm]y)\b")
_MAX_REASONS = 10
_MAX_REASON_CHARS = 300
_INVISIBLE = re.compile(r"[\x00-\x1f\x7f-\x9f​-‏‪-‮⁠-⁩﻿]")


class CoverInvariantError(RuntimeError):
    """An assembled letter holds an unverified factual sentence - a bug, never a user error."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("cover letter failed the grounding check: " + "; ".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class CoverResult:
    letter: CoverLetter
    report: CoverReport
    run: RunRecord


def normalize_sentence(text: str) -> str:
    """Strip control / invisible characters, collapse whitespace, end with a period."""
    text = " ".join(_INVISIBLE.sub(" ", text).split())
    if text and text[-1] not in ".!?":
        text = text.rstrip(",;:-") + "."
    return text


def claim_text(text: str) -> str:
    """The text the verifier checks: the sentence without first-person pronouns."""
    return " ".join(FIRST_PERSON.sub(" ", text).split())


def verify_sentence(
    text: str, sources: list[CoverSource], verifier: Verifier, vocab: SkillVocab
) -> Verdict:
    """``text`` against EXACTLY ``sources`` in extractive (multi-source) mode."""
    texts = [t for s in sources for t in s.texts]
    return verifier.verify(claim_text(text), texts, vocab=vocab, mode="extractive")


def _clip(items: list[str]) -> list[str]:
    return [
        p if len(p) <= _MAX_REASON_CHARS else p[: _MAX_REASON_CHARS - 1] + "…"
        for p in items[:_MAX_REASONS]
    ]


def _gate(
    item: LLMCoverSentence,
    text: str,
    index: dict[str, CoverSource],
    seen: set[str],
    verifier: Verifier,
    vocab: SkillVocab,
) -> list[str]:
    """Why the model's sentence may not be used (empty = keep it)."""
    ids = list(dict.fromkeys(item.source_ids))
    if not ids:
        return ["no source ids: free text is never used"]
    unknown = [sid for sid in ids if sid not in index]
    if unknown:
        return [f"unknown source id '{sid}'" for sid in unknown]
    if not text:
        return ["empty sentence"]
    if len(text) > MAX_SENTENCE_CHARS:
        return [f"sentence longer than {MAX_SENTENCE_CHARS} characters"]
    if len(split_sentences(text)) != 1:
        return ["more than one sentence"]
    if text.casefold() in seen:
        return ["repeats an earlier sentence"]
    verdict = verify_sentence(text, [index[sid] for sid in ids], verifier, vocab)
    return [] if verdict.ok else verdict.problems


def _paragraphs(body: list[tuple[CoverSentence, bool]]) -> list[CoverParagraph]:
    groups: list[list[CoverSentence]] = []
    for sentence, new_paragraph in body:
        if not groups or (new_paragraph and len(groups) < MAX_BODY_PARAGRAPHS):
            groups.append([])
        groups[-1].append(sentence)
    return [CoverParagraph(sentences=g) for g in groups]


def _fallback_body(
    cited: list[str], sources: list[CoverSource], verifier: Verifier, vocab: SkillVocab
) -> list[tuple[CoverSentence, bool]]:
    """Source text of the top cited bullets (model citations first, then resume order)."""
    bullets = {s.id: s for s in sources if s.kind == "bullet"}
    order = [sid for sid in cited if sid in bullets] + list(bullets)
    body: list[tuple[CoverSentence, bool]] = []
    for sid in dict.fromkeys(order):
        if len(body) >= FALLBACK_SENTENCES:
            break
        text = normalize_sentence(bullets[sid].texts[0])
        if not text or len(text) > MAX_SENTENCE_CHARS:
            continue
        if not verify_sentence(text, [bullets[sid]], verifier, vocab).ok:
            continue  # cannot happen for verbatim text; never ship an unverified sentence
        body.append((CoverSentence(kind="factual", text=text, source_ids=[sid]), False))
    return body


def _call_llm(
    provider: LLMProvider, sources: list[CoverSource], analysis: JDAnalysis
) -> tuple[LLMCoverOutput, Usage, str]:
    boundary = new_boundary()
    message = build_user_message(sources, analysis, boundary)
    while message.count(boundary) != 4:  # keep the delimiter unguessable from the data
        boundary = new_boundary()
        message = build_user_message(sources, analysis, boundary)
    result = provider.complete_json(
        system=build_system_prompt(boundary),
        messages=[Message("user", message)],
        schema=LLMCoverOutput,
        max_tokens=COVER_MAX_TOKENS,
        temperature=0,
    )
    return result.parsed, result.usage, result.model


def check_letter(
    letter: CoverLetter,
    profile: MasterProfile,
    resume: TailoredResume,
    verifier: Verifier,
    vocab: SkillVocab | None = None,
    edits: Mapping[str, BulletEdit] | None = None,
) -> list[str]:
    """Grounding invariant: every factual sentence cites exportable sources and verifies
    against exactly them; every template sentence is one of the closed set."""
    vocab = vocab or SkillVocab.from_profile(profile)
    index = {s.id: s for s in cover_sources(profile, resume, edits)}
    # Independent of how the letter was built: the fields must pass the allowlist themselves
    # and the opening must be one of the fixed forms over them.
    allowed = allowed_openings(letter.job_title, letter.company) | {THANKS}
    problems: list[str] = []
    if letter.greeting != GREETING or letter.closing != CLOSING:
        problems.append("greeting or closing is not a template")
    if not is_safe_field(letter.job_title) or not is_safe_field(letter.company):
        problems.append("job title or company is not a plain title / name")
    if not is_safe_name(letter.signature) or not is_safe_name(letter.name):
        problems.append("signature is not a plain name")
    if letter.signature not in ("", safe_name(profile.basics.name)):
        problems.append("signature is not the profile name")
    for sentence in letter.sentences():
        if sentence.kind == "template":
            if sentence.text not in allowed:
                problems.append(f"unknown template sentence '{sentence.text[:80]}'")
            continue
        unknown = [sid for sid in sentence.source_ids if sid not in index]
        if unknown or not sentence.source_ids:
            problems.append(f"sentence cites unknown sources {unknown}")
            continue
        verdict = verify_sentence(
            sentence.text, [index[sid] for sid in sentence.source_ids], verifier, vocab
        )
        if not verdict.ok:
            problems.append(f"sentence '{sentence.text[:80]}' failed: {verdict.problems[:3]}")
    return problems


def generate_cover_letter(
    profile: MasterProfile,
    resume: TailoredResume,
    analysis: JDAnalysis,
    *,
    provider: LLMProvider,
    recorder: RunRecorder,
    verifier: Verifier | None = None,
    job_title: str | None = None,
    company: str | None = None,
    job_id: str | None = None,
    edits: Mapping[str, BulletEdit] | None = None,
) -> CoverResult:
    """Write a grounded cover letter for ``resume`` (its EXPORTABLE view) and ``analysis``.

    ``job_title`` / ``company`` default to the analysis; both are sanitised either way.
    Raises :class:`CoverInvariantError` only if the final grounding check fails (a bug).
    """
    started = time.perf_counter()
    verifier = verifier or Verifier()
    vocab = SkillVocab.from_profile(profile)
    sources = cover_sources(profile, resume, edits)
    index = {s.id: s for s in sources}
    title = sanitize_field(job_title if job_title is not None else analysis.title)
    company_name = sanitize_field(company if company is not None else analysis.company)
    name = safe_name(profile.basics.name)

    status: Literal["ok", "fallback"] = "ok"
    fallback_reason: str | None = None
    error: str | None = None
    usage: Usage | None = None
    model = provider.model
    proposed: list[LLMCoverSentence] = []
    try:
        if not sources:
            raise LLMError("no sources to cite")
        output, usage, model = _call_llm(provider, sources, analysis)
        proposed = list(output.sentences)
    except LLMError as exc:
        usage = exc.usage  # tokens spent on attempts that never validated
        status, fallback_reason, error = "fallback", "llm_error", type(exc).__name__

    body: list[tuple[CoverSentence, bool]] = []
    dropped: list[DroppedSentence] = []
    seen: set[str] = set()
    for i, item in enumerate(proposed):
        text = normalize_sentence(item.text)
        if len(body) >= MAX_BODY_SENTENCES:
            reasons = [f"more than {MAX_BODY_SENTENCES} sentences"]
        else:
            reasons = _gate(item, text, index, seen, verifier, vocab)
        if reasons:
            dropped.append(
                DroppedSentence(
                    index=i,
                    text=text[:MAX_SENTENCE_CHARS],
                    source_ids=[sid[:64] for sid in item.source_ids],
                    reasons=_clip(reasons),
                )
            )
            continue
        seen.add(text.casefold())
        ids = list(dict.fromkeys(item.source_ids))
        body.append((CoverSentence(kind="factual", text=text, source_ids=ids), item.new_paragraph))

    if len(body) < MIN_BODY_SENTENCES:
        if status == "ok":
            status, fallback_reason = "fallback", "too_few_verified_sentences"
        cited = [sid for item in proposed for sid in item.source_ids]
        body = _fallback_body(cited, sources, verifier, vocab)

    opening = CoverSentence(kind="template", text=opening_sentence(title, company_name))
    paragraphs = [CoverParagraph(sentences=[opening])]
    paragraphs += _paragraphs(body)
    paragraphs.append(CoverParagraph(sentences=[CoverSentence(kind="template", text=THANKS)]))
    letter = CoverLetter(
        job_title=title,
        company=company_name,
        name=name,
        greeting=GREETING,
        paragraphs=paragraphs,
        closing=CLOSING,
        signature=name,
    )
    report = CoverReport(
        status=status,
        fallback_reason=fallback_reason,
        method=verifier.method,
        proposed=len(proposed),
        verified=len(letter.factual()),
        dropped=dropped,
    )

    def record(run_status: str, run_error: str | None) -> RunRecord:
        run = RunRecord(
            kind="cover",
            prompt_version=COVER_PROMPT_VERSION,
            provider=provider.name,
            model=model,
            latency_ms=int((time.perf_counter() - started) * 1000),
            **telemetry_fields(model, usage),  # type: ignore[arg-type]
            status=run_status,  # type: ignore[arg-type]
            error=run_error,
            job_id=job_id,
            verifier_result=report.verifier_result(),
        )
        recorder.record(run)
        return run

    problems = check_letter(letter, profile, resume, verifier, vocab, edits)
    if problems:
        record("error", CoverInvariantError.__name__)
        raise CoverInvariantError(problems)
    return CoverResult(letter, report, record(status, error))
