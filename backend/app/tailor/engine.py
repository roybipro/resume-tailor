"""Tailoring engine: retrieve -> select -> LLM (structured) -> assemble -> grounding gate -> fit.

The LLM only returns :class:`LLMTailorOutput` (IDs, order, bullet text). The engine builds the
:class:`TailoredResume` itself - basics and entry display fields are copied from the profile,
``original_text`` comes from the source bullet - and gates every LLM choice:

* unknown, duplicate or non-candidate bullet IDs, and bullets cited under the wrong entry, are
  dropped (and reported);
* a rephrased bullet that fails :func:`check_text_grounded` against its own source (a number or
  skill not in the source), loses one of the source's numbers, introduces a capitalised name
  the source never uses, or rewrites too much of the wording (see :func:`rephrase_problems`)
  is REVERTED to the original text with ``status="reverted"`` and flags;
* the LLM summary is kept only if all its sources exist and it is grounded in them; otherwise
  the profile summary is used (or no summary);
* section order and skills are deterministic (see :mod:`app.tailor.selection`); education and
  at least one experience entry are always kept.

After the page budget is applied, :func:`check_citations` must return no problem - this is an
invariant, so a violation raises :class:`TailorInvariantError` instead of returning a resume.
If the LLM fails (after the provider's retries), the deterministic selection is returned with
original text and the run is recorded with status ``fallback``.
"""

import re
import time
from dataclasses import dataclass, field
from typing import Literal

from app.core.telemetry import RunRecord, RunRecorder
from app.grounding.check import check_text_grounded
from app.grounding.facts import unsupported_numbers
from app.grounding.skills_vocab import SkillVocab
from app.llm.base import LLMError, LLMProvider, Message
from app.schemas.common import PROFILE_SUMMARY_ID
from app.schemas.jd import JDAnalysis
from app.schemas.profile import Bullet, MasterProfile
from app.schemas.tailored import (
    LLMSummaryChoice,
    LLMTailorOutput,
    TailoredBullet,
    TailoredEntry,
    TailoredResume,
    TailoredSection,
    TailoredSummary,
    check_citations,
    entry_source_texts,
)
from app.tailor.budget import FitResult, PageBudget, PageCounter
from app.tailor.prompts import (
    TAILOR_PROMPT_VERSION,
    build_system_prompt,
    build_user_message,
    new_boundary,
)
from app.tailor.retrieval import DenseReranker, Ranking, rank_profile, tokenize
from app.tailor.selection import (
    SECTION_TITLES,
    Selection,
    build_entry,
    build_resume,
    profile_summary,
    select_content,
)

TAILOR_MAX_TOKENS = 4000
_MAX_FLAGS = 20
_MAX_FLAG_LEN = 300
_MAX_ENTRY_BULLETS = 20


class TailorInvariantError(RuntimeError):
    """The assembled resume failed ``check_citations`` - a bug, never a user error."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("tailored resume failed the citation check: " + "; ".join(problems))
        self.problems = problems


DropKind = Literal["bullet", "entry", "summary"]
SummarySource = Literal["llm", "profile", "none"]


@dataclass(frozen=True)
class DroppedItem:
    id: str
    kind: DropKind
    reason: str


@dataclass(frozen=True)
class TailorReport:
    unchanged: list[str] = field(default_factory=list)
    rephrased: list[str] = field(default_factory=list)
    reverted: list[str] = field(default_factory=list)
    dropped: list[DroppedItem] = field(default_factory=list)
    summary_source: SummarySource = "none"
    summary_flags: list[str] = field(default_factory=list)

    def counts(self) -> dict[str, int]:
        return {
            "unchanged": len(self.unchanged),
            "rephrased": len(self.rephrased),
            "reverted": len(self.reverted),
            "dropped": len(self.dropped),
        }


@dataclass(frozen=True)
class TailorResult:
    resume: TailoredResume
    report: TailorReport
    status: Literal["ok", "fallback"]
    run: RunRecord
    selection: Selection
    fit: FitResult


# --- Grounding gate -----------------------------------------------------------------------


def _flag(text: str) -> str:
    return text if len(text) <= _MAX_FLAG_LEN else text[: _MAX_FLAG_LEN - 1] + "…"


def _unchanged(source: Bullet) -> TailoredBullet:
    return TailoredBullet(source_bullet_id=source.id, text=source.text, original_text=source.text)


MAX_NEW_TERMS = 3
"""A light rephrase may introduce at most this many content terms not in the source..."""
MAX_NEW_TERM_SHARE = 0.34
"""...or this share of the source's distinct terms, whichever is larger."""

_WORD = re.compile(r"[A-Za-z][A-Za-z0-9&.+#'-]*")


def _new_names(text: str, source: str) -> list[str]:
    """Capitalised, non-initial words of ``text`` that the source never uses (any case).

    These are likely names (employers, products, places); a light rephrase has no reason to
    introduce one, so they are treated as invented facts.
    """
    known = {w.casefold() for w in _WORD.findall(source)}
    names: list[str] = []
    for i, word in enumerate(_WORD.findall(text)):
        clean = word.rstrip(".'-")
        if i == 0 or not clean[:1].isupper() or clean.casefold() in known:
            continue
        if clean not in names:
            names.append(clean)
    return names


def rephrase_problems(text: str, source: Bullet, vocab: SkillVocab) -> list[str]:
    """Why ``text`` is not an acceptable light rephrase of ``source`` (empty = acceptable).

    * every number and skill must be grounded in the source (``check_text_grounded``);
    * every number of the source must be kept;
    * no new capitalised name, and only a few new content words (light rephrasing only).
    """
    problems = check_text_grounded(text, [source.text], vocab)
    problems += [
        f"number '{token}' from the source is missing"
        for token in unsupported_numbers(source.text, [text], vocab)
    ]
    problems += [f"name '{name}' is not in the source" for name in _new_names(text, source.text)]
    source_terms = set(tokenize(source.text))
    new_terms = sorted(set(tokenize(text)) - source_terms)
    if len(new_terms) > max(MAX_NEW_TERMS, int(MAX_NEW_TERM_SHARE * len(source_terms))):
        problems.append(f"rephrase adds too much new wording ({len(new_terms)} new terms)")
    return problems


def gate_bullet(text: str, source: Bullet, vocab: SkillVocab) -> TailoredBullet:
    """Accept a grounded light rephrase, or revert to the source text with flags."""
    if " ".join(text.split()) == " ".join(source.text.split()):
        return _unchanged(source)
    problems = rephrase_problems(text, source, vocab)
    if problems:
        return TailoredBullet(
            source_bullet_id=source.id,
            text=source.text,
            original_text=source.text,
            status="reverted",
            flags=[_flag(f"reverted: {p}") for p in problems[:_MAX_FLAGS]],
        )
    return TailoredBullet(
        source_bullet_id=source.id, text=text, original_text=source.text, status="rephrased"
    )


def _summary_sources(source_ids: list[str], profile: MasterProfile) -> list[str] | None:
    """Texts behind ``source_ids``, or ``None`` if any ID is unknown."""
    bullets = profile.bullet_index()
    entries = profile.entry_index()
    texts: list[str] = []
    for sid in source_ids:
        if sid == PROFILE_SUMMARY_ID and profile.summary:
            texts.append(profile.summary)
        elif sid in bullets:
            texts.append(bullets[sid].text)
        elif sid in entries:
            texts.extend(entry_source_texts(entries[sid][1]))
        else:
            return None
    return texts


def gate_summary(
    choice: LLMSummaryChoice | None, profile: MasterProfile, vocab: SkillVocab
) -> tuple[TailoredSummary | None, list[str]]:
    """The LLM summary if every source exists and it is grounded in them, else ``None``."""
    if choice is None:
        return None, []
    sources = _summary_sources(choice.source_ids, profile)
    if sources is None:
        return None, ["summary cites an unknown source; not used"]
    problems = check_text_grounded(choice.text, sources, vocab)
    if problems:
        return None, [_flag(f"summary not used: {p}") for p in problems[:_MAX_FLAGS]]
    return TailoredSummary(text=choice.text, source_ids=list(choice.source_ids)), []


# --- Assembly -----------------------------------------------------------------------------


def assemble(
    profile: MasterProfile,
    selection: Selection,
    output: LLMTailorOutput,
    vocab: SkillVocab,
) -> tuple[list[TailoredSection], list[DroppedItem]]:
    """Build sections from the LLM's choices, keeping only valid, candidate citations."""
    bullets = profile.bullet_index()
    owners = profile.bullet_owner_index()
    entries = profile.entry_index()
    llm_sections = {s.kind: s for s in output.sections}
    used_entries: set[str] = set()
    used_bullets: set[str] = set()
    dropped: list[DroppedItem] = []

    def restore(entry_id: str, bullet_ids: tuple[str, ...]) -> list[TailoredBullet]:
        fresh = [bid for bid in bullet_ids if bid not in used_bullets]
        used_bullets.update(fresh)
        return [_unchanged(bullets[bid]) for bid in fresh]

    sections: list[TailoredSection] = []
    for selected in selection.sections:
        kind = selected.kind
        out: list[TailoredEntry] = []
        if kind == "skills":  # deterministic: JD-matched profile skills first
            out = [build_entry(entries[e.entry_id][1], e.skills, []) for e in selected.entries]
            used_entries.update(e.entry_id for e in selected.entries)
        else:
            llm_section = llm_sections.get(kind)
            for choice in llm_section.entries if llm_section else []:
                eid = choice.source_entry_id
                found = selection.entry(eid)
                if found is None or found[0] != kind or eid in used_entries:
                    reason = (
                        "unknown entry id"
                        if eid not in entries
                        else "entry used more than once"
                        if eid in used_entries
                        else "entry not among the candidates for this section"
                    )
                    dropped.append(DroppedItem(eid, "entry", reason))
                    dropped.extend(
                        DroppedItem(b.source_bullet_id, "bullet", "cited under a rejected entry")
                        for b in choice.bullets
                    )
                    continue
                candidate_ids = set(found[1].bullet_ids)
                used_entries.add(eid)
                kept: list[TailoredBullet] = []
                for bullet_choice in choice.bullets:
                    bid = bullet_choice.source_bullet_id
                    if bid not in bullets:
                        dropped.append(DroppedItem(bid, "bullet", "unknown bullet id"))
                    elif bid in used_bullets:
                        dropped.append(DroppedItem(bid, "bullet", "bullet used more than once"))
                    elif owners[bid] != eid:
                        dropped.append(
                            DroppedItem(bid, "bullet", "bullet cited under the wrong entry")
                        )
                    elif bid not in candidate_ids:
                        reason = "bullet not among the candidates"
                        dropped.append(DroppedItem(bid, "bullet", reason))
                    elif len(kept) >= _MAX_ENTRY_BULLETS:
                        dropped.append(DroppedItem(bid, "bullet", "too many bullets in entry"))
                    else:
                        used_bullets.add(bid)
                        kept.append(gate_bullet(bullet_choice.text, bullets[bid], vocab))
                if not kept and found[1].bullet_ids:
                    kept = restore(eid, found[1].bullet_ids)  # never show a bare entry
                out.append(build_entry(entries[eid][1], found[1].skills, kept))
            # Structural floor: education is always kept; keep one experience entry.
            missing = [e for e in selected.entries if e.entry_id not in used_entries]
            restored = missing if kind == "education" else missing[:1]
            if kind == "education" or (kind == "experience" and not out):
                for e in restored:
                    used_entries.add(e.entry_id)
                    source = entries[e.entry_id][1]
                    out.append(build_entry(source, e.skills, restore(e.entry_id, e.bullet_ids)))
            else:
                restored = []
            dropped.extend(
                DroppedItem(e.entry_id, "entry", "not selected by the model")
                for e in missing
                if e not in restored
            )
        if out:
            sections.append(TailoredSection(kind=kind, title=SECTION_TITLES[kind], entries=out))

    for kind, llm_section in llm_sections.items():
        if selection.section(kind) is None:
            for choice in llm_section.entries:
                dropped.append(DroppedItem(choice.source_entry_id, "entry", "section not selected"))
    return sections, dropped


# --- Engine -------------------------------------------------------------------------------


def _report(resume: TailoredResume, dropped: list[DroppedItem], **extra: object) -> TailorReport:
    by_status: dict[str, list[str]] = {"unchanged": [], "rephrased": [], "reverted": []}
    for _, _, bullet in resume.iter_bullets():
        by_status.setdefault(bullet.status, []).append(bullet.source_bullet_id)
    return TailorReport(
        unchanged=by_status["unchanged"],
        rephrased=by_status["rephrased"],
        reverted=by_status["reverted"],
        dropped=dropped,
        **extra,  # type: ignore[arg-type]
    )


def _call_llm(
    provider: LLMProvider, profile: MasterProfile, selection: Selection, analysis: JDAnalysis
) -> tuple[LLMTailorOutput, int, int, str]:
    boundary = new_boundary()
    message = build_user_message(profile, selection, analysis, boundary)
    while message.count(boundary) != 4:  # keep the delimiter unguessable from the data
        boundary = new_boundary()
        message = build_user_message(profile, selection, analysis, boundary)
    result = provider.complete_json(
        system=build_system_prompt(boundary),
        messages=[Message("user", message)],
        schema=LLMTailorOutput,
        max_tokens=TAILOR_MAX_TOKENS,
        temperature=0,
    )
    return result.parsed, result.usage.input_tokens, result.usage.output_tokens, result.model


def tailor_resume(
    profile: MasterProfile,
    analysis: JDAnalysis,
    *,
    provider: LLMProvider,
    recorder: RunRecorder,
    budget: PageBudget,
    profile_version_id: str | None,
    job_id: str | None,
    page_counter: PageCounter | None = None,
    reranker: DenseReranker | None = None,
) -> TailorResult:
    """Tailor ``profile`` to ``analysis``. Always returns a grounded resume (see module doc).

    Raises :class:`TailorInvariantError` only if the final citation check fails (a bug).
    """
    started = time.perf_counter()
    vocab = SkillVocab.from_profile(profile)
    ranking: Ranking = rank_profile(profile, analysis, vocab=vocab, reranker=reranker)
    selection = select_content(profile, analysis, ranking, budget, vocab=vocab)

    status: Literal["ok", "fallback"] = "ok"
    error: str | None = None
    in_tokens = out_tokens = 0
    model = provider.model
    dropped: list[DroppedItem] = []
    summary_flags: list[str] = []
    try:
        output, in_tokens, out_tokens, model = _call_llm(provider, profile, selection, analysis)
    except LLMError as exc:
        status, error = "fallback", type(exc).__name__
        draft = build_resume(
            profile, selection, profile_version_id=profile_version_id, job_id=job_id
        )
        summary_source: SummarySource = "profile" if draft.summary is not None else "none"
    else:
        sections, dropped = assemble(profile, selection, output, vocab)
        summary, summary_flags = gate_summary(output.summary, profile, vocab)
        summary_source = "llm"
        if summary is None:
            summary = profile_summary(profile) if selection.include_summary else None
            summary_source = "profile" if summary is not None else "none"
        draft = TailoredResume(
            profile_version_id=profile_version_id,
            job_id=job_id,
            basics=profile.basics.model_copy(deep=True),
            summary=summary,
            sections=sections,
        )

    fit = budget.fit(draft, page_counter, relevance=ranking.relevance())
    resume = fit.resume
    dropped += [DroppedItem(step.id, step.kind, "page budget") for step in fit.dropped]
    if resume.summary is None and summary_source != "none":
        summary_source = "none"
    report = _report(resume, dropped, summary_source=summary_source, summary_flags=summary_flags)

    def record(run_status: str, run_error: str | None) -> RunRecord:
        run = RunRecord(
            kind="tailor",
            prompt_version=TAILOR_PROMPT_VERSION,
            provider=provider.name,
            model=model,
            latency_ms=int((time.perf_counter() - started) * 1000),
            input_tokens=in_tokens,
            output_tokens=out_tokens,
            status=run_status,  # type: ignore[arg-type]
            error=run_error,
            job_id=job_id,
            verifier_result=report.counts(),
        )
        recorder.record(run)
        return run

    problems = check_citations(resume, profile, vocab)
    if problems:
        record("error", TailorInvariantError.__name__)
        raise TailorInvariantError(problems)
    run = record(status, error)
    return TailorResult(resume, report, status, run, selection, fit)
