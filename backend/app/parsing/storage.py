"""Encrypted-at-rest storage for uploaded resume files.

Files are Fernet-encrypted with ``settings.fernet_key``. If no key is configured, one is
generated once into ``{storage_dir}/.fernet.key`` (mode 0600) so a local install works out of
the box; set ``RT_FERNET_KEY`` in production. The key is never logged.
"""

import logging
import os
import re
import uuid
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from app.core.config import get_settings

logger = logging.getLogger(__name__)

_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_KEY_FILE = ".fernet.key"


class UploadNotFoundError(Exception):
    """No stored upload with that ID (or it cannot be decrypted with the current key)."""


def _storage_dir() -> Path:
    path = Path(get_settings().storage_dir)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _uploads_dir() -> Path:
    path = _storage_dir() / "uploads"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _write_temp(directory: Path, name: str, data: bytes) -> Path:
    """Write ``data`` fully to a new 0600 temp file next to ``name`` and fsync it."""
    tmp = directory / f".{name}.{uuid.uuid4().hex}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return tmp


def _write_private(path: Path, data: bytes) -> None:
    """Atomically write ``data`` to ``path`` (mode 0600), replacing any existing file."""
    tmp = _write_temp(path.parent, path.name, data)
    try:
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _load_or_create_key(key_path: Path) -> bytes:
    """Return the local key, creating it atomically on first use.

    The key is written in full to a private temp file, then published with ``os.link``,
    which fails if ``key_path`` exists. So readers never see a partial key, and when two
    processes race, both end up using the one key that won.
    """
    try:
        return key_path.read_bytes().strip()
    except FileNotFoundError:
        pass
    key = Fernet.generate_key()
    tmp = _write_temp(key_path.parent, key_path.name, key)
    try:
        os.link(tmp, key_path)
    except FileExistsError:
        return key_path.read_bytes().strip()  # another process won the race
    finally:
        tmp.unlink(missing_ok=True)
    logger.warning(
        "RT_FERNET_KEY is not set; generated a local key file at %s. "
        "Set RT_FERNET_KEY for real deployments and back this key up: losing it makes "
        "stored uploads unreadable.",
        key_path,
    )
    return key


def _fernet() -> Fernet:
    configured = get_settings().fernet_key
    if configured:
        return Fernet(configured.encode("ascii"))
    return Fernet(_load_or_create_key(_storage_dir() / _KEY_FILE))


def save_upload(data: bytes) -> str:
    """Encrypt and store ``data``; return an opaque upload ID."""
    upload_id = uuid.uuid4().hex
    _write_private(_uploads_dir() / f"{upload_id}.bin", _fernet().encrypt(data))
    return upload_id


def load_upload(upload_id: str) -> bytes:
    """Return the decrypted bytes for ``upload_id`` or raise :class:`UploadNotFoundError`."""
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
        raise UploadNotFoundError(upload_id) from exc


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
    """Delete every stored upload (the key file is kept). Return how many were removed."""
    removed = 0
    for path in _uploads_dir().glob("*.bin"):
        path.unlink(missing_ok=True)
        removed += 1
    return removed
