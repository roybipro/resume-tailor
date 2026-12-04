"""Deterministic grounding check for one generated text against the texts it cites.

This is the rule-based core of the verifier: a candidate (a rephrased bullet, a summary) may
only mention numbers and skills that its sources mention. Meaning-level checks (NLI) build on
top of it; anything this flags is never shown as-is.
"""

from collections.abc import Sequence

from app.grounding.facts import extract_skills, unsupported_numbers
from app.grounding.skills_vocab import SkillVocab


def check_text_grounded(candidate: str, sources: Sequence[str], vocab: SkillVocab) -> list[str]:
    """Return human-readable problems with ``candidate``; an empty list means grounded.

    * every number token in ``candidate`` must be supported by some source (see
      :func:`app.grounding.facts.unsupported_numbers`: kind-aware, sign/unit sensitive,
      number words included);
    * every skill ``vocab`` finds in ``candidate`` must be found in at least one source.

    Each source is scanned on its own, so facts from different sources never combine into
    one (e.g. two years into a range). Problems are in a stable order: numbers, then skills.
    """
    problems = [
        f"number '{token}' is not in the source"
        for token in unsupported_numbers(candidate, sources, vocab)
    ]
    source_skills = {skill for text in sources for skill in extract_skills(text, vocab)}
    problems.extend(
        f"skill '{skill}' is not in the source"
        for skill in extract_skills(candidate, vocab)
        if skill not in source_skills
    )
    return problems
