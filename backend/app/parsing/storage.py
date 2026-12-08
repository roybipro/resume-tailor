"""Encrypted-at-rest storage for uploaded resume files.

Files are Fernet-encrypted with ``settings.fernet_key`` (the primary key). During key rotation
``settings.fernet_old_keys`` are also accepted for decryption (``MultiFernet``); the script
``scripts/rotate_fernet_key.py`` re-encrypts stored files with the primary key.

If no key is configured, a dev key is generated once into a key file *outside* the storage
directory (``RT_FERNET_KEY_FILE``, default ``~/.config/resume-tailor/fernet.key``, mode 0600).
A legacy ``{storage_dir}/.fernet.key`` is still used if present (with a warning). Set
``RT_REQUIRE_FERNET_KEY=true`` to forbid auto-generation. Key material is never logged.
"""

import json
import logging
import os
import re
import uuid
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from app.core.config import get_settings

logger = logging.getLogger(__name__)

_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_LEGACY_KEY_FILE = ".fernet.key"
_warned: set[str] = set()


class UploadNotFoundError(Exception):
    """No stored upload with that ID."""


class UploadDecryptError(Exception):
    """The upload exists but cannot be decrypted: the configured key(s) do not match it."""


class FernetConfigError(RuntimeError):
    """The encryption key configuration is invalid or missing (never contains key material)."""


def _warn_once(key: str, message: str, *args: object) -> None:
    if key not in _warned:
        _warned.add(key)
        logger.warning(message, *args)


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


def _key_file_path() -> Path:
    configured = get_settings().fernet_key_file
    if configured:
        return Path(configured).expanduser()
    base = os.environ.get("XDG_CONFIG_HOME")
    root = Path(base) if base else Path.home() / ".config"
    return root / "resume-tailor" / "fernet.key"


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
    key_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    key = Fernet.generate_key()
    tmp = _write_temp(key_path.parent, key_path.name, key)
    try:
        os.link(tmp, key_path)
    except FileExistsError:
        return key_path.read_bytes().strip()  # another process won the race
    finally:
        tmp.unlink(missing_ok=True)
    logger.warning(
        "RT_FERNET_KEY is not set; generated a local dev key file at %s. "
        "Set RT_FERNET_KEY for real deployments and back this key up: losing it makes "
        "stored uploads unreadable.",
        key_path,
    )
    return key


def _parse_old_keys(raw: str) -> list[str]:
    raw = raw.strip()
    if not raw:
        return []
    if raw.startswith("["):
        try:
            parsed = json.loads(raw)
        except ValueError as exc:
            raise FernetConfigError(
                "RT_FERNET_OLD_KEYS is not valid JSON or a comma list."
            ) from exc
        if not isinstance(parsed, list) or not all(isinstance(k, str) for k in parsed):
            raise FernetConfigError("RT_FERNET_OLD_KEYS must be a JSON list of strings.")
        return [k.strip() for k in parsed if k.strip()]
    return [k.strip() for k in raw.split(",") if k.strip()]


def _make_fernet(key: str | bytes, label: str) -> Fernet:
    try:
        return Fernet(key if isinstance(key, bytes) else key.encode("ascii"))
    except (ValueError, TypeError):  # never include the key (or exc text) in the message
        raise FernetConfigError(
            f"{label} is not a valid Fernet key (expected 32 url-safe base64-encoded bytes; "
            "generate one with Fernet.generate_key())."
        ) from None


def _primary_key() -> Fernet:
    settings = get_settings()
    if settings.fernet_key:
        return _make_fernet(settings.fernet_key, "RT_FERNET_KEY")
    if settings.require_fernet_key:
        raise FernetConfigError(
            "RT_REQUIRE_FERNET_KEY is set but RT_FERNET_KEY is empty. Set RT_FERNET_KEY to a "
            "Fernet key (see README, 'Encryption key')."
        )
    key_path = _key_file_path()
    legacy = Path(settings.storage_dir) / _LEGACY_KEY_FILE
    if not key_path.exists() and legacy.is_file():
        _warn_once(
            f"legacy:{legacy}",
            "Using legacy key file %s, which sits next to the encrypted uploads. Move its "
            "contents into RT_FERNET_KEY (or to %s) and delete the legacy file; it is not "
            "moved automatically.",
            legacy,
            key_path,
        )
        return _make_fernet(legacy.read_bytes().strip(), "The legacy key file")
    return _make_fernet(_load_or_create_key(key_path), "The Fernet key file")


def get_fernets() -> tuple[Fernet, MultiFernet]:
    """Return ``(primary, multi)``; ``multi`` decrypts with all keys, encrypts with primary."""
    primary = _primary_key()
    old = [
        _make_fernet(k, f"RT_FERNET_OLD_KEYS entry {i + 1}")
        for i, k in enumerate(_parse_old_keys(get_settings().fernet_old_keys))
    ]
    return primary, MultiFernet([primary, *old])


def _fernet() -> MultiFernet:
    return get_fernets()[1]


def validate_key_config() -> None:
    """Fail fast (at startup) on a bad key setup, without creating any key file."""
    settings = get_settings()
    _parse_old_keys(settings.fernet_old_keys)
    if settings.fernet_key or settings.require_fernet_key:
        get_fernets()
    else:
        for i, k in enumerate(_parse_old_keys(settings.fernet_old_keys)):
            _make_fernet(k, f"RT_FERNET_OLD_KEYS entry {i + 1}")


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
