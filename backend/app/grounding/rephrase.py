"""Closed-allowlist rephrase checker shared by the tailoring engine, the stored-resume
invariant (:func:`app.schemas.tailored.check_citations`), the verifier and cover letters.

A rephrase of a source text may only

(a) swap a verb for a synonym from the closed table :data:`SYNONYM_GROUPS`;
(b) substitute a term via that table, or write a skill under another alias of the SAME
    canonical skill the source mentions ("Postgres" -> "PostgreSQL");
(c) reorder clauses;
(d) drop words / shorten.

So every content word of the rephrase must come from the source (up to inflection: "processes"
/ "processed"), from a synonym group of a source word, or from a skill mention (skills and
numbers are grounded separately by :func:`check_text_grounded`). Function words and number
words are free. Scope / seniority words (:data:`SCOPE_WORDS`: "led", "team", "senior", ...)
may never appear unless the source itself uses them, and are never reachable via synonyms.

:func:`summary_problems` applies the same rule per sentence: each summary sentence must be
such a rephrase of ONE sentence of one cited source (or of the profile summary), so a summary
is extractive and can never combine or inflate claims.
"""

import re
from collections.abc import Iterable, Sequence

from app.grounding.check import check_text_grounded
from app.grounding.facts import unsupported_numbers
from app.grounding.skills_vocab import SkillVocab

SYNONYM_GROUPS: tuple[frozenset[str], ...] = tuple(
    frozenset(group)
    for group in (
        {"built", "build", "developed", "created", "implemented", "wrote", "write", "coded"},
        {"reduced", "cut", "lowered", "decreased", "trimmed"},
        {"improved", "raised", "increased", "boosted", "lifted"},
        {"used", "applied", "utilized", "utilised", "leveraged", "employed"},
        {"helped", "supported", "assisted", "contributed"},
        {"published", "released"},
        {"analyzed", "analysed", "examined"},
        {"moved", "migrated"},
        {"added", "introduced"},
        {"processes", "handles"},
        {"faster", "quicker"},
        {"forecast", "predicted"},
        {"made", "produced"},
        {"app", "application"},
        {"db", "database"},
    )
)
"""Closed synonym table: a word may be replaced by another word of the same group only.
No group may contain a scope word (checked at import)."""

SCOPE_WORDS: frozenset[str] = frozenset(
    {
        "lead", "led", "leading", "leader", "leadership",
        "manage", "managed", "manager", "management", "managing",
        "own", "owned", "owner", "ownership", "owning",
        "mentor", "mentored", "mentoring", "coached",
        "team", "teams",
        "senior", "sr", "junior", "principal", "staff", "chief", "head", "headed",
        "architect", "architected",
        "direct", "directed", "director", "directing",
        "spearhead", "spearheaded", "cross",
        "oversee", "oversaw", "overseen", "oversight",
        "supervise", "supervised", "supervisor", "supervising",
        "executive", "vp", "cto", "ceo", "founder", "founded", "cofounded",
        "entire", "sole", "solely", "single", "handedly",
        "expert", "championed", "drove", "orchestrated", "coordinated",
    }
)  # fmt: skip
"""Scope / seniority words: never allowed in a rephrase unless the source uses them."""

FUNCTION_WORDS: frozenset[str] = frozenset(
    {
        "a", "an", "the", "and", "or", "of", "in", "on", "for", "to", "with", "by", "at",
        "from", "into", "onto", "over", "via", "as", "that", "which", "who", "whose", "while",
        "using", "per", "its", "their", "this", "these", "those", "it", "s", "is", "was",
        "are", "were", "be", "been", "than", "then", "through", "within", "up", "so",
    }
)  # fmt: skip
"""Words that carry no claim of their own and may be added freely ("not", "every", "all" and
other meaning-changing words are deliberately absent)."""

NUMBER_WORDS: frozenset[str] = frozenset(
    {
        "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
        "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen",
        "eighteen", "nineteen", "twenty", "thirty", "forty", "fifty", "sixty", "seventy",
        "eighty", "ninety", "hundred", "thousand", "million", "billion", "dozen", "percent",
    }
)  # fmt: skip
"""Free here because number grounding (:func:`unsupported_numbers`) checks them. ``zero`` is
deliberately absent: it is not a grounded number but a limiting cue ("with zero errors"), so it
must come from the source (see :mod:`app.verify.relations`)."""

_TOKEN = re.compile(r"[A-Za-z0-9]+")
_NUMERIC = re.compile(r"\d+[a-z]{0,2}")
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?;])\s+")
_SUFFIXES: tuple[tuple[str, str], ...] = (
    ("ies", "y"),
    ("ied", "y"),
    ("es", ""),
    ("s", ""),
    ("ed", ""),
    ("ed", "e"),
    ("d", ""),
    ("ing", ""),
    ("ing", "e"),
    ("ly", ""),
)


def _forms(word: str) -> set[str]:
    """``word`` (lowercase) and its conservative inflection-stripped forms (stem >= 3 chars)."""
    forms = {word}
    for suffix, repl in _SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            forms.add(word[: -len(suffix)] + repl)
    return forms


_SYNONYM_FORMS: tuple[frozenset[str], ...] = tuple(
    frozenset(f for word in group for f in _forms(word)) for group in SYNONYM_GROUPS
)
_SCOPE_FORMS: frozenset[str] = frozenset(f for w in SCOPE_WORDS for f in _forms(w)) | SCOPE_WORDS
assert not any(group & SCOPE_WORDS for group in SYNONYM_GROUPS)


def _source_forms(source: str) -> set[str]:
    return {f for m in _TOKEN.finditer(source) for f in _forms(m.group(0).casefold())}


def _content_words(text: str, vocab: SkillVocab) -> list[str]:
    """Words of ``text`` outside skill mentions, as written, minus free words and numbers."""
    chars = list(text)
    for start, end, _ in vocab.spans(text):
        chars[start:end] = " " * (end - start)
    words: list[str] = []
    for match in _TOKEN.finditer("".join(chars)):
        word = match.group(0)
        low = word.casefold()
        if low in FUNCTION_WORDS or low in NUMBER_WORDS or _NUMERIC.fullmatch(low):
            continue
        words.append(word)
    return words


def _justified(word: str, source_forms: set[str]) -> bool:
    forms = _forms(word.casefold())
    if forms & source_forms:
        return True
    return any(forms & group and group & source_forms for group in _SYNONYM_FORMS)


def word_forms(words: Iterable[str]) -> set[str]:
    """Every inflection-stripped form of ``words`` (for :func:`same_word_or_synonym`)."""
    return {f for word in words for f in _forms(word.casefold())}


def same_word_or_synonym(word: str, forms: set[str]) -> bool:
    """True if ``word`` is one of ``forms`` up to inflection or the closed synonym table."""
    return _justified(word, forms)


def rephrase_problems(
    text: str, source: str, vocab: SkillVocab, *, keep_numbers: bool = True
) -> list[str]:
    """Why ``text`` is not an acceptable rephrase of ``source`` (empty list = acceptable).

    * numbers and skills grounded in the source (:func:`check_text_grounded`);
    * with ``keep_numbers``, every number of the source is kept;
    * no scope/seniority word the source does not use;
    * every other content word justified by the source or the closed synonym table.
    """
    problems = check_text_grounded(text, [source], vocab)
    if keep_numbers:
        problems += [
            f"number '{token}' from the source is missing"
            for token in unsupported_numbers(source, [text], vocab)
        ]
    scope, new = unjustified_words(text, source, vocab)
    problems += [f"scope word '{w}' is not in the source" for w in scope]
    problems += [f"word '{w}' is not in the source" for w in new]
    return problems


def content_words(text: str, vocab: SkillVocab) -> list[str]:
    """Claim-bearing words of ``text``: skill mentions, function words and numbers removed."""
    return _content_words(text, vocab)


def unjustified_words(text: str, source: str, vocab: SkillVocab) -> tuple[list[str], list[str]]:
    """``(scope_words, other_words)`` of ``text`` that ``source`` does not justify.

    A word is justified by the same word in the source (up to inflection) or by a source word
    of the same closed synonym group. Each list keeps first-seen order without duplicates.
    """
    source_forms = _source_forms(source)
    scope: list[str] = []
    new: list[str] = []
    for word in _content_words(text, vocab):
        if _justified(word, source_forms):
            continue
        target = scope if _forms(word.casefold()) & _SCOPE_FORMS else new
        if word.casefold() not in {w.casefold() for w in target}:
            target.append(word)
    return scope, new


def split_sentences(text: str) -> list[str]:
    return [s for s in (p.strip() for p in _SENTENCE_SPLIT.split(text)) if _TOKEN.search(s)]


def _excerpt(text: str, limit: int = 80) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def summary_problems(text: str, sources: Sequence[str], vocab: SkillVocab) -> list[str]:
    """Problems with an extractive summary (empty list = acceptable).

    Every sentence of ``text`` must be an acceptable rephrase (numbers may be dropped) of a
    single sentence of one of ``sources``; sentences never combine facts across sources.
    """
    units = [unit for source in sources for unit in split_sentences(source)]
    problems: list[str] = []
    for sentence in split_sentences(text):
        if any(not rephrase_problems(sentence, u, vocab, keep_numbers=False) for u in units):
            continue
        best = min(
            (rephrase_problems(sentence, u, vocab, keep_numbers=False) for u in units),
            key=len,
            default=["no source text"],
        )
        detail = "; ".join(best[:3])
        problems.append(
            f"sentence '{_excerpt(sentence)}' is not taken from a cited source ({detail})"
        )
    return problems
