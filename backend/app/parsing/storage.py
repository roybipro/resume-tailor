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


def _write_private(path: Path, data: bytes, *, exclusive: bool = False) -> None:
    """Write ``data`` to ``path`` with mode 0600, atomically unless ``exclusive``."""
    if exclusive:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        return
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
    tmp.replace(path)


def _fernet() -> Fernet:
    configured = get_settings().fernet_key
    if configured:
        return Fernet(configured.encode("ascii"))
    key_path = _storage_dir() / _KEY_FILE
    try:
        _write_private(key_path, Fernet.generate_key(), exclusive=True)
        logger.warning(
            "RT_FERNET_KEY is not set; generated a local key file at %s. "
            "Set RT_FERNET_KEY for real deployments and back this key up: losing it makes "
            "stored uploads unreadable.",
            key_path,
        )
    except FileExistsError:
        pass
    return Fernet(key_path.read_bytes().strip())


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


def delete_all() -> int:
    """Delete every stored upload (the key file is kept). Return how many were removed."""
    removed = 0
    for path in _uploads_dir().glob("*.bin"):
        path.unlink(missing_ok=True)
        removed += 1
    return removed
