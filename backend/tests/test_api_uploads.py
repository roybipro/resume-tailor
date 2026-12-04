import os
import stat
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from httpx import Response

from app.core.config import get_settings
from app.parsing import storage
from app.schemas.profile import MasterProfile
from tests.conftest import FIXTURES

PDF = FIXTURES / "resume_sample.pdf"
DOCX = FIXTURES / "resume_sample.docx"
DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _post(client: TestClient, data: bytes, name: str, content_type: str) -> Response:
    return client.post("/profiles/parse", files={"file": (name, data, content_type)})


@pytest.mark.parametrize(("path", "content_type"), [(PDF, "application/pdf"), (DOCX, DOCX_TYPE)])
def test_parse_upload_returns_profile(
    client: TestClient, path: Path, content_type: str, isolated_storage: Path
) -> None:
    response = client.post(
        "/profiles/parse", files={"file": (path.name, path.read_bytes(), content_type)}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["warnings"] == []
    profile = MasterProfile.model_validate(body["profile"])
    assert profile.basics.name == "Alex Rivera"
    assert len(profile.experience) == 2 and len(profile.projects) == 3
    assert profile.missing_ids() == []
    assert storage.load_upload(body["upload_id"]) == path.read_bytes()
    assert list(isolated_storage.rglob("*.bin"))


def test_too_large_is_413_and_nothing_stored(client: TestClient, isolated_storage: Path) -> None:
    limit = get_settings().max_upload_mb * 1024 * 1024
    data = b"%PDF-" + b"0" * (limit - 4)  # exactly limit + 1 bytes
    assert len(data) == limit + 1
    response = _post(client, data, "big.pdf", "application/pdf")
    assert response.status_code == 413
    assert not list(isolated_storage.rglob("*.bin"))


def test_exactly_at_limit_is_not_413(client: TestClient) -> None:
    limit = get_settings().max_upload_mb * 1024 * 1024
    response = _post(client, b"%PDF-" + b"0" * (limit - 5), "edge.pdf", "application/pdf")
    assert response.status_code == 422  # passes the size check, then fails as a corrupt PDF


def test_huge_content_length_is_rejected_early(client: TestClient) -> None:
    limit = get_settings().max_upload_mb * 1024 * 1024
    response = client.post(
        "/profiles/parse",
        files={"file": ("big.pdf", b"%PDF-" + b"0" * (limit + 200_000), "application/pdf")},
    )
    assert response.status_code == 413


def test_text_renamed_pdf_is_415(client: TestClient) -> None:
    response = _post(client, b"just plain text", "resume.pdf", "application/pdf")
    assert response.status_code == 415


def test_corrupt_pdf_is_422(client: TestClient) -> None:
    response = _post(client, b"%PDF-1.7\ngarbage garbage", "resume.pdf", "application/pdf")
    assert response.status_code == 422
    assert "detail" in response.json()


def test_missing_file_field_is_422(client: TestClient) -> None:
    assert client.post("/profiles/parse").status_code == 422


def test_storage_round_trip_is_encrypted(isolated_storage: Path) -> None:
    plaintext = b"%PDF- secret resume content " * 20
    upload_id = storage.save_upload(plaintext)
    files = list((isolated_storage / "uploads").glob("*.bin"))
    assert [f.stem for f in files] == [upload_id]
    stored = files[0].read_bytes()
    assert stored != plaintext and b"secret resume content" not in stored
    assert storage.load_upload(upload_id) == plaintext
    assert stat.S_IMODE(os.stat(files[0]).st_mode) == 0o600


def test_key_file_is_generated_private_and_reused(
    isolated_storage: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level("WARNING"):
        first = storage.save_upload(b"one")
    key_path = isolated_storage / ".fernet.key"
    assert stat.S_IMODE(os.stat(key_path).st_mode) == 0o600
    key = key_path.read_bytes()
    assert key.decode() not in caplog.text
    assert "RT_FERNET_KEY" in caplog.text
    second = storage.save_upload(b"two")
    assert key_path.read_bytes() == key
    assert storage.load_upload(first) == b"one" and storage.load_upload(second) == b"two"


def test_configured_key_is_used(monkeypatch: pytest.MonkeyPatch, isolated_storage: Path) -> None:
    from cryptography.fernet import Fernet

    key = Fernet.generate_key().decode()
    monkeypatch.setenv("RT_FERNET_KEY", key)
    get_settings.cache_clear()
    upload_id = storage.save_upload(b"data")
    assert not (isolated_storage / ".fernet.key").exists()
    stored = next((isolated_storage / "uploads").glob("*.bin")).read_bytes()
    assert Fernet(key.encode()).decrypt(stored) == b"data"
    assert storage.load_upload(upload_id) == b"data"


def test_load_rejects_bad_ids_and_unknown_uploads() -> None:
    for bad in ("../../etc/passwd", "nope", "0" * 32, ""):
        with pytest.raises(storage.UploadNotFoundError):
            storage.load_upload(bad)


def test_delete_all_removes_uploads_only(isolated_storage: Path) -> None:
    ids = [storage.save_upload(b"x"), storage.save_upload(b"y")]
    assert storage.delete_all() == 2
    for upload_id in ids:
        with pytest.raises(storage.UploadNotFoundError):
            storage.load_upload(upload_id)
    assert (isolated_storage / ".fernet.key").exists()
