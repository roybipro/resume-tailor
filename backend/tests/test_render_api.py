import shutil

import pytest
from fastapi.testclient import TestClient

from app.render import typst as typst_mod
from app.schemas.tailored import TailoredResume
from tests.render_support import sample_resume

pytestmark = pytest.mark.skipif(
    shutil.which("typst") is None, reason="the typst CLI is not on PATH"
)


@pytest.fixture(scope="module")
def sample() -> TailoredResume:
    return sample_resume()


def test_render_pdf_endpoint(client: TestClient, sample: TailoredResume) -> None:
    res = client.post("/render/pdf", json=sample.model_dump(mode="json"))
    assert res.status_code == 200
    assert res.headers["content-type"] == "application/pdf"
    assert res.headers["content-disposition"] == 'attachment; filename="resume.pdf"'
    assert res.content.startswith(b"%PDF-")


def test_render_pdf_a4(client: TestClient, sample: TailoredResume) -> None:
    res = client.post("/render/pdf?paper=a4", json=sample.model_dump(mode="json"))
    assert res.status_code == 200


def test_render_pdf_rejects_bad_query_and_body(client: TestClient, sample: TailoredResume) -> None:
    body = sample.model_dump(mode="json")
    assert client.post("/render/pdf?paper=legal", json=body).status_code == 422
    assert client.post("/render/pdf?template=nope", json=body).status_code == 422
    assert client.post("/render/pdf", json={"basics": 1}).status_code == 422


def test_ats_check_endpoint(client: TestClient, sample: TailoredResume) -> None:
    res = client.post("/render/ats-check", json=sample.model_dump(mode="json"))
    assert res.status_code == 200
    data = res.json()
    assert data["ok"] is True
    assert data["page_count"] == 1
    assert data["missing"] == []


def test_render_error_is_422(
    client: TestClient, sample: TailoredResume, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(typst_mod, "RENDER_TIMEOUT_SECONDS", 0.001)
    res = client.post("/render/pdf", json=sample.model_dump(mode="json"))
    assert res.status_code == 422
    assert "timed out" in res.json()["detail"]


def test_503_without_typst(
    client: TestClient, sample: TailoredResume, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.api.render.typst_available", lambda: False)
    res = client.post("/render/pdf", json=sample.model_dump(mode="json"))
    assert res.status_code == 503


def test_busy_is_503(
    client: TestClient, sample: TailoredResume, monkeypatch: pytest.MonkeyPatch
) -> None:
    def busy(*_a: object, **_k: object) -> bytes:
        raise typst_mod.RenderBusyError("busy")

    monkeypatch.setattr("app.api.render.render_pdf", busy)
    assert client.post("/render/pdf", json=sample.model_dump(mode="json")).status_code == 503


def test_oversized_resume_is_422(
    client: TestClient, sample: TailoredResume, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(typst_mod, "MAX_RESUME_CHARS", 50)
    res = client.post("/render/pdf", json=sample.model_dump(mode="json"))
    assert res.status_code == 422
    assert "too long" in res.json()["detail"]


def test_ats_check_pdf_failure_is_422(
    client: TestClient, sample: TailoredResume, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.api.render.render_pdf", lambda *_a, **_k: b"junk")
    res = client.post("/render/ats-check", json=sample.model_dump(mode="json"))
    assert res.status_code == 422
    assert res.json()["detail"] == "The rendered PDF could not be analysed."
