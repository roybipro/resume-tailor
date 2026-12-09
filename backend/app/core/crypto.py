"""The app's one Fernet key setup, shared by encrypted upload files and encrypted DB columns.

Data is encrypted with ``settings.fernet_key`` (the primary key). During key rotation
``settings.fernet_old_keys`` are also accepted for decryption (``MultiFernet``); the script
``scripts/rotate_fernet_key.py`` re-encrypts stored files and DB columns with the primary key.

If no key is configured, a dev key is generated once into a key file *outside* the storage
directory (``RT_FERNET_KEY_FILE``, default ``~/.config/resume-tailor/fernet.key``, mode 0600).
A legacy ``{storage_dir}/.fernet.key`` is still used if present (with a warning). Set
``RT_REQUIRE_FERNET_KEY=true`` to forbid auto-generation. Key material is never logged.

Losing the key makes every encrypted file and column unreadable: back it up.
"""

import json
import logging
import os
import threading
import uuid
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from app.core.config import get_settings

logger = logging.getLogger(__name__)

LEGACY_KEY_FILE = ".fernet.key"
_warned: set[str] = set()
_cache_lock = threading.Lock()
_cache: tuple[object, tuple[Fernet, MultiFernet]] | None = None


class FernetConfigError(RuntimeError):
    """The encryption key configuration is invalid or missing (never contains key material)."""


class DecryptError(Exception):
    """Stored data exists but cannot be decrypted: the configured key(s) do not match it."""


class ColumnDecryptError(DecryptError):
    """An encrypted database value cannot be decrypted with the configured key(s)."""


def _warn_once(key: str, message: str, *args: object) -> None:
    if key not in _warned:
        _warned.add(key)
        logger.warning(message, *args)


def write_temp(directory: Path, name: str, data: bytes) -> Path:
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


def key_file_path() -> Path:
    configured = get_settings().fernet_key_file
    if configured:
        return Path(configured).expanduser()
    base = os.environ.get("XDG_CONFIG_HOME")
    root = Path(base) if base else Path.home() / ".config"
    return root / "resume-tailor" / "fernet.key"


def _primary_key_value() -> str | None:
    key = get_settings().fernet_key
    return key.get_secret_value() if key else None


def _old_keys_raw() -> str:
    return get_settings().fernet_old_keys.get_secret_value()


def _db_has_encrypted_data() -> bool:
    """Whether the configured database holds Fernet tokens.

    An unreachable database fails closed: generating a key now could orphan data that becomes
    readable again once the database is back."""
    from sqlalchemy.exc import OperationalError

    from app.db.encrypted_data import has_encrypted_values
    from app.db.session import engine

    try:
        with engine.connect() as conn:
            return has_encrypted_values(conn)
    except OperationalError as exc:
        raise FernetConfigError(
            "RT_FERNET_KEY is not set and the dev key file is missing, and the database could "
            "not be checked for encrypted data. Start the database (or set RT_FERNET_KEY) and "
            "retry; no key was generated."
        ) from exc


def encrypted_data_exists() -> bool:
    """Any stored upload file or encrypted database value (so a new key would orphan it)."""
    uploads = Path(get_settings().storage_dir) / "uploads"
    if uploads.is_dir() and any(uploads.glob("*.bin")):
        return True
    return _db_has_encrypted_data()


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
    if encrypted_data_exists():  # checked once: the key file exists from here on
        raise FernetConfigError(
            "RT_FERNET_KEY is not set and the dev key file is missing, but encrypted data "
            "exists (uploads or database columns). A new key would make it unreadable. "
            "Restore the original key (RT_FERNET_KEY, or the key file at the configured "
            "RT_FERNET_KEY_FILE path) instead of generating a new one."
        )
    key_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    key = Fernet.generate_key()
    tmp = write_temp(key_path.parent, key_path.name, key)
    try:
        os.link(tmp, key_path)
    except FileExistsError:
        return key_path.read_bytes().strip()  # another process won the race
    finally:
        tmp.unlink(missing_ok=True)
    logger.warning(
        "RT_FERNET_KEY is not set; generated a local dev key file at %s. "
        "Set RT_FERNET_KEY for real deployments and back this key up: losing it makes "
        "stored uploads and encrypted database columns unreadable.",
        key_path,
    )
    return key


def parse_old_keys(raw: str) -> list[str]:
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


def _legacy_path() -> Path:
    return Path(get_settings().storage_dir) / LEGACY_KEY_FILE


def _primary_key() -> Fernet:
    settings = get_settings()
    configured = _primary_key_value()
    if configured:
        return _make_fernet(configured, "RT_FERNET_KEY")
    if settings.require_fernet_key:
        raise FernetConfigError(
            "RT_REQUIRE_FERNET_KEY is set but RT_FERNET_KEY is empty. Set RT_FERNET_KEY to a "
            "Fernet key (see README, 'Encryption key')."
        )
    key_path = key_file_path()
    legacy = _legacy_path()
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


def _stat_sig(path: Path) -> tuple[int, int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_ino, st.st_mtime_ns, st.st_size)


def _config_signature() -> object:
    """Everything the key setup depends on, so the cached Fernets follow any change."""
    settings = get_settings()
    sig: tuple[object, ...] = (
        _primary_key_value(),
        _old_keys_raw(),
        settings.require_fernet_key,
    )
    if not _primary_key_value():
        key_path, legacy = key_file_path(), _legacy_path()
        sig += (str(key_path), _stat_sig(key_path), str(legacy), _stat_sig(legacy))
    return sig


def get_fernets() -> tuple[Fernet, MultiFernet]:
    """Return ``(primary, multi)``; ``multi`` decrypts with all keys, encrypts with primary.

    The result is cached until the key configuration (settings or key file) changes, because
    every encrypted DB value goes through it.
    """
    global _cache
    sig = _config_signature()
    with _cache_lock:
        if _cache is not None and _cache[0] == sig:
            return _cache[1]
    primary = _primary_key()
    old = [
        _make_fernet(k, f"RT_FERNET_OLD_KEYS entry {i + 1}")
        for i, k in enumerate(parse_old_keys(_old_keys_raw()))
    ]
    result = (primary, MultiFernet([primary, *old]))
    with _cache_lock:
        _cache = (_config_signature(), result)  # re-read: the key file may have just appeared
    return result


def multi_fernet() -> MultiFernet:
    return get_fernets()[1]


def validate_key_config() -> None:
    """Fail fast (at startup) on a bad key setup, without creating any key file."""
    settings = get_settings()
    parse_old_keys(_old_keys_raw())
    if _primary_key_value() or settings.require_fernet_key:
        get_fernets()
    else:
        for i, k in enumerate(parse_old_keys(_old_keys_raw())):
            _make_fernet(k, f"RT_FERNET_OLD_KEYS entry {i + 1}")


def encrypt_str(value: str) -> str:
    """Encrypt ``value`` (UTF-8) to an ASCII Fernet token with the primary key."""
    return multi_fernet().encrypt(value.encode("utf-8")).decode("ascii")


def decrypt_str(token: str) -> str:
    """Decrypt a token from :func:`encrypt_str`; raise :class:`ColumnDecryptError` on mismatch."""
    try:
        return multi_fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeError) as exc:
        raise ColumnDecryptError(
            "An encrypted database value could not be decrypted: the encryption key "
            "(RT_FERNET_KEY / RT_FERNET_OLD_KEYS) does not match the one it was saved with."
        ) from exc
