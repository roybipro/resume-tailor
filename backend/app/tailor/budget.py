"""Page budget: estimate how many lines a tailored resume needs and trim it to fit.

The estimate models a single-column resume on US Letter or A4 (whichever is shorter, i.e.
Letter) with ~0.5in margins and an 11pt body font: about 95 characters per line and 52 lines
per page, plus fixed overheads for the header, section headings and entry headers. It is
deliberately a little pessimistic.

When a real page counter is available (the PDF renderer renders the resume and counts pages),
:meth:`PageBudget.fit` uses it instead and the estimate is not consulted.

Trimming removes the least relevant content first, one unit at a time:

* a bullet, unless it is its entry's last bullet (education bullets may always go);
* a whole experience/project/publication entry once it has at most one bullet left - but the
  last experience entry is never dropped, and education and skills entries are always kept;
* then the summary (protected units below go after it).

Ties drop the unit that appears later in the resume first. ``protected`` IDs (bullets and
entries reserved as the only shown evidence for a JD requirement, see
:mod:`app.tailor.selection`) are dropped only after every unprotected unit, still least
relevant first; such drops are flagged on the :class:`DropStep` (``protected=True``).
"""

import logging
import math
from collections.abc import Callable, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from typing import Literal

from app.schemas.tailored import TailoredEntry, TailoredResume, TailoredSection

log = logging.getLogger(__name__)

PageCounter = Callable[[TailoredResume], int]
"""Renders the resume and returns its page count (>= 1). Supplied by the PDF renderer."""

PageCount = Literal[1, 2]

CHARS_PER_LINE = 95
"""Body characters per line: 7.5in measure at 11pt (~5.5pt average glyph width)."""
BULLET_CHARS_PER_LINE = 90
"""Bullet text is indented, so slightly fewer characters fit."""
LINES_PER_PAGE = 52
"""Body lines per page: 10in of text height at ~13.2pt leading, rounded down for spacing."""
HEADER_LINES = 3.0
"""Name (larger font, ~2 lines) and the contact line."""
SECTION_HEADING_LINES = 1.8
"""Heading, rule and the gap before the section."""
ENTRY_HEADER_LINES = 1.0
"""Title + dates line."""
ENTRY_SUBTITLE_LINES = 1.0
"""Second header line (job title / role / degree / venue), when present."""
ENTRY_GAP_LINES = 0.4
SUMMARY_GAP_LINES = 0.5


def wrapped_lines(text: str, chars_per_line: int = CHARS_PER_LINE) -> int:
    """Lines ``text`` occupies when wrapped at ``chars_per_line`` (at least 1)."""
    return max(1, math.ceil(len(text) / chars_per_line))


def _contact_text(resume: TailoredResume) -> str:
    basics = resume.basics
    parts = [basics.email or "", basics.phone or "", basics.location or ""]
    parts += [link.url for link in basics.links]
    return " | ".join(p for p in parts if p)


def _entry_lines(kind: str, entry: TailoredEntry) -> float:
    lines = ENTRY_HEADER_LINES + ENTRY_GAP_LINES
    if kind == "skills":
        label = f"{entry.title}: " if entry.title else ""
        return wrapped_lines(label + ", ".join(entry.skills)) + 0.2
    if entry.subtitle or entry.location:
        lines += ENTRY_SUBTITLE_LINES
    if entry.details:
        lines += wrapped_lines(entry.details) if kind == "publications" else 0
    if kind == "projects" and entry.skills:
        lines += wrapped_lines(", ".join(entry.skills))
    lines += sum(wrapped_lines(b.text, BULLET_CHARS_PER_LINE) for b in entry.bullets)
    return lines


def estimate_lines(resume: TailoredResume) -> float:
    """Estimated body lines needed to typeset ``resume`` (see module docstring)."""
    lines = HEADER_LINES
    contact = _contact_text(resume)
    if contact:
        lines += wrapped_lines(contact) - 1  # the first contact line is in HEADER_LINES
    if resume.summary is not None:
        lines += wrapped_lines(resume.summary.text) + SUMMARY_GAP_LINES
    for section in resume.sections:
        if not section.entries:
            continue
        lines += SECTION_HEADING_LINES
        lines += sum(_entry_lines(section.kind, e) for e in section.entries)
    return round(lines, 6)


def estimate_pages(resume: TailoredResume) -> int:
    return max(1, math.ceil(estimate_lines(resume) / LINES_PER_PAGE))


DropKind = Literal["bullet", "entry", "summary"]


@dataclass(frozen=True)
class DropStep:
    kind: DropKind
    id: str
    """Bullet ID, entry ID, or ``"summary"``."""
    section: str = ""
    protected: bool = False
    """The unit was protected (coverage-reserved): dropped only as a last resort."""


@dataclass(frozen=True)
class FitResult:
    resume: TailoredResume
    dropped: list[DropStep] = field(default_factory=list)
    fits: bool = True
    estimated_lines: float = 0.0
    pages: int | None = None
    """Page count from the real page counter, when one was used."""


_DROPPABLE_ENTRY_KINDS = frozenset({"experience", "projects", "publications"})


def _drop_sequence(
    resume: TailoredResume,
    relevance: Mapping[str, float],
    protected: AbstractSet[str] = frozenset(),
) -> list[DropStep]:
    """The greedy order in which content would be removed: unprotected units first, then
    protected ones; least relevant first within each group."""
    # Working model: section kind -> list of (entry id, [bullet ids]).
    sections: list[tuple[str, list[tuple[str, list[str]]]]] = [
        (s.kind, [(e.source_entry_id, [b.source_bullet_id for b in e.bullets]) for e in s.entries])
        for s in resume.sections
    ]
    steps: list[DropStep] = []
    while True:
        best: tuple[bool, float, int, DropStep] | None = None
        position = 0
        for kind, entries in sections:
            n_entries = len(entries)
            for entry_id, bullets in entries:
                position += 1
                entry_droppable = (
                    kind in _DROPPABLE_ENTRY_KINDS
                    and len(bullets) <= 1
                    and not (kind == "experience" and n_entries <= 1)
                )
                if entry_droppable:
                    guarded = entry_id in protected
                    cand = (
                        guarded,
                        relevance.get(entry_id, 0.0),
                        -position,
                        DropStep("entry", entry_id, kind, guarded),
                    )
                    if best is None or cand[:3] < best[:3]:
                        best = cand
                for bullet_id in bullets:
                    position += 1
                    if len(bullets) > 1 or kind == "education":
                        guarded = bullet_id in protected
                        cand = (
                            guarded,
                            relevance.get(bullet_id, 0.0),
                            -position,
                            DropStep("bullet", bullet_id, kind, guarded),
                        )
                        if best is None or cand[:3] < best[:3]:
                            best = cand
        if best is None:
            break
        step = best[3]
        steps.append(step)
        for kind, entries in sections:
            if kind != step.section:
                continue
            if step.kind == "entry":
                entries[:] = [e for e in entries if e[0] != step.id]
            else:
                for _, bullets in entries:
                    if step.id in bullets:
                        bullets.remove(step.id)
    if resume.summary is not None:  # the summary goes before any protected unit
        first_protected = next((i for i, s in enumerate(steps) if s.protected), len(steps))
        steps.insert(first_protected, DropStep("summary", "summary"))
    return steps


def apply_drops(resume: TailoredResume, steps: list[DropStep]) -> TailoredResume:
    """A copy of ``resume`` without the dropped content (empty sections are removed)."""
    bullet_ids = {s.id for s in steps if s.kind == "bullet"}
    entry_ids = {s.id for s in steps if s.kind == "entry"}
    drop_summary = any(s.kind == "summary" for s in steps)
    sections: list[TailoredSection] = []
    for section in resume.sections:
        entries = [
            e.model_copy(
                update={"bullets": [b for b in e.bullets if b.source_bullet_id not in bullet_ids]}
            )
            for e in section.entries
            if e.source_entry_id not in entry_ids
        ]
        if entries:
            sections.append(section.model_copy(update={"entries": entries}))
    return resume.model_copy(
        update={"sections": sections, "summary": None if drop_summary else resume.summary}
    )


@dataclass(frozen=True)
class PageBudget:
    """How many pages the tailored resume may use (1 by default, 2 for research CVs)."""

    max_pages: PageCount = 1

    def __post_init__(self) -> None:
        if self.max_pages not in (1, 2):
            raise ValueError("max_pages must be 1 or 2")

    @property
    def max_lines(self) -> float:
        return float(self.max_pages * LINES_PER_PAGE)

    def fits_estimate(self, resume: TailoredResume, slack: float = 1.0) -> bool:
        return estimate_lines(resume) <= self.max_lines * slack

    def fit(
        self,
        resume: TailoredResume,
        page_counter: PageCounter | None = None,
        *,
        relevance: Mapping[str, float] | None = None,
        slack: float = 1.0,
        protected: AbstractSet[str] = frozenset(),
    ) -> FitResult:
        """Drop the least relevant content until ``resume`` fits.

        With ``page_counter`` the real page count decides (binary search over the drop
        sequence, so only O(log n) renders; assumes removing content never adds pages).
        Without it the line estimate decides, scaled by ``slack`` (``1.2`` = allow 20% over,
        used to hand the LLM a few spare candidates). ``relevance`` maps bullet and entry IDs
        to scores; unknown IDs count as 0, so without it content is dropped bottom-up.
        ``protected`` bullet/entry IDs are dropped only after all other content.
        """
        relevance = relevance or {}
        steps = _drop_sequence(resume, relevance, protected)

        if page_counter is None:
            applied: list[DropStep] = []
            current = resume
            for step in [None, *steps]:
                if step is not None:
                    applied.append(step)
                    current = apply_drops(resume, applied)
                if self.fits_estimate(current, slack):
                    return FitResult(current, applied, True, estimate_lines(current))
            return FitResult(current, applied, False, estimate_lines(current))

        try:
            return self._fit_with_counter(resume, steps, page_counter)
        except Exception as exc:
            # Imported lazily: the renderer is optional and must not be a hard dependency here.
            from app.render.typst import RenderBusyError, RenderError

            if not isinstance(exc, RenderError | RenderBusyError):
                raise
            log.warning(
                "page counter failed (%s); falling back to the line estimate", type(exc).__name__
            )
            return self.fit(resume, None, relevance=relevance, slack=slack, protected=protected)

    def _fit_with_counter(
        self, resume: TailoredResume, steps: list[DropStep], page_counter: PageCounter
    ) -> FitResult:
        def pages_after(k: int) -> tuple[TailoredResume, int]:
            candidate = apply_drops(resume, steps[:k])
            return candidate, page_counter(candidate)

        full, pages = pages_after(0)
        if pages <= self.max_pages:
            return FitResult(full, [], True, estimate_lines(full), pages)
        low, high = 1, len(steps)  # invariant: k = low - 1 does not fit
        best: tuple[TailoredResume, int, int] | None = None
        while low <= high:
            mid = (low + high) // 2
            candidate, count = pages_after(mid)
            if count <= self.max_pages:
                best = (candidate, count, mid)
                high = mid - 1
            else:
                low = mid + 1
        if best is None:
            last, count = pages_after(len(steps))
            return FitResult(last, list(steps), False, estimate_lines(last), count)
        candidate, count, k = best
        return FitResult(candidate, steps[:k], True, estimate_lines(candidate), count)
