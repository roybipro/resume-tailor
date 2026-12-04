"""Normalise untrusted JD text before it reaches a prompt, a cache key or a parser."""

import hashlib
import re
import unicodedata
from dataclasses import dataclass

MAX_JD_CHARS = 20_000
MIN_JD_WORDS = 50

# Zero-width, BOM, bidi-override/isolate and other invisible format characters.
_INVISIBLE = re.compile("[​-‏‪-‮⁠-⁤⁦-⁩﻿­]")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_HSPACE = re.compile(r"[^\S\n]+")
_BLANK_LINES = re.compile(r"\n{3,}")


class JDTooShortError(ValueError):
    def __init__(self, word_count: int) -> None:
        super().__init__(
            f"The job description is too short ({word_count} words). "
            f"Paste the full posting: at least {MIN_JD_WORDS} words are needed."
        )
        self.word_count = word_count


@dataclass(frozen=True)
class SanitizedJD:
    text: str
    word_count: int
    truncated: bool


def sanitize_jd(raw: str) -> SanitizedJD:
    text = unicodedata.normalize("NFKC", raw).replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\t", " ").replace(" ", "\n").replace(" ", "\n")
    text = _CONTROL.sub("", _INVISIBLE.sub("", text))
    text = "\n".join(_HSPACE.sub(" ", line).strip() for line in text.split("\n"))
    text = _BLANK_LINES.sub("\n\n", text).strip()
    truncated = len(text) > MAX_JD_CHARS
    if truncated:
        text = text[:MAX_JD_CHARS].rstrip()
    words = len(text.split())
    if words < MIN_JD_WORDS:
        raise JDTooShortError(words)
    return SanitizedJD(text=text, word_count=words, truncated=truncated)


def hash_jd(sanitized_text: str) -> str:
    return hashlib.sha256(sanitized_text.encode("utf-8")).hexdigest()
