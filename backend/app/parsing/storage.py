"""Encrypted-at-rest storage for uploaded resume files.

Files are Fernet-encrypted with the shared key setup in :mod:`app.core.crypto` (primary key
``RT_FERNET_KEY``, old keys ``RT_FERNET_OLD_KEYS`` accepted for decryption during rotation, or
an auto-generated dev key file outside the storage directory). The same key encrypts the
sensitive database columns (``app.db.types``). ``scripts/rotate_fernet_key.py`` re-encrypts
both with the primary key.
"""

import os
import re
import uuid
from pathlib import Path

from cryptography.fernet import InvalidToken, MultiFernet

from app.core.config import get_settings
from app.core.crypto import (
    DecryptError,
    FernetConfigError,
    get_fernets,
    validate_key_config,
    write_temp,
)

__all__ = [
    "FernetConfigError",
    "UploadDecryptError",
    "UploadNotFoundError",
    "delete_all",
    "delete_upload",
    "get_fernets",
    "load_upload",
    "save_upload",
    "upload_size",
    "uploads_dir",
    "validate_key_config",
    "write_private",
]

_ID_RE = re.compile(r"^[0-9a-f]{32}$")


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
    if not _ID_RE.match(upload_id):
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
    if not _ID_RE.match(upload_id):
        raise UploadNotFoundError(upload_id)
    try:
        return (_uploads_dir() / f"{upload_id}.bin").stat().st_size
    except FileNotFoundError as exc:
        raise UploadNotFoundError(upload_id) from exc


def delete_upload(upload_id: str) -> bool:
    """Delete one stored upload; return whether a file was removed."""
    if not _ID_RE.match(upload_id):
        return False
    path = _uploads_dir() / f"{upload_id}.bin"
    existed = path.exists()
    path.unlink(missing_ok=True)
    return existed


def delete_all() -> int:
    """Delete every stored upload (the key is kept). Return how many were removed."""
    removed = 0
    for path in _uploads_dir().glob("*.bin"):
        path.unlink(missing_ok=True)
        removed += 1
    return removed
