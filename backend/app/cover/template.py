"""The closed set of non-factual cover-letter sentences, and the validation of their inputs.

Only three values ever reach a template sentence or the signature: the job title and company
(derived from the untrusted JD) and the profile name (from an uploaded resume, also
untrusted). None of them is "cleaned up" into shape: each is normalised (NFKC, invisible
format/bidi characters removed, outer spaces trimmed) and then either passes a strict
allowlist as a whole or is dropped, so the letter falls back to a generic opening / no
signature. Cutting or stripping a hostile value ("Acme and I am a Kubernetes expert") could
still leave a claim in a sentence the verifier never checks; rejecting it cannot.

* **job title / company** (:func:`sanitize_field`): letters (any script), digits and spaces,
  plus ``& ' . , + / # -`` in word-internal positions only (``R&D``, ``C++``, ``C#``,
  ``Node.js``, ``O'Neil``, ``Full-Stack``, ``Acme, Inc.``); at most :data:`MAX_FIELD_WORDS`
  words and :data:`MAX_FIELD_CHARS` characters; no first-person / pronoun / relative / claim
  word (:data:`BANNED_WORDS`) and no verb-like word after ``and``. Every other character -
  controls and line/paragraph separators (``U+0085``, ``U+2028``), dashes, brackets, quotes
  and sentence punctuation of any script (``。 ։ ؟ ．``) - rejects the field.
* **name** (:func:`safe_name`): letters (any script) and spaces plus ``. ' -`` inside a name,
  at most :data:`MAX_NAME_WORDS` words and :data:`MAX_NAME_CHARS` characters, no claim or
  title word ("Alex, CEO of Google" is rejected and the letter is unsigned).

The result is plain data: it is rendered as JSON-fed text in Typst and as text nodes in the web
UI, never as markup. :func:`is_safe_field`, :func:`is_safe_name` and :func:`allowed_openings`
let the final grounding check validate a letter independently of how it was built.
"""

import re
import unicodedata

MAX_FIELD_CHARS = 60
MAX_FIELD_WORDS = 6
MAX_NAME_CHARS = 60
MAX_NAME_WORDS = 5

GREETING = "Dear Hiring Manager,"
THANKS = "Thank you for considering my application."
CLOSING = "Sincerely,"
GENERIC_OPENING = "I am applying for this role."

BANNED_WORDS: frozenset[str] = frozenset(
    {
        # first person, other pronouns
        "i", "im", "ive", "id", "ill", "me", "my", "mine", "myself",
        "we", "our", "ours", "ourselves", "you", "your", "yours",
        "he", "she", "his", "her", "him", "they", "them", "their",
        # relatives, auxiliaries, copulas
        "who", "whom", "whose", "which", "that", "where", "when",
        "am", "is", "are", "was", "were", "be", "been", "being",
        "have", "has", "had", "having", "do", "does", "did", "done",
        "will", "would", "can", "could", "shall", "should", "may", "might", "must",
        # claim verbs and nouns
        "hold", "holds", "held", "holding", "led", "leads", "leading",
        "manage", "managed", "manages", "managing", "founded", "found", "cofounded",
        "won", "win", "wins", "winning", "awarded", "award", "awards", "prize", "nobel",
        "certified", "certification", "expert", "experts", "expertise",
        "built", "created", "delivered", "launched", "shipped", "grew", "scaled",
        "worked", "years", "year", "yrs", "experience", "experienced",
        "phd", "doctorate", "degree", "graduated", "invented", "patent", "patents",
        "ignore", "instructions", "previous", "prompt",
    }
)  # fmt: skip
"""Words that never appear in a job title or company name used in the opening sentence."""

_LEAD = "lead"
"""``lead`` is a claim verb but also a title word: allowed only as the first or last word of a
field without digits ("Lead Data Engineer", "Tech Lead"; not "Acme lead 50 people")."""

NAME_BANNED_WORDS: frozenset[str] = BANNED_WORDS | frozenset(
    {
        "of", "at", "for", "from", "the", "and", "or", "in", "on", "with", "to", "a", "an",
        "ceo", "cto", "cfo", "coo", "cio", "vp", "president", "founder", "cofounder", "owner",
        "director", "manager", "head", "chief", "officer", "engineer", "developer", "lead",
        "senior", "principal", "staff", "md", "msc", "mba", "esq", "team",
    }
)  # fmt: skip
"""Name words that turn a name into a claim ("Alex CEO of Google")."""

_FIELD_INNER = "&'’.,+/#-"
_NAME_INNER = ".'’-"
_SPLIT_WORDS = re.compile(r"[\W_]+")
_ABBREVIATIONS = frozenset(
    {"inc", "co", "corp", "ltd", "llc", "plc", "jr", "sr", "st", "dr", "bros", "intl"}
)
_VERB_LIKE = re.compile(r"(?i)^\w+(?:ed|ing)$")


def _normalize(value: str | None) -> str | None:
    """NFKC, invisible format characters removed, outer spaces trimmed, inner runs of spaces
    collapsed; ``None`` if the value holds a control character or a separator other than a
    plain space (tab, newline, ``U+0085``, ``U+2028``, ...)."""
    if not value:
        return ""
    text = "".join(
        ch
        for ch in unicodedata.normalize("NFKC", value)
        if unicodedata.category(ch) != "Cf"  # zero-width, bidi overrides, soft hyphen, ...
    )
    for ch in text:
        cat = unicodedata.category(ch)
        if cat in ("Cc", "Co", "Cn", "Cs", "Zl", "Zp") or (cat == "Zs" and ch != " "):
            return None
    return " ".join(text.split())  # only plain spaces are left


def _is_word_char(ch: str) -> bool:
    cat = unicodedata.category(ch) if ch else ""
    return cat[:1] in ("L", "M") or cat == "Nd"


def _punctuation_ok(text: str, inner: str, *, digits: bool) -> bool:
    """Only word characters, single spaces and ``inner`` punctuation in allowed positions."""
    if not _is_word_char(text[0]):
        return False
    for i, ch in enumerate(text):
        prev = text[i - 1] if i else ""
        nxt = text[i + 1] if i + 1 < len(text) else ""
        if _is_word_char(ch):
            if not digits and unicodedata.category(ch) == "Nd":
                return False
            continue
        if ch == " ":
            if nxt in ("", " "):
                return False
            continue
        if ch not in inner:
            return False
        if ch in "+#":  # C++, C#, F#: after a letter or another '+'
            if not (prev.isalpha() or prev == "+") or nxt not in ("", " ", "+", "/"):
                return False
        elif ch == ",":  # "Acme, Inc": a comma is followed by a space
            if not _is_word_char(prev) or nxt != " ":
                return False
        elif ch == ".":  # Node.js, an initial, a known abbreviation
            word = re.split(r"[\s.]", text[:i])[-1].casefold()
            inside = _is_word_char(prev) and _is_word_char(nxt)
            abbreviation = (
                prev.isalpha() and nxt in ("", " ") and (len(word) == 1 or word in _ABBREVIATIONS)
            )
            if not (inside or abbreviation):
                return False
        elif ch in "'’":  # O'Neil, Macy's, Workers'
            if not prev.isalpha():
                return False
            if not (nxt.isalpha() or (prev in "sS" and nxt in ("", " "))):
                return False
        elif not (_is_word_char(prev) and _is_word_char(nxt)):  # & / - inside a word
            return False
    return True


def _words(text: str) -> list[str]:
    """Casefolded words, split at every non-word character; contractions also joined
    ("I'm" -> ``i``, ``m``, ``im``)."""
    folded = text.replace("’", "'").casefold()
    words = [w for w in _SPLIT_WORDS.split(folded) if w]
    words += [w.replace("'", "") for w in folded.split(" ") if "'" in w]
    return words


def is_safe_field(text: str) -> bool:
    """Whether ``text`` may appear in the opening sentence as a job title or company name.
    The empty string is safe (the generic opening is used)."""
    if not text:
        return True
    if text != _normalize(text):
        return False
    if len(text) > MAX_FIELD_CHARS or len(text.split(" ")) > MAX_FIELD_WORDS:
        return False
    if not _punctuation_ok(text, _FIELD_INNER, digits=True):
        return False
    words = _words(text)
    if any(w in BANNED_WORDS for w in words):
        return False
    tokens = text.casefold().split(" ")
    if _LEAD in words and (any(c.isdigit() for c in text) or any(t == _LEAD for t in tokens[1:-1])):
        return False
    for i, token in enumerate(tokens[:-1]):  # "Acme and trained ...": a verb after "and"
        if token in ("and", "&") and _VERB_LIKE.match(tokens[i + 1]):
            return False
    return True


def sanitize_field(value: str | None) -> str:
    """The job title / company to use in the opening sentence, or ``""`` when the value does
    not pass :func:`is_safe_field` as a whole (never a cut-down version of it)."""
    text = _normalize(value)
    if text is None or not is_safe_field(text):
        return ""
    return text


def is_safe_name(text: str) -> bool:
    """Whether ``text`` may sign the letter. ``""`` (unsigned) is safe."""
    if not text:
        return True
    if text != _normalize(text):
        return False
    if len(text) > MAX_NAME_CHARS or len(text.split(" ")) > MAX_NAME_WORDS:
        return False
    if not _punctuation_ok(text, _NAME_INNER, digits=False):
        return False
    return not any(w in NAME_BANNED_WORDS for w in _words(text))


def safe_name(value: str | None) -> str:
    """The profile name to sign with, or ``""`` (no name) when it is not plainly a name."""
    text = _normalize(value)
    if text is None or not is_safe_name(text):
        return ""
    return text


def opening_sentence(title: str, company: str) -> str:
    """``I am applying for the <title> role at <company>.`` (parts omitted when empty)."""
    if title and company:
        return f"I am applying for the {title} role at {company}."
    if title:
        return f"I am applying for the {title} role."
    if company:
        return f"I am applying for this role at {company}."
    return GENERIC_OPENING


def allowed_openings(title: str, company: str) -> set[str]:
    """The fixed opening forms for ``title`` / ``company``, each built only from values that
    pass :func:`is_safe_field` (an unsafe value contributes no form; the generic opening is
    always allowed)."""
    title_ok = bool(title) and is_safe_field(title)
    company_ok = bool(company) and is_safe_field(company)
    forms = {GENERIC_OPENING}
    if title_ok:
        forms.add(f"I am applying for the {title} role.")
    if company_ok:
        forms.add(f"I am applying for this role at {company}.")
    if title_ok and company_ok:
        forms.add(f"I am applying for the {title} role at {company}.")
    return forms


def template_sentences(title: str, company: str) -> set[str]:
    """Every template sentence the engine may write for this job (for invariant checks)."""
    return {GREETING, opening_sentence(title, company), THANKS, CLOSING}
