"""The evaluation's "original resume": a fixed, generic one-page subset of the master profile.

The PRD metric compares a tailored resume with the user's *original* resume. In the synthetic
eval that original is derived from the master profile (``profile_large.json``) by rules that
do not look at any job description, the way a candidate keeps one generic one-page resume:

* no summary (common on a student one-pager, and the page budget needs the room: with the
  summary the default template runs a few lines onto a second page; a summary is not
  coverage evidence, so this choice does not move the metric);
* the ``ORIGINAL_EXPERIENCE`` most recent experience entries (reverse-chronological by end
  date, ongoing first), each with its first ``ORIGINAL_EXPERIENCE_BULLETS`` bullets in the
  profile's own order (the candidate's own priority);
* the ``ORIGINAL_PROJECTS`` most recent projects, first ``ORIGINAL_PROJECT_BULLETS`` bullets;
* every skill group, unchanged (a tailored resume lists them too: ``MAX_SKILL_ITEMS``);
* every education entry with its first ``ORIGINAL_EDUCATION_BULLETS`` bullet(s);
* every publication.

Every entry and bullet is copied verbatim (same IDs, same text, same tags), so the original is
a strict subset of the master profile, and the result is deterministic.
"""

from collections.abc import Sequence
from typing import cast

from app.schemas.profile import EducationEntry, ExperienceEntry, MasterProfile, ProjectEntry
from app.tailor.selection import recency_key

ORIGINAL_EXPERIENCE = 3
ORIGINAL_EXPERIENCE_BULLETS = 3
ORIGINAL_PROJECTS = 2
ORIGINAL_PROJECT_BULLETS = 2
ORIGINAL_EDUCATION_BULLETS = 1


def _most_recent[E: ExperienceEntry | ProjectEntry](entries: Sequence[E], count: int) -> list[E]:
    """``count`` most recent entries, newest first; ties keep profile order."""
    indexed = sorted(enumerate(entries), key=lambda p: (tuple(-x for x in recency_key(p[1])), p[0]))
    return [e for _, e in indexed[:count]]


def _first_bullets[E: ExperienceEntry | ProjectEntry | EducationEntry](entry: E, count: int) -> E:
    return cast(E, entry.model_copy(update={"bullets": list(entry.bullets[:count])}))


def generic_one_page(master: MasterProfile) -> MasterProfile:
    """The fixed generic one-page resume derived from ``master`` (see module doc)."""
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


def describe(original: MasterProfile) -> str:
    """One line naming what the original contains (for the report header)."""
    parts = [f"{e.title} at {e.company} ({_count(len(e.bullets))})" for e in original.experience]
    parts += [f"project {p.name} ({_count(len(p.bullets))})" for p in original.projects]
    bullets = sum(1 for _ in original.iter_bullets())
    skills = sum(len(g.items) for g in original.skills)
    return f"{'; '.join(parts)}; {_count(bullets)} in total, {skills} listed skills"


def _count(n: int) -> str:
    return f"{n} bullet" if n == 1 else f"{n} bullets"
