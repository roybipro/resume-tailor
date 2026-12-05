"""Number-relation and cue checks: facts must keep their roles, not just their tokens.

The token checks (:func:`app.grounding.facts.unsupported_numbers`, the closed-vocabulary
rephrase check) accept any reordering of grounded words and numbers. These checks reject the
reorderings and deletions that change the claim:

* **from/to roles** - ``from 52% to 85%`` rewritten as ``from 85% to 52%`` (or ``85% to 52%``):
  a number that is a start value in the source may not become an end value, and vice versa. A
  range (``20-30%``) gives its low bound the ``from`` role and its high bound the ``to`` role.
  ``by X`` marks a change amount: it may not replace a ``from``/``to`` value ("to 85%" is
  not "by 85%").
* **direction** - the nearest direction word in the same clause (``reduced``/``cut``/... =
  down, ``increased``/``raised``/``improved``/... = up) must agree for the same number, so
  "reduced latency by 40% and increased throughput 2x" cannot become "increased latency by 40%
  and reduced throughput 2x".
* **subject binding** - every quantity is bound to the words that say what it measures (see
  :func:`number_uses`): the content words of its clause *before* it (clauses split at
  punctuation and ``and``/``but``/...), the words right after it up to the next function word
  ("5 *engineers*"), and one ``in``/``for``/``of``/``across``/``on``/``at`` phrase after that
  ("10% in *B*"). Direction words, number words, cue words and skill mentions are not binding
  words. A candidate number may not be bound to a word that the source binds only to a
  *different* number (same word up to inflection / closed synonyms): "cut latency 40%,
  improved uptime 10%" cannot become "cut uptime 40%, improved latency 10%". Words the source
  binds to no number, or to this number too, are free (the rephrase check grounds them), so
  reordering clauses with their numbers is accepted.
* **number qualifiers** - an approximation/bound right before a number (``over``, ``about``,
  ``around``, ``approximately``, ``~``, ``nearly``, ``almost``, ``up to``, ``at least``,
  ``more than``, ``less than``) and a context phrase in its clause (``in testing``, ``in a
  pilot``, ``in a prototype``, ``in staging``, ``projected``, ``estimated``, ``target``) are
  part of the number: the candidate's set for a number must equal the source's (neither
  dropped nor added; ``about``/``around``/``~`` count as one qualifier, as do ``over``/``more
  than`` and ``nearly``/``almost``).
* **negation and limiting cues** - each candidate sentence is aligned with its most similar
  source sentence; negation cues (``not``, ``never``, ``without``, ``no``, ``n't``, ...) and
  limiting cues (``failed to``, ``unable to``, ``no longer``, ``lack of``, ``few``/``fewer``,
  ``less``, ``rarely``, ``barely``, ``hardly``, ``zero``, ``partially``, ``some``, ``all``)
  may be neither added nor removed.
* **contribution scope** - if the aligned source sentence says the work was shared
  (``helped``, ``assisted``, ``contributed``, ``supported``, ``co-...``), the candidate must
  keep such a word: "Helped build the pipeline" cannot become "Built the pipeline". Likewise
  team context (``team``, ``with 3 engineers``, ``together with``, ``alongside``, ``group
  of``, ``partnered with``, ``collaborated``): "Led a team of 4 to write the chess engine"
  cannot become "(I) wrote the chess engine".

Like the rest of the verifier this prefers over-flagging: a failure only means the original
bullet text is shown.
"""

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal

from app.grounding.facts import NumericMention, find_numbers, find_spelled_numbers
from app.grounding.rephrase import (
    FUNCTION_WORDS,
    NUMBER_WORDS,
    same_word_or_synonym,
    split_sentences,
    word_forms,
)
from app.grounding.skills_vocab import SkillVocab

Role = Literal["from", "to", "by"]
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

NEGATIONS: frozenset[str] = frozenset({"not", "never", "without", "no", "none", "nor", "neither"})
"""Cues reported as negations; every other cue of :data:`_CUE_RE` is a limiting word."""

_CUE_RE = re.compile(
    r"(?i)\b(?:no\s+longer|fail(?:s|ed)?\s+to|unable\s+to|lack(?:s|ed)?\s+of|lacking"
    r"|not|never|without|none|nor|neither|cannot|no|zero|fewer|less|few|rarely|seldom"
    r"|barely|hardly|partially|partly|some|all)\b|n['’]t\b",
)
_CUE_NORMAL: dict[str, str] = {
    "n't": "not",
    "cannot": "not",
    "fail to": "failed to",
    "fails to": "failed to",
    "lack of": "lack of",
    "lacks of": "lack of",
    "lacked of": "lack of",
    "lacking": "lack of",
    "partly": "partially",
}
_CONTRIBUTION_RE = re.compile(
    r"(?i)\b(?:help(?:s|ed|ing)?|assist(?:s|ed|ing)?|contribut(?:e|es|ed|ing|ion|ions|or)"
    r"|support(?:s|ed|ing)?|co-[a-z]+|coauthor(?:s|ed)?|cowrote)\b"
)
_PEOPLE = (
    r"(?:other\s+|fellow\s+)?(?:engineers?|people|developers?|students?|teammates?|colleagues?"
    r"|members?|others|peers|interns?|analysts?|scientists?|designers?|researchers?)"
)
_TEAM_RE = re.compile(
    r"(?i)\b(?:teams?|teammates?|teamed|together\s+with|alongside|group\s+of"
    r"|partner(?:ed|ing)?\s+with|collaborat(?:e|es|ed|ing|ion|ively)"
    r"|with\s+(?:\d+|two|three|four|five|six|seven|eight|nine|ten|several|a\s+few|other|fellow)"
    rf"\s+{_PEOPLE}|with\s+(?:other|fellow)\s+{_PEOPLE})\b"
)

_QUALIFIER_BEFORE_RE = re.compile(
    r"(?i)(?:\b(?P<q>over|about|around|approximately|approx\.?|roughly|nearly|almost"
    r"|up\s+to|at\s+least|more\s+than|less\s+than)|(?P<tilde>~))\s*$"
)
_CONTEXT_RE = re.compile(
    r"(?i)\b(?:in\s+(?:a\s+|the\s+)?(?P<in>testing|tests?|pilots?|prototypes?|staging"
    r"|simulations?)|(?P<word>projected|estimated|targets?|targeted))\b"
)
_QUALIFIER_NORMAL: dict[str, str] = {
    "approximately": "about",
    "approx": "about",
    "approx.": "about",
    "around": "about",
    "roughly": "about",
    "~": "about",
    "more than": "over",
    "nearly": "almost",
}
_NON_BINDING: frozenset[str] = frozenset(
    {
        "about", "around", "approximately", "approx", "roughly", "nearly", "almost", "least",
        "more", "than", "not", "never", "without", "no", "none", "nor", "neither", "zero",
        "few", "fewer", "less", "rarely", "seldom", "barely", "hardly", "partially", "partly",
        "some", "all", "projected", "estimated", "target", "targets", "targeted",
    }
)  # fmt: skip
"""Words that never say what a number measures (besides function/number/direction words)."""
_BIND_PREPS: frozenset[str] = frozenset({"in", "for", "of", "across", "on", "at"})
_ARTICLES: frozenset[str] = frozenset({"a", "an", "the"})

_WORD_RE = re.compile(r"[A-Za-z]+")
_BIND_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9]*")
# Clause boundaries: punctuation (not inside numbers such as 1,000 or 1.5) and conjunctions.
_CLAUSE_RE = re.compile(
    r"[;:!?()\[\]]|,(?!\d)|\.(?!\d)|\s[-–—]\s"
    r"|\s(?:and|but|while|whereas|then|which|so)\s",
    re.IGNORECASE,
)
_FROM_BEFORE_RE = re.compile(r"(?i)\bfrom\s*$")
_TO_BEFORE_RE = re.compile(r"(?i)(?:\bto|->|→)\s*$")
_BY_BEFORE_RE = re.compile(r"(?i)\bby\s*$")
_TO_AFTER_RE = re.compile(r"(?i)^\s*(?:to|->|→)\s*")


@dataclass(frozen=True)
class NumberUse:
    """One number token as used in a text: its role in a change, its direction, the words it
    is bound to (what it measures) and its qualifiers."""

    token: str
    raw: str
    role: Role | None
    direction: Direction | None
    binding: frozenset[str] = field(default_factory=frozenset)
    """Lowercased words saying what the number measures (quantities only)."""
    qualifiers: frozenset[str] = field(default_factory=frozenset)
    """Normalised qualifiers/context phrases attached to the number (quantities only)."""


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


def _blank(text: str, spans: Sequence[tuple[int, int]]) -> str:
    chars = list(text)
    for start, end in spans:
        chars[start:end] = " " * (end - start)
    return "".join(chars)


def _binding_word(low: str) -> bool:
    return not (
        low in FUNCTION_WORDS
        or low in NUMBER_WORDS
        or low in DOWN_WORDS
        or low in UP_WORDS
        or low in _NON_BINDING
    )


def _binding(blanked: str, mention: NumericMention, left: int, right: int) -> frozenset[str]:
    """What the number measures (see module docstring); ``blanked`` has skill mentions and
    quantity mentions replaced by spaces."""
    words = {
        w.casefold()
        for w in _BIND_WORD_RE.findall(blanked[left : mention.start])
        if _binding_word(w.casefold())
    }
    after = [w.casefold() for w in _BIND_WORD_RE.findall(blanked[mention.end : right])]
    i = 0
    while i < len(after) and after[i] not in FUNCTION_WORDS:  # "5 engineers", "40% faster"
        if _binding_word(after[i]):
            words.add(after[i])
        i += 1
    if i < len(after) and after[i] in _BIND_PREPS:  # "10% in B", "20% of revenue"
        i += 1
        while i < len(after) and after[i] in _ARTICLES:
            i += 1
        while i < len(after) and after[i] not in FUNCTION_WORDS:
            if _binding_word(after[i]):
                words.add(after[i])
            i += 1
    return frozenset(words)


def _qualifiers(text: str, mention: NumericMention, left: int, right: int) -> frozenset[str]:
    found: set[str] = set()
    before = _QUALIFIER_BEFORE_RE.search(text[left : mention.start])
    if before:
        raw = "~" if before.group("tilde") else " ".join(before.group("q").casefold().split())
        found.add(_QUALIFIER_NORMAL.get(raw, raw))
    for match in _CONTEXT_RE.finditer(text[left:right]):
        if match.group("in"):
            place = match.group("in").casefold()
            place = "testing" if place.startswith("test") else place.removesuffix("s")
            found.add(f"in {place}")
        else:
            word = match.group("word").casefold()
            found.add("target" if word.startswith("target") else word)
    return frozenset(found)


def number_uses(text: str, vocab: SkillVocab | None = None) -> list[NumberUse]:
    """Every number token of ``text`` with its from/to role, direction, subject binding and
    qualifiers (in order)."""
    vocab = vocab or SkillVocab.default()
    mentions = _mentions(text, vocab)
    blanked = _blank(
        text,
        [(s, e) for s, e, _ in vocab.spans(text)]
        + [(m.start, m.end) for m in mentions if m.kind in ("metric", "spelled")],
    )
    uses: list[NumberUse] = []
    for i, mention in enumerate(mentions):
        # Only quantities change; years, versions, dates and identifiers have no direction.
        quantity = mention.kind in ("metric", "spelled")
        direction = _direction(text, mention) if quantity else None
        binding: frozenset[str] = frozenset()
        qualifiers: frozenset[str] = frozenset()
        if quantity:
            left, right = _clause_bounds(text, mention.start, mention.end)
            binding = _binding(blanked, mention, left, right)
            qualifiers = _qualifiers(text, mention, left, right)
        tokens = mention.tokens()
        if len(tokens) == 2:  # a range: low bound -> high bound
            uses.append(NumberUse(tokens[0], mention.raw, "from", direction, binding, qualifiers))
            uses.append(NumberUse(tokens[1], mention.raw, "to", direction, binding, qualifiers))
            continue
        before = text[: mention.start]
        after = text[mention.end :]
        role: Role | None = None
        if _FROM_BEFORE_RE.search(before):
            role = "from"
        elif _TO_BEFORE_RE.search(before):
            role = "to"
        elif _BY_BEFORE_RE.search(before):
            role = "by"  # a change amount, not a start or end value
        elif i + 1 < len(mentions):
            arrow = _TO_AFTER_RE.match(after)
            if arrow and mention.end + arrow.end() == mentions[i + 1].start:
                role = "from"  # "85% to 52%": the left value starts the change
        uses.extend(
            NumberUse(token, mention.raw, role, direction, binding, qualifiers) for token in tokens
        )
    return uses


def _add(problems: list[str], problem: str) -> None:
    if problem not in problems:
        problems.append(problem)


def number_relation_problems(
    candidate: str, sources: Sequence[str], vocab: SkillVocab | None = None
) -> list[str]:
    """Numbers of ``candidate`` whose role, direction, subject binding or qualifiers differ
    from the sources (see module docstring).

    Only tokens the sources contain are compared (an unknown number is the numbers check's
    job). A role or direction the candidate gives a number must be one that a source gives
    it; a number with no role/direction in the candidate is never a problem (shortening).
    """
    vocab = vocab or SkillVocab.default()
    roles: dict[str, set[Role | None]] = {}
    directions: dict[str, set[Direction]] = {}
    bindings: dict[str, set[str]] = {}
    qualifier_sets: dict[str, set[frozenset[str]]] = {}
    for source in sources:
        for use in number_uses(source, vocab):
            roles.setdefault(use.token, set()).add(use.role)
            if use.direction is not None:
                directions.setdefault(use.token, set()).add(use.direction)
            bindings.setdefault(use.token, set()).update(use.binding)
            qualifier_sets.setdefault(use.token, set()).add(use.qualifiers)
    own_forms = {token: word_forms(words) for token, words in bindings.items()}
    problems: list[str] = []
    for use in number_uses(candidate, vocab):
        if use.token not in roles:
            continue
        source_roles = roles[use.token]
        # "by X" (a change amount) only conflicts with a number the source states solely
        # as a start or end value; a source number without any role may gain "by".
        by_ok = use.role == "by" and not source_roles <= {"from", "to"}
        if use.role is not None and use.role not in source_roles and not by_ok:
            known = sorted(r for r in source_roles if r is not None)
            if known:
                problem = (
                    f"'{use.raw}' is a '{known[0]}' value in the source but a '{use.role}' "
                    "value here (swapped numbers)"
                )
            else:
                problem = f"'{use.raw}' is given a '{use.role}' role the source does not state"
            _add(problems, problem)
        source_dirs = directions.get(use.token, set())
        if use.direction is not None and source_dirs and use.direction not in source_dirs:
            was = "a decrease" if "down" in source_dirs else "an increase"
            now = "a decrease" if use.direction == "down" else "an increase"
            _add(problems, f"'{use.raw}' is {was} in the source but {now} here (direction flipped)")
        for word in sorted(use.binding):
            if same_word_or_synonym(word, own_forms[use.token]):
                continue
            others = sorted(
                t
                for t, forms in own_forms.items()
                if t != use.token and same_word_or_synonym(word, forms)
            )
            if others:
                _add(
                    problems,
                    f"'{use.raw}' is tied to '{word}' here but the source ties '{word}' to "
                    f"a different number (swapped subjects)",
                )
        known_sets = qualifier_sets[use.token]
        if use.qualifiers not in known_sets:
            ref = min(known_sets, key=lambda q: len(q ^ use.qualifiers))
            for q in sorted(ref - use.qualifiers):
                _add(problems, f"qualifier '{q}' of '{use.raw}' in the source is dropped")
            for q in sorted(use.qualifiers - ref):
                _add(problems, f"qualifier '{q}' of '{use.raw}' is not in the source")
    return problems


def negation_cues(text: str) -> Counter[str]:
    """Negation and limiting cues of ``text``, normalised (``n't``/``cannot`` -> ``not``,
    ``lacking`` -> ``lack of``, ...)."""
    cues: Counter[str] = Counter()
    for match in _CUE_RE.finditer(text):
        cue = " ".join(match.group(0).casefold().replace("’", "'").split())
        cues[_CUE_NORMAL.get(cue, cue)] += 1
    return cues


def _words(text: str) -> set[str]:
    return {w.casefold() for w in _WORD_RE.findall(text)}


def _align(sentence: str, units: Sequence[str]) -> str:
    """The source sentence sharing the most words with ``sentence`` (first on ties)."""
    words = _words(sentence)
    return max(units, key=lambda u: len(words & _words(u)), default="")


def _cue_label(cue: str) -> str:
    return "negation" if cue in NEGATIONS else "limiting word"


def negation_problems(candidate: str, sources: Sequence[str]) -> list[str]:
    """Negation/limiting cues added to or dropped from ``candidate``, and contribution words
    dropped, relative to the aligned source sentence (the source sentence each candidate
    sentence shares most words with)."""
    units = [u for source in sources for u in (split_sentences(source) or [source])]
    problems: list[str] = []
    for sentence in split_sentences(candidate) or [candidate]:
        aligned = _align(sentence, units)
        source_cues = negation_cues(aligned)
        cues = negation_cues(sentence)
        for cue in sorted((cues - source_cues).elements()):
            _add(problems, f"{_cue_label(cue)} '{cue}' is added (not in the source)")
        for cue in sorted((source_cues - cues).elements()):
            _add(problems, f"{_cue_label(cue)} '{cue}' from the source is dropped")
        contribution = _CONTRIBUTION_RE.search(aligned)
        if contribution and not _CONTRIBUTION_RE.search(sentence):
            _add(
                problems,
                f"contribution word '{contribution.group(0)}' from the source is dropped "
                "(overstates ownership)",
            )
        team = _TEAM_RE.search(aligned)
        if team and not _TEAM_RE.search(sentence) and not _CONTRIBUTION_RE.search(sentence):
            _add(
                problems,
                f"team context '{team.group(0)}' from the source is dropped (overstates ownership)",
            )
    return problems
