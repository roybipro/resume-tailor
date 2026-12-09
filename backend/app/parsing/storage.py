"""Encrypted-at-rest storage for uploaded resume files.

Files are Fernet-encrypted with the shared key setup in :mod:`app.core.crypto` (primary key
``RT_FERNET_KEY``, old keys ``RT_FERNET_OLD_KEYS`` accepted for decryption during rotation, or
an auto-generated dev key file outside the storage directory). The same key encrypts the
sensitive database columns (``app.db.types``). ``scripts/rotate_fernet_key.py`` re-encrypts
both with the primary key.
"""

import logging
import os
import re
import time
import uuid
from collections.abc import Iterable
from pathlib import Path

from cryptography.fernet import InvalidToken, MultiFernet
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.crypto import (
    DecryptError,
    FernetConfigError,
    get_fernets,
    validate_key_config,
    write_temp,
)
from app.db.models import Upload

__all__ = [
    "FernetConfigError",
    "UploadDecryptError",
    "UploadNotFoundError",
    "delete_upload",
    "delete_uploads",
    "get_fernets",
    "load_upload",
    "save_upload",
    "sweep_orphan_uploads",
    "upload_size",
    "uploads_dir",
    "validate_key_config",
    "write_private",
]

_ID_RE = re.compile(r"[0-9a-f]{32}")
logger = logging.getLogger(__name__)


class UploadNotFoundError(Exception):
    """No stored upload with that ID."""


class UploadDecryptError(DecryptError):
    """The upload exists but cannot be decrypted: the configured key(s) do not match it."""


def _storage_dir() -> Path:
    path = Path(get_settings().storage_dir)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _uploads_dir() -> Path:
    path = _storage_dir() / "uploads"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _write_private(path: Path, data: bytes) -> None:
    """Atomically write ``data`` to ``path`` (mode 0600), replacing any existing file."""
    tmp = write_temp(path.parent, path.name, data)
    try:
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _fernet() -> MultiFernet:
    return get_fernets()[1]


def uploads_dir() -> Path:
    """Directory holding the encrypted ``*.bin`` upload files."""
    return _uploads_dir()


write_private = _write_private


def save_upload(data: bytes) -> str:
    """Encrypt and store ``data``; return an opaque upload ID."""
    upload_id = uuid.uuid4().hex
    _write_private(_uploads_dir() / f"{upload_id}.bin", _fernet().encrypt(data))
    return upload_id


def load_upload(upload_id: str) -> bytes:
    """Return the decrypted bytes for ``upload_id`` or raise :class:`UploadNotFoundError`.

    Raises :class:`UploadDecryptError` if the file exists but no configured key opens it.
    """
    if not _ID_RE.fullmatch(upload_id):
        raise UploadNotFoundError(upload_id)
    path = _uploads_dir() / f"{upload_id}.bin"
    try:
        token = path.read_bytes()
    except FileNotFoundError as exc:
        raise UploadNotFoundError(upload_id) from exc
    try:
        return _fernet().decrypt(token)
    except InvalidToken as exc:
        raise UploadDecryptError(upload_id) from exc


def upload_size(upload_id: str) -> int:
    """Stored (encrypted) size in bytes of ``upload_id``; raises :class:`UploadNotFoundError`."""
    if not _ID_RE.fullmatch(upload_id):
        raise UploadNotFoundError(upload_id)
    try:
        return (_uploads_dir() / f"{upload_id}.bin").stat().st_size
    except FileNotFoundError as exc:
        raise UploadNotFoundError(upload_id) from exc


def delete_upload(upload_id: str) -> bool:
    """Delete one stored upload; return whether a file was removed."""
    if not _ID_RE.fullmatch(upload_id):
        return False
    path = _uploads_dir() / f"{upload_id}.bin"
    existed = path.exists()
    path.unlink(missing_ok=True)
    return existed


def delete_uploads(upload_ids: Iterable[str]) -> int:
    """Delete exactly the stored files for ``upload_ids`` (the key is kept); return how many.

    Used by ``DELETE /me`` with the IDs of the user's ``Upload`` rows, so a file no row of the
    user references is never removed here (stale ``.tmp`` files and unreferenced uploads are
    left to :func:`sweep_orphan_uploads`).
    """
    return sum(delete_upload(upload_id) for upload_id in upload_ids)


def sweep_orphan_uploads(
    session: Session | None = None, *, ttl_hours: float | None = None, now: float | None = None
) -> int:
    """Delete upload files that have no ``uploads`` row and are older than ``ttl_hours``.

    ``/profiles/parse`` stores the file before the user commits a profile, so a parse that is
    never committed leaves an encrypted file behind. Young files are kept (a commit may still
    be coming). ``ttl_hours`` defaults to ``RT_UPLOAD_ORPHAN_TTL_HOURS``; a value <= 0 disables
    the sweep. Without ``session`` a short-lived one is opened, and only when there is an old
    file to check. Returns how many files were removed.
    """
    ttl = get_settings().upload_orphan_ttl_hours if ttl_hours is None else ttl_hours
    if ttl <= 0:
        return 0
    cutoff = (time.time() if now is None else now) - ttl * 3600
    old: dict[str, Path] = {}
    for path in _uploads_dir().glob("*.bin"):
        try:
            if _ID_RE.fullmatch(path.stem) and path.stat().st_mtime < cutoff:
                old[path.stem] = path
        except FileNotFoundError:
            continue
    if not old:
        return 0
    if session is None:
        from app.db.session import SessionLocal

        with SessionLocal() as own:
            return _delete_unreferenced(own, old)
    return _delete_unreferenced(session, old)


def _delete_unreferenced(session: Session, old: dict[str, Path]) -> int:
    known = set(session.scalars(select(Upload.id).where(Upload.id.in_(list(old)))))
    removed = 0
    for upload_id, path in old.items():
        if upload_id in known:
            continue
        path.unlink(missing_ok=True)
        removed += 1
    if removed:
        logger.info("removed %d orphaned upload file(s)", removed)
    return removed
