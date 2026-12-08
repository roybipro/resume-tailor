"""Tailoring engine: retrieve -> select -> LLM (structured) -> assemble -> verify -> fit.

The LLM only returns :class:`LLMTailorOutput` (IDs, order, bullet text). The engine builds the
:class:`TailoredResume` itself - basics and entry display fields are copied from the profile,
``original_text`` comes from the source bullet - and gates every LLM choice:

* unknown, duplicate or non-candidate bullet IDs, and bullets cited under the wrong entry, are
  dropped (and reported);
* a summary citing an unknown source is not used;
* every rephrased bullet and the LLM summary then go through the verifier
  (:func:`app.verify.policy.apply_verification`: numbers, skills, closed-vocabulary rephrase,
  number relations / negation, entailment). Under the default ``revert`` policy a failing
  bullet is REVERTED to the original text with ``status="reverted"`` and flags, and a failing
  summary is replaced by the profile summary (or none); under ``flag`` the text is kept with
  ``status="flagged"`` for review and is never exported unless accepted
  (:func:`app.verify.policy.export_view`);
* section order and skills are deterministic (see :mod:`app.tailor.selection`); education and
  at least one experience entry are always kept, and so are coverage-reserved bullets (the
  only shown evidence for a JD requirement): if the model leaves one out it is restored with
  its original text;
* the page budget drops coverage-reserved content only as a last resort, reported as such.

After the page budget is applied, :func:`check_citations` must return no problem - this is an
invariant, so a violation raises :class:`TailorInvariantError` instead of returning a resume.
If the LLM fails (after the provider's retries), the deterministic selection is returned with
original text and the run is recorded with status ``fallback``.
"""

import time
from dataclasses import dataclass, field
from typing import Literal

from app.core.telemetry import RunRecord, RunRecorder
from app.grounding.skills_vocab import SkillVocab
from app.llm.base import LLMError, LLMProvider, Message, Usage
from app.llm.pricing import telemetry_fields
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
from app.tailor.retrieval import DenseReranker, Ranking, rank_profile
from app.tailor.selection import (
    SECTION_TITLES,
    SelectedEntry,
    Selection,
    build_entry,
    build_resume,
    profile_summary,
    select_content,
)
from app.verify.policy import (
    VerificationPolicy,
    VerificationReport,
    apply_verification,
    verify_bullet,
)
from app.verify.verifier import Verifier

TAILOR_MAX_TOKENS = 4000
RESERVED_DROP = "page budget: coverage-reserved evidence dropped as a last resort"
RESERVED_UNSELECTED = "not selected: coverage-reserved evidence did not fit the page budget"
_MAX_ENTRY_BULLETS = 20
_MAX_SUMMARY_FLAGS = 20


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
    flagged: list[str] = field(default_factory=list)
    dropped: list[DroppedItem] = field(default_factory=list)
    summary_source: SummarySource = "none"
    summary_flags: list[str] = field(default_factory=list)
    verification: VerificationReport | None = None
    """The verifier pass (run before the page budget, so it may cover dropped content)."""

    def counts(self) -> dict[str, int]:
        return {
            "unchanged": len(self.unchanged),
            "rephrased": len(self.rephrased),
            "reverted": len(self.reverted),
            "flagged": len(self.flagged),
            "dropped": len(self.dropped),
        }

    def verifier_result(self) -> dict[str, int | str]:
        """Counts for telemetry (``RunRecord.verifier_result``): final bullet statuses plus
        the verifier's own counts, entailment method and policy."""
        result: dict[str, int | str] = dict(self.counts())
        if self.verification is not None:
            result.update(self.verification.counts())
        return result

    def to_json(self, status: Literal["ok", "fallback"]) -> dict[str, object]:
        """JSON-safe form, stored with the tailored resume (``tailored_resumes.report``)."""
        return {
            "status": status,
            "unchanged": list(self.unchanged),
            "rephrased": list(self.rephrased),
            "reverted": list(self.reverted),
            "flagged": list(self.flagged),
            "dropped": [{"id": d.id, "kind": d.kind, "reason": d.reason} for d in self.dropped],
            "summary_source": self.summary_source,
            "summary_flags": list(self.summary_flags),
            "verification": (
                self.verification.model_dump(mode="json") if self.verification else None
            ),
        }


@dataclass(frozen=True)
class TailorResult:
    resume: TailoredResume
    report: TailorReport
    status: Literal["ok", "fallback"]
    run: RunRecord
    selection: Selection
    fit: FitResult


# --- Candidates and verification ----------------------------------------------------------


def _unchanged(source: Bullet) -> TailoredBullet:
    return TailoredBullet(source_bullet_id=source.id, text=source.text, original_text=source.text)


def _same_text(a: str, b: str) -> bool:
    return " ".join(a.split()) == " ".join(b.split())


def candidate_bullet(text: str, source: Bullet) -> TailoredBullet:
    """The LLM's text for ``source`` as an UNVERIFIED bullet: ``unchanged`` if it only differs
    in whitespace, else ``rephrased`` (the verifier then accepts, reverts or flags it)."""
    if _same_text(text, source.text):
        return _unchanged(source)
    return TailoredBullet(
        source_bullet_id=source.id, text=text, original_text=source.text, status="rephrased"
    )


def gate_bullet(
    text: str,
    source: Bullet,
    vocab: SkillVocab,
    verifier: Verifier | None = None,
    policy: VerificationPolicy = "revert",
) -> TailoredBullet:
    """One bullet through the verifier: accepted, reverted (with flags) or flagged."""
    bullet, _ = verify_bullet(
        candidate_bullet(text, source), source.text, verifier or Verifier(), vocab, policy
    )
    return bullet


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


def candidate_summary(
    choice: LLMSummaryChoice | None, profile: MasterProfile
) -> tuple[TailoredSummary | None, list[str]]:
    """The LLM summary as an UNVERIFIED candidate, or ``None`` if it cites an unknown source.

    The profile summary verbatim is ``unchanged``; anything else is ``rephrased`` until the
    verifier checks that it is extractive and grounded.
    """
    if choice is None:
        return None, []
    if _summary_sources(choice.source_ids, profile) is None:
        return None, ["summary cites an unknown source; not used"]
    same = bool(profile.summary) and _same_text(choice.text, profile.summary or "")
    status: Literal["unchanged", "rephrased"] = "unchanged" if same else "rephrased"
    return TailoredSummary(text=choice.text, source_ids=list(choice.source_ids), status=status), []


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

    def reserved_of(chosen: SelectedEntry) -> tuple[str, ...]:
        return tuple(b for b in chosen.bullet_ids if b in selection.reserved)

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
                        kept.append(candidate_bullet(bullet_choice.text, bullets[bid]))
                if not kept and found[1].bullet_ids:
                    kept = restore(eid, found[1].bullet_ids)  # never show a bare entry
                kept += restore(eid, reserved_of(found[1]))  # coverage evidence stays
                out.append(build_entry(entries[eid][1], found[1].skills, kept))
            # Structural floor: education is always kept; keep one experience entry. Entries
            # holding coverage-reserved bullets are kept too (with those bullets).
            missing = [e for e in selected.entries if e.entry_id not in used_entries]
            floor = missing if kind == "education" else missing[:1]
            if not (kind == "education" or (kind == "experience" and not out)):
                floor = []
            restored = floor + [e for e in missing if e not in floor and reserved_of(e)]
            for e in restored:
                used_entries.add(e.entry_id)
                source = entries[e.entry_id][1]
                wanted = e.bullet_ids if e in floor else reserved_of(e)
                out.append(build_entry(source, e.skills, restore(e.entry_id, wanted)))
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
    by_status: dict[str, list[str]] = {
        "unchanged": [],
        "rephrased": [],
        "reverted": [],
        "flagged": [],
    }
    for _, _, bullet in resume.iter_bullets():
        by_status.setdefault(bullet.status, []).append(bullet.source_bullet_id)
    return TailorReport(
        unchanged=by_status["unchanged"],
        rephrased=by_status["rephrased"],
        reverted=by_status["reverted"],
        flagged=by_status["flagged"],
        dropped=dropped,
        **extra,  # type: ignore[arg-type]
    )


def _call_llm(
    provider: LLMProvider, profile: MasterProfile, selection: Selection, analysis: JDAnalysis
) -> tuple[LLMTailorOutput, Usage, str]:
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
    return result.parsed, result.usage, result.model


def _unselected(profile: MasterProfile, selection: Selection) -> list[DroppedItem]:
    """Entries and bullets the relevance/page-budget selection left out, for the report.

    Coverage-reserved content the page budget still had to drop is reported as such.
    """
    out: list[DroppedItem] = []
    reason = "not selected: lower relevance within the page budget"
    forced = set(selection.reserved_dropped)
    selected = {e.entry_id: e for s in selection.sections for e in s.entries}

    def why(item_id: str) -> str:
        return RESERVED_UNSELECTED if item_id in forced else reason

    for _, entry in profile.iter_entries():
        chosen = selected.get(entry.id)
        if chosen is None:
            out.append(DroppedItem(entry.id, "entry", why(entry.id)))
            continue
        kept = set(chosen.bullet_ids)
        for bullet in getattr(entry, "bullets", ()):
            if bullet.id not in kept:
                out.append(DroppedItem(bullet.id, "bullet", why(bullet.id)))
    return out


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
    verifier: Verifier | None = None,
    policy: VerificationPolicy = "revert",
) -> TailorResult:
    """Tailor ``profile`` to ``analysis``. Always returns a grounded resume (see module doc).

    ``verifier`` defaults to the deterministic one (lexical entailment); ``policy`` decides
    whether failing text is reverted (default) or flagged for review.
    Raises :class:`TailorInvariantError` only if the final citation check fails (a bug).
    """
    started = time.perf_counter()
    vocab = SkillVocab.from_profile(profile)
    ranking: Ranking = rank_profile(profile, analysis, vocab=vocab, reranker=reranker)
    selection = select_content(profile, analysis, ranking, budget, vocab=vocab)

    status: Literal["ok", "fallback"] = "ok"
    error: str | None = None
    usage: Usage | None = None
    model = provider.model
    dropped: list[DroppedItem] = []
    summary_flags: list[str] = []
    try:
        output, usage, model = _call_llm(provider, profile, selection, analysis)
    except LLMError as exc:
        usage = exc.usage  # tokens spent on attempts that never validated
        status, error = "fallback", type(exc).__name__
        draft = build_resume(
            profile, selection, profile_version_id=profile_version_id, job_id=job_id
        )
        summary_source: SummarySource = "profile" if draft.summary is not None else "none"
    else:
        sections, dropped = assemble(profile, selection, output, vocab)
        summary, summary_flags = candidate_summary(output.summary, profile)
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

    draft, verification = apply_verification(
        draft, profile, verifier or Verifier(), policy, vocab=vocab
    )
    for item in verification.items:
        if item.kind != "summary":
            continue
        if item.outcome == "reverted":
            summary_flags += [f"summary not used: {p}" for p in item.problems]
            summary_source = "profile" if draft.summary is not None else "none"
        else:
            summary_flags += [f"summary flagged: {p}" for p in item.problems]

    dropped = _unselected(profile, selection) + dropped
    fit = budget.fit(
        draft, page_counter, relevance=ranking.relevance(), protected=selection.reserved
    )
    resume = fit.resume
    dropped += [
        DroppedItem(step.id, step.kind, RESERVED_DROP if step.protected else "page budget")
        for step in fit.dropped
    ]
    if resume.summary is None and summary_source != "none":
        summary_source = "none"
    report = _report(
        resume,
        dropped,
        summary_source=summary_source,
        summary_flags=summary_flags[:_MAX_SUMMARY_FLAGS],
        verification=verification,
    )

    def record(run_status: str, run_error: str | None) -> RunRecord:
        run = RunRecord(
            kind="tailor",
            prompt_version=TAILOR_PROMPT_VERSION,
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

    problems = check_citations(resume, profile, vocab)
    if problems:
        record("error", TailorInvariantError.__name__)
        raise TailorInvariantError(problems)
    run = record(status, error)
    return TailorResult(resume, report, status, run, selection, fit)
