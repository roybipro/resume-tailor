"""Shared building blocks for the Pydantic contracts (profile, JD, tailored resume)."""

import re
from typing import Annotated, Any

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, StringConstraints

ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$"
"""Stable IDs: 1-64 URL-safe chars, starting with a letter or digit."""

PROFILE_SUMMARY_ID = "summary"
"""Pseudo source ID that a tailored summary may cite to mean the profile's own summary."""


class StrictModel(BaseModel):
    """Base for every contract: unknown keys are rejected and strings are trimmed."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


def _blank_to_none(value: Any) -> Any:
    if isinstance(value, str) and not value.strip():
        return None
    return value


EntityId = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, max_length=64, pattern=r"^(?:[A-Za-z0-9][A-Za-z0-9_-]*)?$"
    ),
]
"""ID that may be blank: blank means "not assigned yet" (see grounding.ids.assign_missing_ids)."""

RequiredId = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64, pattern=ID_PATTERN)
]
"""ID that must be present (citations, requirement IDs)."""

ShortText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)]
NonEmptyShortText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)
]
MediumText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)]
LongText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=5000)]
SkillName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]

OptionalShortText = Annotated[ShortText | None, BeforeValidator(_blank_to_none)]
OptionalLongText = Annotated[LongText | None, BeforeValidator(_blank_to_none)]

_SCHEME_RE = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*):")
_ALLOWED_SCHEMES = frozenset({"http", "https", "mailto"})


def normalize_url(value: str) -> str:
    """Accept http(s)/mailto URLs; prefix bare hosts with https://; reject other schemes.

    Rejecting e.g. ``javascript:`` matters because URLs end up in rendered PDFs and the web UI.
    """
    if any(ch.isspace() or ord(ch) < 32 for ch in value):
        raise ValueError("URL must not contain whitespace or control characters")
    match = _SCHEME_RE.match(value)
    # "example.com:8080/x" parses as scheme "example.com"; a dot means it is really a host.
    if match is None or "." in match.group(1):
        if value.startswith("/"):
            raise ValueError("URL must be absolute")
        value = f"https://{value}"
    elif match.group(1).lower() not in _ALLOWED_SCHEMES:
        raise ValueError(f"URL scheme '{match.group(1)}' is not allowed")
    scheme = value.split(":", 1)[0].lower()
    rest = value.split(":", 1)[1]
    if scheme in ("http", "https") and (not rest.startswith("//") or len(rest) <= 2):
        raise ValueError("http(s) URL needs a host")
    return value


Url = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=500),
    AfterValidator(normalize_url),
]
OptionalUrl = Annotated[Url | None, BeforeValidator(_blank_to_none)]

Email = Annotated[
    str,
    StringConstraints(strip_whitespace=True, max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$"),
]
OptionalEmail = Annotated[Email | None, BeforeValidator(_blank_to_none)]


def dedupe_casefold(items: list[str]) -> list[str]:
    """Drop blanks and case-insensitive duplicates, keeping first occurrence and order."""
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        key = item.strip().casefold()
        if key and key not in seen:
            seen.add(key)
            out.append(item.strip())
    return out
