"""Number-relation and negation checks: facts must keep their roles, not just their tokens.

The token checks (:func:`app.grounding.facts.unsupported_numbers`, the closed-vocabulary
rephrase check) accept any reordering of grounded words and numbers. These checks reject the
reorderings that change the claim:

* **from/to roles** - ``from 52% to 85%`` rewritten as ``from 85% to 52%`` (or ``85% to 52%``):
  a number that is a start value in the source may not become an end value, and vice versa. A
  range (``20-30%``) gives its low bound the ``from`` role and its high bound the ``to`` role.
* **direction** - the nearest direction word in the same clause (``reduced``/``cut``/... =
  down, ``increased``/``raised``/``improved``/... = up) must agree for the same number, so
  "reduced latency by 40% and increased throughput 2x" cannot become "increased latency by 40%
  and reduced throughput 2x".
* **negation** - each candidate sentence is aligned with its most similar source sentence;
  negation cues (``not``, ``never``, ``without``, ``no``, ``n't``, ...) may be neither added
  nor removed.

Like the rest of the verifier this prefers over-flagging: a failure only means the original
bullet text is shown.
"""

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from app.grounding.facts import NumericMention, find_numbers, find_spelled_numbers
from app.grounding.rephrase import split_sentences
from app.grounding.skills_vocab import SkillVocab

Role = Literal["from", "to"]
Direction = Literal["up", "down"]

DOWN_WORDS: frozenset[str] = frozenset(
    {
        "reduced", "reduce", "reduces", "reducing", "reduction", "reductions",
        "cut", "cuts", "cutting",
        "decreased", "decrease", "decreases", "decreasing",
        "lowered", "lower", "lowering", "lowers",
        "trimmed", "trim", "trimming",
        "dropped", "drop", "drops", "fell", "fall", "falling",
        "shrank", "shrunk", "shrink", "shrinking",
        "slashed", "slash", "minimized", "minimised", "halved",
        "down", "fewer", "less", "declined", "decline",
    }
)  # fmt: skip
"""Words that make the nearest number a decrease."""

UP_WORDS: frozenset[str] = frozenset(
    {
        "increased", "increase", "increases", "increasing",
        "raised", "raise", "raises", "raising",
        "grew", "grow", "grows", "growing", "growth", "grown",
        "improved", "improve", "improves", "improving", "improvement", "improvements",
        "boosted", "boost", "boosting", "boosts",
        "lifted", "lift", "lifting",
        "gained", "gain", "gains",
        "expanded", "expand", "expanding",
        "doubled", "tripled", "up", "more", "higher", "rose", "rise", "rising",
    }
)  # fmt: skip
"""Words that make the nearest number an increase."""

assert not DOWN_WORDS & UP_WORDS

_NEGATION_RE = re.compile(
    r"(?i)\b(?:not|never|without|no|none|nor|neither|cannot)\b|n['’]t\b",
)
_WORD_RE = re.compile(r"[A-Za-z]+")
# Clause boundaries: punctuation (not inside numbers such as 1,000 or 1.5) and conjunctions.
_CLAUSE_RE = re.compile(
    r"[;:!?()\[\]]|,(?!\d)|\.(?!\d)|\s[-–—]\s"
    r"|\s(?:and|but|while|whereas|then|which|so)\s",
    re.IGNORECASE,
)
_FROM_BEFORE_RE = re.compile(r"(?i)\bfrom\s*$")
_TO_BEFORE_RE = re.compile(r"(?i)(?:\bto|->|→)\s*$")
_TO_AFTER_RE = re.compile(r"(?i)^\s*(?:to|->|→)\s*")


@dataclass(frozen=True)
class NumberUse:
    """One number token as used in a text: its role in a change and its direction."""

    token: str
    raw: str
    role: Role | None
    direction: Direction | None


def _mentions(text: str, vocab: SkillVocab) -> list[NumericMention]:
    numeric = find_numbers(text, vocab)
    return sorted(numeric + find_spelled_numbers(text, numeric), key=lambda m: m.start)


def _clause_bounds(text: str, start: int, end: int) -> tuple[int, int]:
    left, right = 0, len(text)
    for match in _CLAUSE_RE.finditer(text):
        if match.end() <= start:
            left = match.end()
        elif match.start() >= end:
            right = match.start()
            break
    return left, right


def _direction(text: str, mention: NumericMention) -> Direction | None:
    """Nearest direction word in the mention's clause: before it first, else after it."""
    left, right = _clause_bounds(text, mention.start, mention.end)
    before = [w.casefold() for w in _WORD_RE.findall(text[left : mention.start])]
    after = [w.casefold() for w in _WORD_RE.findall(text[mention.end : right])]
    own = [w.casefold() for w in _WORD_RE.findall(mention.raw)]
    for word in [*reversed(before), *own, *after]:
        if word in DOWN_WORDS:
            return "down"
        if word in UP_WORDS:
            return "up"
    return None


def number_uses(text: str, vocab: SkillVocab | None = None) -> list[NumberUse]:
    """Every number token of ``text`` with its from/to role and direction (in order)."""
    vocab = vocab or SkillVocab.default()
    mentions = _mentions(text, vocab)
    uses: list[NumberUse] = []
    for i, mention in enumerate(mentions):
        # Only quantities change; years, versions, dates and identifiers have no direction.
        quantity = mention.kind in ("metric", "spelled")
        direction = _direction(text, mention) if quantity else None
        tokens = mention.tokens()
        if len(tokens) == 2:  # a range: low bound -> high bound
            uses.append(NumberUse(tokens[0], mention.raw, "from", direction))
            uses.append(NumberUse(tokens[1], mention.raw, "to", direction))
            continue
        before = text[: mention.start]
        after = text[mention.end :]
        role: Role | None = None
        if _FROM_BEFORE_RE.search(before):
            role = "from"
        elif _TO_BEFORE_RE.search(before):
            role = "to"
        elif i + 1 < len(mentions):
            arrow = _TO_AFTER_RE.match(after)
            if arrow and mention.end + arrow.end() == mentions[i + 1].start:
                role = "from"  # "85% to 52%": the left value starts the change
        uses.extend(NumberUse(token, mention.raw, role, direction) for token in tokens)
    return uses


def number_relation_problems(
    candidate: str, sources: Sequence[str], vocab: SkillVocab | None = None
) -> list[str]:
    """Numbers of ``candidate`` whose from/to role or direction differs from every source use.

    Only tokens the sources contain are compared (an unknown number is the numbers check's
    job). A role or direction the candidate gives a number must be one that a source gives
    it; a number with no role/direction in the candidate is never a problem (shortening).
    """
    vocab = vocab or SkillVocab.default()
    roles: dict[str, set[Role | None]] = {}
    directions: dict[str, set[Direction]] = {}
    for source in sources:
        for use in number_uses(source, vocab):
            roles.setdefault(use.token, set()).add(use.role)
            if use.direction is not None:
                directions.setdefault(use.token, set()).add(use.direction)
    problems: list[str] = []
    for use in number_uses(candidate, vocab):
        if use.token not in roles:
            continue
        source_roles = roles[use.token]
        if use.role is not None and use.role not in source_roles:
            known = sorted(r for r in source_roles if r is not None)
            if known:
                problem = (
                    f"'{use.raw}' is a '{known[0]}' value in the source but a '{use.role}' "
                    "value here (swapped numbers)"
                )
            else:
                problem = f"'{use.raw}' is given a '{use.role}' role the source does not state"
            if problem not in problems:
                problems.append(problem)
        source_dirs = directions.get(use.token, set())
        if use.direction is not None and source_dirs and use.direction not in source_dirs:
            was = "a decrease" if "down" in source_dirs else "an increase"
            now = "a decrease" if use.direction == "down" else "an increase"
            problem = f"'{use.raw}' is {was} in the source but {now} here (direction flipped)"
            if problem not in problems:
                problems.append(problem)
    return problems


def negation_cues(text: str) -> Counter[str]:
    """Negation cues of ``text``, normalised (``n't``/``cannot`` -> ``not``)."""
    cues: Counter[str] = Counter()
    for match in _NEGATION_RE.finditer(text):
        cue = match.group(0).casefold().replace("’", "'")
        cues["not" if cue in ("n't", "cannot") else cue] += 1
    return cues


def _words(text: str) -> set[str]:
    return {w.casefold() for w in _WORD_RE.findall(text)}


def _align(sentence: str, units: Sequence[str]) -> str:
    """The source sentence sharing the most words with ``sentence`` (first on ties)."""
    words = _words(sentence)
    return max(units, key=lambda u: len(words & _words(u)), default="")


def negation_problems(candidate: str, sources: Sequence[str]) -> list[str]:
    """Negations added to or dropped from ``candidate`` relative to its aligned source sentence.

    Each candidate sentence is compared with the source sentence it shares most words with.
    """
    units = [u for source in sources for u in (split_sentences(source) or [source])]
    problems: list[str] = []
    for sentence in split_sentences(candidate) or [candidate]:
        source_cues = negation_cues(_align(sentence, units))
        cues = negation_cues(sentence)
        for cue in sorted((cues - source_cues).elements()):
            problem = f"negation '{cue}' is added (not in the source)"
            if problem not in problems:
                problems.append(problem)
        for cue in sorted((source_cues - cues).elements()):
            problem = f"negation '{cue}' from the source is dropped"
            if problem not in problems:
                problems.append(problem)
    return problems
