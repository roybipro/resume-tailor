"""Apply granular edit ops to raw profile data (pure functions, no database)."""

import copy
from typing import Any

from pydantic import ValidationError

from app.grounding.ids import (
    PREFIX_BULLET,
    PREFIX_EDUCATION,
    PREFIX_EXPERIENCE,
    PREFIX_PROJECT,
    PREFIX_PUBLICATION,
    PREFIX_SKILL_GROUP,
    new_id,
)
from app.schemas.api import (
    AddBulletOp,
    AddEntryOp,
    DeleteBulletOp,
    DeleteEntryOp,
    MoveBulletOp,
    MoveEntryOp,
    ProfileOp,
    UpdateBulletOp,
    UpdateEntryOp,
)
from app.schemas.profile import MasterProfile

SECTION_PREFIX = {
    "experience": PREFIX_EXPERIENCE,
    "projects": PREFIX_PROJECT,
    "skills": PREFIX_SKILL_GROUP,
    "education": PREFIX_EDUCATION,
    "publications": PREFIX_PUBLICATION,
}
_BULLET_SECTIONS = ("experience", "projects", "education")


class ProfileOpError(Exception):
    """An op could not be applied (unknown ID, bad index, invalid result)."""

    def __init__(self, index: int, message: str) -> None:
        super().__init__(f"op {index}: {message}")
        self.index = index
        self.message = message


def _used_ids(data: dict[str, Any]) -> set[str]:
    used: set[str] = set()
    for section in SECTION_PREFIX:
        for entry in data.get(section, []):
            used.add(entry.get("id", ""))
            for bullet in entry.get("bullets", []):
                used.add(bullet.get("id", ""))
    used.discard("")
    return used


def _fresh_id(prefix: str, used: set[str]) -> str:
    while True:
        candidate = new_id(prefix)
        if candidate not in used:
            used.add(candidate)
            return candidate


def _find_entry(
    data: dict[str, Any], entry_id: str, i: int
) -> tuple[str, list[dict[str, Any]], int]:
    for section in SECTION_PREFIX:
        entries: list[dict[str, Any]] = data.get(section, [])
        for pos, entry in enumerate(entries):
            if entry.get("id") == entry_id:
                return section, entries, pos
    raise ProfileOpError(i, f"unknown entry_id {entry_id!r}")


def _find_bullet(data: dict[str, Any], bullet_id: str, i: int) -> tuple[list[dict[str, Any]], int]:
    for section in _BULLET_SECTIONS:
        for entry in data.get(section, []):
            bullets: list[dict[str, Any]] = entry.get("bullets", [])
            for pos, bullet in enumerate(bullets):
                if bullet.get("id") == bullet_id:
                    return bullets, pos
    raise ProfileOpError(i, f"unknown bullet_id {bullet_id!r}")


def _insert(items: list[dict[str, Any]], item: dict[str, Any], index: int | None) -> None:
    if index is None:
        items.append(item)
    else:
        items.insert(min(index, len(items)), item)


def _move(items: list[dict[str, Any]], src: int, dest: int, what: str, i: int) -> None:
    if dest >= len(items):
        raise ProfileOpError(i, f"to_index {dest} is out of range for {what} (size {len(items)})")
    items.insert(dest, items.pop(src))


def _merge(
    target: dict[str, Any], fields: dict[str, Any], forbidden: tuple[str, ...], i: int
) -> None:
    bad = [key for key in forbidden if key in fields]
    if bad:
        raise ProfileOpError(i, f"cannot change {', '.join(bad)} with this op")
    target.update(fields)


def _apply_one(data: dict[str, Any], op: ProfileOp, i: int) -> None:
    used = _used_ids(data)
    if isinstance(op, AddEntryOp):
        entry = copy.deepcopy(op.entry)
        if not entry.get("id"):
            entry["id"] = _fresh_id(SECTION_PREFIX[op.section], used)
        bullets = entry.get("bullets")
        if isinstance(bullets, list):
            for bullet in bullets:
                if isinstance(bullet, dict) and not bullet.get("id"):
                    bullet["id"] = _fresh_id(PREFIX_BULLET, used)
        _insert(data.setdefault(op.section, []), entry, op.index)
    elif isinstance(op, UpdateEntryOp):
        _, entries, pos = _find_entry(data, op.entry_id, i)
        _merge(entries[pos], op.fields, ("id", "bullets"), i)
    elif isinstance(op, DeleteEntryOp):
        _, entries, pos = _find_entry(data, op.entry_id, i)
        entries.pop(pos)
    elif isinstance(op, AddBulletOp):
        section, entries, pos = _find_entry(data, op.entry_id, i)
        if section not in _BULLET_SECTIONS:
            raise ProfileOpError(i, f"entries in {section!r} have no bullets")
        bullet = op.bullet.model_dump(mode="python")
        if not bullet["id"]:
            bullet["id"] = _fresh_id(PREFIX_BULLET, used)
        _insert(entries[pos].setdefault("bullets", []), bullet, op.index)
    elif isinstance(op, UpdateBulletOp):
        bullets_, pos = _find_bullet(data, op.bullet_id, i)
        _merge(bullets_[pos], op.fields, ("id",), i)
    elif isinstance(op, DeleteBulletOp):
        bullets_, pos = _find_bullet(data, op.bullet_id, i)
        bullets_.pop(pos)
    elif isinstance(op, MoveEntryOp):
        _, entries, pos = _find_entry(data, op.entry_id, i)
        _move(entries, pos, op.to_index, "section", i)
    elif isinstance(op, MoveBulletOp):
        bullets_, pos = _find_bullet(data, op.bullet_id, i)
        _move(bullets_, pos, op.to_index, "entry", i)


def apply_ops(profile: MasterProfile, ops: list[ProfileOp]) -> MasterProfile:
    """Return a new validated profile with ``ops`` applied in order; the input is untouched.

    Raises :class:`ProfileOpError` naming the failing op. All-or-nothing: the caller only
    persists the returned profile.
    """
    data: dict[str, Any] = profile.model_dump(mode="python")
    for i, op in enumerate(ops):
        _apply_one(data, op, i)
        try:
            MasterProfile.model_validate(data)
        except ValidationError as exc:
            first = exc.errors(include_url=False, include_context=False, include_input=False)[0]
            where = ".".join(str(p) for p in first["loc"])
            raise ProfileOpError(i, f"invalid result at {where}: {first['msg']}") from exc
    return MasterProfile.model_validate(data)
