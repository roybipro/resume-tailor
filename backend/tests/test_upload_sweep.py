"""Orphan sweep: stored upload files with no ``uploads`` row, older than the TTL, are deleted."""

import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models import LOCAL_USER_ID, Upload
from app.main import create_app
from app.parsing import storage


def _age(upload_id: str, hours: float) -> None:
    path = storage.uploads_dir() / f"{upload_id}.bin"
    old = time.time() - hours * 3600
    os.utime(path, (old, old))


def _exists(upload_id: str) -> bool:
    return (storage.uploads_dir() / f"{upload_id}.bin").exists()


@pytest.mark.db
def test_sweep_removes_only_old_orphans(db_session: Session) -> None:
    orphan_old = storage.save_upload(b"a")
    orphan_young = storage.save_upload(b"b")
    kept_old = storage.save_upload(b"c")
    db_session.add(Upload(id=kept_old, user_id=LOCAL_USER_ID, filename="r.pdf", size=1))
    db_session.flush()
    _age(orphan_old, 48)
    _age(kept_old, 48)
    _age(orphan_young, 1)
    (storage.uploads_dir() / "not-an-upload.bin").write_bytes(b"x")  # foreign file: ignored
    _age("not-an-upload", 99)

    assert storage.sweep_orphan_uploads(db_session, ttl_hours=24) == 1
    assert not _exists(orphan_old)
    assert _exists(orphan_young) and _exists(kept_old)
    assert (storage.uploads_dir() / "not-an-upload.bin").exists()
    assert storage.sweep_orphan_uploads(db_session, ttl_hours=24) == 0  # idempotent


@pytest.mark.db
def test_sweep_default_ttl_comes_from_settings(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    upload_id = storage.save_upload(b"a")
    _age(upload_id, 3)
    assert storage.sweep_orphan_uploads(db_session) == 0  # default 24 h
    monkeypatch.setenv("RT_UPLOAD_ORPHAN_TTL_HOURS", "2")
    get_settings.cache_clear()
    assert storage.sweep_orphan_uploads(db_session) == 1


def test_sweep_disabled_with_non_positive_ttl(monkeypatch: pytest.MonkeyPatch) -> None:
    upload_id = storage.save_upload(b"a")
    _age(upload_id, 999)
    assert storage.sweep_orphan_uploads(ttl_hours=0) == 0
    assert _exists(upload_id)


def test_sweep_without_old_files_never_touches_the_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage.save_upload(b"fresh")

    def boom() -> object:
        raise AssertionError("database used")

    monkeypatch.setattr("app.db.session.SessionLocal", boom)
    assert storage.sweep_orphan_uploads(ttl_hours=24) == 0


@pytest.mark.db
def test_startup_runs_the_sweep(migrated_db: None) -> None:
    orphan = storage.save_upload(b"a")
    _age(orphan, 100)
    with TestClient(create_app()):
        pass
    assert not _exists(orphan)


def test_startup_survives_a_failing_sweep(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail() -> int:
        raise RuntimeError("db down")

    monkeypatch.setattr(storage, "sweep_orphan_uploads", fail)
    with TestClient(create_app()) as c:
        assert c.get("/health").status_code in (200, 503)


@pytest.mark.db
def test_sweep_script(
    migrated_db: None, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    import runpy
    import sys

    orphan = storage.save_upload(b"a")
    _age(orphan, 100)
    script = Path(__file__).resolve().parent.parent / "scripts" / "sweep_uploads.py"
    argv = sys.argv
    try:
        sys.argv = [str(script), "--dry-run"]
        with pytest.raises(SystemExit) as dry:
            runpy.run_path(str(script), run_name="__main__")
        assert dry.value.code == 0 and _exists(orphan)
        sys.argv = [str(script)]
        with pytest.raises(SystemExit):
            runpy.run_path(str(script), run_name="__main__")
    finally:
        sys.argv = argv
    assert not _exists(orphan)
    assert "removed 1" in capsys.readouterr().out
