"""The closed set of non-factual cover-letter sentences, and the sanitising of their inputs.

Only three values ever reach a template sentence: the job title and company (derived from the
untrusted JD, so sanitised here) and the profile name. Sanitising strips control, format and
bidi characters and newlines, collapses whitespace, cuts the value at the first sentence break
(so "Acme. I led a team of 50" cannot smuggle a claim into the opening line), drops
leftover delimiter-like characters and caps the length. The result is plain data: it is
rendered as JSON-fed text in Typst and as text nodes in the web UI, never as markup.
"""

import re
import unicodedata

MAX_FIELD_CHARS = 80

GREETING = "Dear Hiring Manager,"
THANKS = "Thank you for considering my application."
CLOSING = "Sincerely,"

_SENTENCE_BREAK = re.compile(r"[.!?;:](?:\s|$)|[\n\r\u2028\u2029]")
_LINE_BREAK = re.compile(r"[\n\r\u2028\u2029]")
_UNSAFE = re.compile(r"[<>{}\[\]#$\\`|*_~^]")
_TRAILING = re.compile(r"[\s.,;:!?\-–—/&]+$")
_LEADING = re.compile(r"^[\s.,;:!?\-–—/&]+")


def _strip_invisible(text: str) -> str:
    # Cc (control), Cf (format, incl. zero-width and bidi overrides), Co/Cn, Zl/Zp separators.
    return "".join(
        " " if unicodedata.category(ch) in ("Zl", "Zp") or ch in "\n\r\t" else ch
        for ch in text
        if unicodedata.category(ch)[0] != "C" or ch in "\n\r\t"
    )


def sanitize_field(
    value: str | None, limit: int = MAX_FIELD_CHARS, *, cut_sentences: bool = True
) -> str:
    """A job title / company safe to place inside a template sentence.

    ``cut_sentences=False`` (the profile name: trusted, but still plain data) keeps
    "Jane Q. Public" whole and only cuts at a line break."""
    if not value:
        return ""
    raw = unicodedata.normalize("NFKC", value)
    # Cut at the first sentence or line break BEFORE newlines are flattened.
    breaker = _SENTENCE_BREAK if cut_sentences else _LINE_BREAK
    raw = breaker.split(raw, maxsplit=1)[0]
    text = _strip_invisible(raw)
    text = _UNSAFE.sub(" ", text)
    text = " ".join(text.split())
    if len(text) > limit:
        cut = text[:limit]
        text = cut.rsplit(" ", 1)[0] if " " in cut else cut
    text = _LEADING.sub("", _TRAILING.sub("", text))
    return text


def opening_sentence(title: str, company: str) -> str:
    """``I am applying for the <title> role at <company>.`` (parts omitted when empty)."""
    if title and company:
        return f"I am applying for the {title} role at {company}."
    if title:
        return f"I am applying for the {title} role."
    if company:
        return f"I am applying for this role at {company}."
    return "I am applying for this role."


def template_sentences(title: str, company: str) -> set[str]:
    """Every template sentence the engine may write for this job (for invariant checks)."""
    return {GREETING, opening_sentence(title, company), THANKS, CLOSING}
