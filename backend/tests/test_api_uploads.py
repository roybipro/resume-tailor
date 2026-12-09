import os
import stat
from collections.abc import Iterator
from pathlib import Path
from typing import Any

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
    key_path = isolated_storage.parent / "config" / "fernet.key"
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
    assert not (isolated_storage.parent / "config" / "fernet.key").exists()
    stored = next((isolated_storage / "uploads").glob("*.bin")).read_bytes()
    assert Fernet(key.encode()).decrypt(stored) == b"data"
    assert storage.load_upload(upload_id) == b"data"


def test_load_rejects_bad_ids_and_unknown_uploads() -> None:
    for bad in ("../../etc/passwd", "nope", "0" * 32, ""):
        with pytest.raises(storage.UploadNotFoundError):
            storage.load_upload(bad)


def test_delete_uploads_removes_only_the_given_files(isolated_storage: Path) -> None:
    ids = [storage.save_upload(b"x"), storage.save_upload(b"y")]
    unreferenced = storage.save_upload(b"z")
    assert storage.delete_uploads([*ids, "../../x", "0" * 32]) == 2
    assert storage.load_upload(unreferenced) == b"z"
    for upload_id in ids:
        with pytest.raises(storage.UploadNotFoundError):
            storage.load_upload(upload_id)
    assert (isolated_storage.parent / "config" / "fernet.key").exists()


# --- streamed (chunked) bodies: no Content-Length ----------------------------------------

_BOUNDARY = "testboundary7MA4YWxkTrZu0gW"


def _multipart_chunks(payload_size: int, chunk: int = 256 * 1024) -> Iterator[bytes]:
    yield (
        f"--{_BOUNDARY}\r\n"
        'Content-Disposition: form-data; name="file"; filename="big.pdf"\r\n'
        "Content-Type: application/pdf\r\n\r\n%PDF-"
    ).encode()
    sent = 0
    while sent < payload_size:
        size = min(chunk, payload_size - sent)
        sent += size
        yield b"0" * size
    yield f"\r\n--{_BOUNDARY}--\r\n".encode()


def _post_chunked(client: TestClient, chunks: Iterator[bytes]) -> Response:
    return client.post(
        "/profiles/parse",
        content=chunks,
        headers={"Content-Type": f"multipart/form-data; boundary={_BOUNDARY}"},
    )


def test_chunked_upload_over_limit_is_413(
    client: TestClient, isolated_storage: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.api import uploads

    def never(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the route must not run: the middleware rejects the body first")

    monkeypatch.setattr(uploads, "extract_text", never)
    limit = get_settings().max_upload_mb * 1024 * 1024
    sent_headers: list[dict[str, str]] = []
    client.event_hooks["request"] = [lambda req: sent_headers.append(dict(req.headers))]
    response = _post_chunked(client, _multipart_chunks(limit + 128 * 1024))
    assert "content-length" not in sent_headers[0]
    assert sent_headers[0].get("transfer-encoding") == "chunked"
    assert response.status_code == 413
    assert "MB limit" in response.json()["detail"]
    assert not list(isolated_storage.rglob("*.bin"))


def test_chunked_upload_under_limit_is_parsed(client: TestClient) -> None:
    data = PDF.read_bytes()

    def chunks() -> Iterator[bytes]:
        head = (
            f"--{_BOUNDARY}\r\n"
            'Content-Disposition: form-data; name="file"; filename="cv.pdf"\r\n'
            "Content-Type: application/pdf\r\n\r\n"
        ).encode()
        yield head
        for i in range(0, len(data), 1000):
            yield data[i : i + 1000]
        yield f"\r\n--{_BOUNDARY}--\r\n".encode()

    response = _post_chunked(client, chunks())
    assert response.status_code == 200
    assert response.json()["profile"]["basics"]["name"] == "Alex Rivera"


def test_middleware_stops_reading_once_over_limit() -> None:
    """Pure-ASGI check: the body is cut off mid-stream, and the app's own reply is replaced."""
    import anyio

    from app.core.limits import BodySizeLimitMiddleware

    chunk_count = 0
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        nonlocal chunk_count
        chunk_count += 1
        return {"type": "http.request", "body": b"x" * 100, "more_body": True}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    async def app(scope: Any, receive_: Any, send_: Any) -> None:
        try:
            while True:
                await receive_()
        except Exception as exc:  # like FastAPI: wrap body errors into a 400
            await send_({"type": "http.response.start", "status": 400, "headers": []})
            await send_({"type": "http.response.body", "body": b"bad"})
            raise RuntimeError("wrapped") from exc

    middleware = BodySizeLimitMiddleware(app, paths={"/up"}, max_bytes=lambda: 1000)
    scope = {"type": "http", "path": "/up", "headers": [], "method": "POST"}
    anyio.run(middleware, scope, receive, send)
    assert chunk_count == 11  # 1100 bytes > 1000: stopped right there
    assert sent[0]["status"] == 413
    assert all(m.get("status") != 400 for m in sent)


def test_middleware_ignores_other_paths() -> None:
    import anyio

    from app.core.limits import BodySizeLimitMiddleware

    seen: list[str] = []

    async def app(scope: Any, receive_: Any, send_: Any) -> None:
        message = await receive_()
        seen.append(message["body"].decode())

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"y" * 5000}

    async def send(message: dict[str, Any]) -> None:
        raise AssertionError("app sent nothing")

    middleware = BodySizeLimitMiddleware(app, paths={"/up"}, max_bytes=lambda: 10)
    scope = {"type": "http", "path": "/other", "headers": [], "method": "POST"}
    anyio.run(middleware, scope, receive, send)
    assert seen == ["y" * 5000]


# --- key file creation is atomic --------------------------------------------------------------


def test_key_file_is_published_complete_via_link(
    isolated_storage: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_link = os.link
    seen: list[tuple[bytes, int]] = []

    def checking_link(src: Any, dst: Any) -> None:
        # The temp file is complete and private before it becomes visible as the key.
        seen.append((Path(src).read_bytes(), stat.S_IMODE(os.stat(src).st_mode)))
        real_link(src, dst)

    monkeypatch.setattr(storage.os, "link", checking_link)
    upload_id = storage.save_upload(b"data")
    key = (isolated_storage.parent / "config" / "fernet.key").read_bytes()
    assert seen == [(key, 0o600)]
    assert len(key) == 44  # a full urlsafe-base64 Fernet key
    assert [
        p.name for p in (isolated_storage.parent / "config").iterdir() if p.name.endswith(".tmp")
    ] == []
    assert storage.load_upload(upload_id) == b"data"


def test_key_creation_race_uses_the_winning_key(
    isolated_storage: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cryptography.fernet import Fernet

    winner = Fernet.generate_key()
    real_link = os.link

    def racing_link(src: Any, dst: Any) -> None:
        Path(dst).write_bytes(winner)  # another process published its key first
        real_link(src, dst)  # -> FileExistsError

    monkeypatch.setattr(storage.os, "link", racing_link)
    upload_id = storage.save_upload(b"secret")
    assert (isolated_storage.parent / "config" / "fernet.key").read_bytes() == winner
    stored = (isolated_storage / "uploads" / f"{upload_id}.bin").read_bytes()
    assert Fernet(winner).decrypt(stored) == b"secret"
    assert [
        p.name for p in (isolated_storage.parent / "config").iterdir() if p.name.endswith(".tmp")
    ] == []
