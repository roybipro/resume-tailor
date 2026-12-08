"""Fernet key handling: rotation, key file location, legacy key, require flag, errors."""

import importlib.util
import os
import stat
import sys
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.main import create_app
from app.parsing import storage


def _set(monkeypatch: pytest.MonkeyPatch, **env: str) -> None:
    for name, value in env.items():
        monkeypatch.setenv(f"RT_{name}", value)
    get_settings.cache_clear()


def _rotate_module():  # type: ignore[no-untyped-def]
    path = Path(__file__).resolve().parents[1] / "scripts" / "rotate_fernet_key.py"
    spec = importlib.util.spec_from_file_location("rotate_fernet_key", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["rotate_fernet_key"] = module
    spec.loader.exec_module(module)
    return module


def test_old_key_still_decrypts(monkeypatch: pytest.MonkeyPatch) -> None:
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    _set(monkeypatch, FERNET_KEY=old)
    upload_id = storage.save_upload(b"data")
    _set(monkeypatch, FERNET_KEY=new, FERNET_OLD_KEYS=old)
    assert storage.load_upload(upload_id) == b"data"
    new_id = storage.save_upload(b"fresh")
    stored = (storage.uploads_dir() / f"{new_id}.bin").read_bytes()
    assert Fernet(new.encode()).decrypt(stored) == b"fresh"  # encrypts with primary only


def test_old_keys_json_list_and_comma_list(monkeypatch: pytest.MonkeyPatch) -> None:
    a, b, new = (Fernet.generate_key().decode() for _ in range(3))
    _set(monkeypatch, FERNET_KEY=b)
    upload_id = storage.save_upload(b"x")
    _set(monkeypatch, FERNET_KEY=new, FERNET_OLD_KEYS=f'["{a}", "{b}"]')
    assert storage.load_upload(upload_id) == b"x"
    _set(monkeypatch, FERNET_OLD_KEYS=f"{a}, {b}")
    assert storage.load_upload(upload_id) == b"x"


def test_wrong_key_is_decrypt_error_not_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    _set(monkeypatch, FERNET_KEY=Fernet.generate_key().decode())
    upload_id = storage.save_upload(b"data")
    _set(monkeypatch, FERNET_KEY=Fernet.generate_key().decode())
    with pytest.raises(storage.UploadDecryptError):
        storage.load_upload(upload_id)
    with pytest.raises(storage.UploadNotFoundError):
        storage.load_upload("0" * 32)


def test_api_maps_decrypt_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(_upload_id: str) -> bytes:
        raise storage.UploadDecryptError("x")

    app = create_app()

    @app.get("/_t")
    def _t() -> None:
        boom("x")

    response = TestClient(app, raise_server_exceptions=False).get("/_t")
    assert response.status_code == 500
    assert "does not match" in response.json()["detail"]


def test_invalid_keys_fail_at_startup_without_leaking(monkeypatch: pytest.MonkeyPatch) -> None:
    _set(monkeypatch, FERNET_KEY="not-a-secret-key-value")
    with pytest.raises(storage.FernetConfigError) as info:
        create_app()
    assert "not-a-secret-key-value" not in str(info.value)
    _set(monkeypatch, FERNET_KEY="", FERNET_OLD_KEYS="bad-old-key")
    with pytest.raises(storage.FernetConfigError) as info2:
        create_app()
    assert "bad-old-key" not in str(info2.value)


def test_key_file_outside_storage_is_private(
    isolated_storage: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level("WARNING"):
        storage.save_upload(b"x")
    key_path = isolated_storage.parent / "config" / "fernet.key"
    assert stat.S_IMODE(os.stat(key_path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(key_path.parent).st_mode) == 0o700
    assert not list(isolated_storage.rglob("*.key"))
    assert "RT_FERNET_KEY" in caplog.text and key_path.read_text().strip() not in caplog.text


def test_legacy_key_file_is_used_with_warning(
    isolated_storage: Path, caplog: pytest.LogCaptureFixture
) -> None:
    isolated_storage.mkdir(parents=True)
    legacy = isolated_storage / ".fernet.key"
    key = Fernet.generate_key()
    legacy.write_bytes(key)
    with caplog.at_level("WARNING"):
        upload_id = storage.save_upload(b"legacy")
    assert "legacy key file" in caplog.text
    assert not (isolated_storage.parent / "config" / "fernet.key").exists()
    assert legacy.read_bytes() == key  # not moved or deleted
    stored = (isolated_storage / "uploads" / f"{upload_id}.bin").read_bytes()
    assert Fernet(key).decrypt(stored) == b"legacy"


def test_require_flag(monkeypatch: pytest.MonkeyPatch, isolated_storage: Path) -> None:
    _set(monkeypatch, REQUIRE_FERNET_KEY="true")
    with pytest.raises(storage.FernetConfigError, match="RT_FERNET_KEY"):
        create_app()
    with pytest.raises(storage.FernetConfigError):
        storage.save_upload(b"x")
    assert not (isolated_storage.parent / "config").exists()
    _set(monkeypatch, FERNET_KEY=Fernet.generate_key().decode())
    create_app()
    storage.save_upload(b"x")


def test_rotation_script(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    _set(monkeypatch, FERNET_KEY=old)
    ids = {storage.save_upload(f"d{i}".encode()): f"d{i}".encode() for i in range(3)}
    _set(monkeypatch, FERNET_KEY=new, FERNET_OLD_KEYS=old)
    script = _rotate_module()

    before = {p: p.read_bytes() for p in storage.uploads_dir().glob("*.bin")}
    report = script.rotate_all(dry_run=True)
    assert (report.rotated, report.already_current, report.failed) == (3, 0, 0)
    assert {p: p.read_bytes() for p in storage.uploads_dir().glob("*.bin")} == before

    report = script.rotate_all()
    assert (report.rotated, report.already_current, report.failed) == (3, 0, 0)
    for path in storage.uploads_dir().glob("*.bin"):
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    # Readable with the new key alone.
    _set(monkeypatch, FERNET_OLD_KEYS="")
    for upload_id, data in ids.items():
        assert storage.load_upload(upload_id) == data

    again = script.rotate_all()  # idempotent
    assert (again.rotated, again.already_current, again.failed) == (0, 3, 0)
    assert script.main(["--skip-db"]) == 0
    assert "already current: 3" in capsys.readouterr().out


def test_rotation_reports_undecryptable_files(monkeypatch: pytest.MonkeyPatch) -> None:
    _set(monkeypatch, FERNET_KEY=Fernet.generate_key().decode())
    storage.save_upload(b"x")
    _set(monkeypatch, FERNET_KEY=Fernet.generate_key().decode())
    script = _rotate_module()
    assert script.rotate_all().failed == 1
    assert script.main(["--dry-run", "--skip-db"]) == 1
