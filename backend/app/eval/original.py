"""The evaluation's "original resume": a fixed, generic one-page subset of the master profile.

The PRD metric compares a tailored resume with the user's *original* resume. In the synthetic
eval that original is derived from the master profile (each persona profile in
``eval/profiles/``, and ``profile_large.json`` for the previous single-profile comparison) by
rules that do not look at any job description, the way a candidate keeps one generic one-page
resume. Two steps, both JD-agnostic, deterministic and the same for every profile:

1. Fixed counts (:func:`fixed_count_original`, chosen once for ``profile_large.json``):

   * no summary (common on a student one-pager, and the page budget needs the room; a summary
     is not coverage evidence, so this choice does not move the metric);
   * the ``ORIGINAL_EXPERIENCE`` most recent experience entries (reverse-chronological by end
     date, ongoing first), each with its first ``ORIGINAL_EXPERIENCE_BULLETS`` bullets in the
     profile's own order (the candidate's own priority);
   * the ``ORIGINAL_PROJECTS`` most recent projects, first ``ORIGINAL_PROJECT_BULLETS`` bullets;
   * every skill group;
   * every education entry with its first ``ORIGINAL_EDUCATION_BULLETS`` bullet(s);
   * every publication.

2. Fit to one page (:func:`generic_one_page`), added after the first persona run showed the
   fixed counts overflowing one page on the longer persona profiles. A resume the candidate
   sends is one page, so the trims are what a person cuts first, in this order:

   a. listed skills capped at ``MAX_SKILL_ITEMS`` in profile order (the same cap the tailored
      resume gets; groups left empty are dropped);
   b. publications beyond the ``ORIGINAL_MAX_PUBLICATIONS`` most recent (by year; ties keep
      profile order);
   c. while the default (``classic``) template renders more than one page: drop the last
      bullet (the candidate's lowest priority) of the oldest entry that still has more than
      one, projects before experience (side work before jobs);
   d. only if every project and experience entry is down to one bullet: drop the oldest whole
      project, then the oldest whole experience entry.

   Education and the basics are never trimmed. If nothing is left to trim and it still does
   not fit, :class:`ValueError` is raised.

Every entry and bullet is copied verbatim (same IDs, same text, same tags), so the original is
a strict subset of the master profile.
"""

from collections.abc import Callable, Sequence
from typing import cast

from app.schemas.profile import (
    EducationEntry,
    ExperienceEntry,
    MasterProfile,
    ProjectEntry,
    SkillGroup,
)
from app.tailor.selection import MAX_SKILL_ITEMS, recency_key

ORIGINAL_EXPERIENCE = 3
ORIGINAL_EXPERIENCE_BULLETS = 3
ORIGINAL_PROJECTS = 2
ORIGINAL_PROJECT_BULLETS = 2
ORIGINAL_EDUCATION_BULLETS = 1
ORIGINAL_MAX_PUBLICATIONS = 2
ORIGINAL_TEMPLATE = "classic"
"""The template the original is fitted in (the app's default, which the eval renders)."""

PageCount = Callable[[MasterProfile], int]


def _most_recent[E: ExperienceEntry | ProjectEntry](entries: Sequence[E], count: int) -> list[E]:
    """``count`` most recent entries, newest first; ties keep profile order."""
    indexed = sorted(enumerate(entries), key=lambda p: (tuple(-x for x in recency_key(p[1])), p[0]))
    return [e for _, e in indexed[:count]]


def _first_bullets[E: ExperienceEntry | ProjectEntry | EducationEntry](entry: E, count: int) -> E:
    return cast(E, entry.model_copy(update={"bullets": list(entry.bullets[:count])}))


def fixed_count_original(master: MasterProfile) -> MasterProfile:
    """Step 1 only: the fixed counts, untrimmed (may exceed one page; kept for comparison)."""
    return master.model_copy(
        update={
            "summary": None,
            "experience": [
                _first_bullets(e, ORIGINAL_EXPERIENCE_BULLETS)
                for e in _most_recent(master.experience, ORIGINAL_EXPERIENCE)
            ],
            "projects": [
                _first_bullets(p, ORIGINAL_PROJECT_BULLETS)
                for p in _most_recent(master.projects, ORIGINAL_PROJECTS)
            ],
            "skills": list(master.skills),
            "education": [_first_bullets(e, ORIGINAL_EDUCATION_BULLETS) for e in master.education],
            "publications": list(master.publications),
        }
    )


def cap_skills(groups: Sequence[SkillGroup], cap: int = MAX_SKILL_ITEMS) -> list[SkillGroup]:
    """The first ``cap`` skill items in profile order; groups left empty are dropped."""
    out: list[SkillGroup] = []
    left = cap
    for group in groups:
        items = list(group.items[: max(left, 0)])
        left -= len(items)
        if items:
            out.append(group.model_copy(update={"items": items}))
    return out


def classic_page_count(profile: MasterProfile) -> int:
    """Pages of ``profile`` shown unchanged, rendered in the default template."""
    from app.eval.unchanged import resume_from_profile
    from app.render.typst import count_pages, render_pdf

    return count_pages(render_pdf(resume_from_profile(profile), template=ORIGINAL_TEMPLATE))


def _trim_one(profile: MasterProfile) -> MasterProfile | None:
    """One trim of step 2c/2d, or ``None`` when nothing is left to trim."""
    for kind in ("projects", "experience"):
        entries: list[ExperienceEntry | ProjectEntry] = list(getattr(profile, kind))
        oldest_first = sorted(
            range(len(entries)), key=lambda i: (recency_key(entries[i]), -i)
        )  # oldest first; among equals the later-listed one first
        for i in oldest_first:
            if len(entries[i].bullets) > 1:
                entries[i] = _first_bullets(entries[i], len(entries[i].bullets) - 1)
                return profile.model_copy(update={kind: entries})
    for kind in ("projects", "experience"):
        entries = list(getattr(profile, kind))
        if entries:
            oldest = min(range(len(entries)), key=lambda i: (recency_key(entries[i]), -i))
            del entries[oldest]
            return profile.model_copy(update={kind: entries})
    return None


def generic_one_page(master: MasterProfile, pages: PageCount | None = None) -> MasterProfile:
    """The fixed generic one-page resume derived from ``master`` (see module doc).

    ``pages`` counts the pages of a candidate original (default: rendered in the ``classic``
    template); tests may inject a stand-in."""
    count = pages or classic_page_count
    original = fixed_count_original(master)
    pubs = sorted(
        enumerate(original.publications), key=lambda p: (tuple(-x for x in recency_key(p[1])), p[0])
    )[:ORIGINAL_MAX_PUBLICATIONS]
    original = original.model_copy(
        update={
            "skills": cap_skills(original.skills),
            "publications": [p for _, p in sorted(pubs, key=lambda p: p[0])],
        }
    )
    while count(original) > 1:
        trimmed = _trim_one(original)
        if trimmed is None:
            raise ValueError("the original resume cannot be trimmed to one page")
        original = trimmed
    return original


def describe(original: MasterProfile) -> str:
    """One line naming what the original contains (for the report header)."""
    parts = [f"{e.title} at {e.company} ({_count(len(e.bullets))})" for e in original.experience]
    parts += [f"project {p.name} ({_count(len(p.bullets))})" for p in original.projects]
    bullets = sum(1 for _ in original.iter_bullets())
    skills = sum(len(g.items) for g in original.skills)
    pubs = len(original.publications)
    extra = f", {pubs} publication{'s' if pubs != 1 else ''}" if pubs else ""
    return f"{'; '.join(parts)}; {_count(bullets)} in total, {skills} listed skills{extra}"


def _count(n: int) -> str:
    return f"{n} bullet" if n == 1 else f"{n} bullets"
