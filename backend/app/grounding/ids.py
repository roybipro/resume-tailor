"""Stable IDs for profile entries and bullets.

* ``new_id`` - random, for items the user creates in the editor.
* ``content_id`` - deterministic hash of normalized content, for parser output, so re-parsing
  the same resume yields the same IDs.
* ``assign_missing_ids`` - fills blank IDs and resolves collisions deterministically.

Invariant: an ID, once assigned, never changes. Editing a bullet's text keeps its ID; only
blank IDs and later duplicates of an already-used ID are (re)assigned.
"""

import copy
import hashlib
import re
import secrets
from collections.abc import Mapping
from typing import Any

from app.schemas.profile import MasterProfile

_ALPHABET = "0123456789abcdefghijklmnopqrstuvwxyz"
_ID_BODY_LEN = 10
_PREFIX_RE = re.compile(r"^[a-z][a-z0-9]{0,7}$")

# Prefixes used by assign_missing_ids (also recommended for new_id in the editor).
PREFIX_EXPERIENCE = "exp"
PREFIX_PROJECT = "proj"
PREFIX_SKILL_GROUP = "skg"
PREFIX_EDUCATION = "edu"
PREFIX_PUBLICATION = "pub"
PREFIX_BULLET = "b"


def _check_prefix(prefix: str) -> None:
    if not _PREFIX_RE.match(prefix):
        raise ValueError(f"invalid ID prefix {prefix!r}: use 1-8 lowercase letters/digits")


def new_id(prefix: str) -> str:
    """Random ID like ``b_k3x9q0z1mv``: prefix + ``_`` + 10 lowercase base36 chars (~52 bits)."""
    _check_prefix(prefix)
    body = "".join(secrets.choice(_ALPHABET) for _ in range(_ID_BODY_LEN))
    return f"{prefix}_{body}"


def _normalize_part(part: object) -> str:
    return "" if part is None else " ".join(str(part).split()).casefold()


def content_id(prefix: str, *parts: object) -> str:
    """Deterministic ID from content: same normalized parts -> same ID.

    Parts are whitespace-collapsed and case-folded before hashing (SHA-256), so trivial
    re-parse differences do not change the ID. ``None`` counts as an empty string.
    """
    _check_prefix(prefix)
    payload = "\x1f".join(_normalize_part(p) for p in parts).encode("utf-8")
    number = int.from_bytes(hashlib.sha256(payload).digest()[:8], "big")
    chars = []
    for _ in range(_ID_BODY_LEN):
        number, rem = divmod(number, 36)
        chars.append(_ALPHABET[rem])
    return f"{prefix}_{''.join(chars)}"


# section -> (prefix, fields hashed into the entry's content ID)
_ENTRY_KEYS: dict[str, tuple[str, tuple[str, ...]]] = {
    "experience": (PREFIX_EXPERIENCE, ("company", "title", "start")),
    "projects": (PREFIX_PROJECT, ("name", "start")),
    "skills": (PREFIX_SKILL_GROUP, ("category",)),
    "education": (PREFIX_EDUCATION, ("institution", "degree", "start")),
    "publications": (PREFIX_PUBLICATION, ("title",)),
}


def _walk(data: dict[str, Any]) -> list[tuple[dict[str, Any], str, tuple[object, ...], bool]]:
    """Return ``(item, prefix, content parts, is_bullet)`` for every entry/bullet in order.

    Bullets come right after their entry; their parts reference the entry dict so the
    entry's final ID can be read lazily.
    """
    items: list[tuple[dict[str, Any], str, tuple[object, ...], bool]] = []
    for section, (prefix, fields) in _ENTRY_KEYS.items():
        entries = data.get(section)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            items.append((entry, prefix, tuple(entry.get(f) for f in fields), False))
            bullets = entry.get("bullets")
            if not isinstance(bullets, list):
                continue
            for bullet in bullets:
                if isinstance(bullet, dict):
                    items.append((bullet, PREFIX_BULLET, (entry,), True))
    return items


def assign_missing_ids(profile: MasterProfile | Mapping[str, Any]) -> MasterProfile:
    """Return a validated copy of ``profile`` in which every entry and bullet has a unique ID.

    Accepts a ``MasterProfile`` or raw profile data (e.g. parser/LLM JSON, which may contain
    duplicate IDs that ``MasterProfile`` would reject). Rules, applied in document order:

    1. A non-blank ID keeps its value if it is the first occurrence of that ID.
    2. Blank IDs and later duplicates get ``content_id(prefix, ...)``: entries hash their
       identifying fields (e.g. company/title/start), bullets hash ``(entry_id, text)``.
    3. If that ID is already taken, ``-2``, ``-3``... is appended (first free wins).

    The input is not mutated. Raises ``pydantic.ValidationError`` if the data is invalid.
    """
    if isinstance(profile, MasterProfile):
        data: dict[str, Any] = profile.model_dump(mode="python")
    else:
        data = copy.deepcopy(dict(profile))

    items = _walk(data)
    taken: set[str] = set()
    needs_id: list[tuple[dict[str, Any], str, tuple[object, ...], bool]] = []
    for item in items:
        raw = item[0].get("id")
        current = raw.strip() if isinstance(raw, str) else ""
        if current and current not in taken:
            taken.add(current)
            item[0]["id"] = current
        else:
            needs_id.append(item)

    # Entries before bullets so a bullet hashes its entry's final ID.
    needs_id.sort(key=lambda item: item[3])
    for target, prefix, parts, is_bullet in needs_id:
        if is_bullet:
            owner = parts[0]
            assert isinstance(owner, dict)
            parts = (owner.get("id"), target.get("text"))
        base = content_id(prefix, *parts)
        candidate, n = base, 2
        while candidate in taken:
            candidate = f"{base}-{n}"
            n += 1
        taken.add(candidate)
        target["id"] = candidate

    return MasterProfile.model_validate(data)
