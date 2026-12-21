from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.serve import SECURITY_HEADERS, create_combined_app
from tests.conftest import CLIENT_HEADERS


@pytest.fixture
def web_dist(tmp_path: Path) -> Path:
    (tmp_path / "index.html").write_text("<!doctype html><title>Resume Tailor</title>")
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "index-abc123.js").write_text("console.log(1)")
    return tmp_path


@pytest.fixture
def combined(web_dist: Path) -> Iterator[TestClient]:
    with TestClient(create_combined_app(web_dist), headers=CLIENT_HEADERS) as client:
        yield client


def test_api_is_served_under_api_prefix(combined: TestClient) -> None:
    response = combined.get("/api/settings/llm")
    assert response.status_code == 200
    assert "provider" in response.json()


def test_api_errors_keep_the_api_format(combined: TestClient) -> None:
    response = combined.get("/api/no-such-route")
    assert response.status_code == 404
    assert response.json()["code"]


def test_api_writes_still_need_the_client_header(web_dist: Path) -> None:
    with TestClient(create_combined_app(web_dist)) as client:
        response = client.post("/api/jobs/analyze", json={})
    assert response.status_code == 403


def test_index_and_client_routes_serve_the_app(combined: TestClient) -> None:
    for path in ("/", "/applications", "/tailored/123/review"):
        response = combined.get(path)
        assert response.status_code == 200, path
        assert "Resume Tailor" in response.text
        assert response.headers["cache-control"] == "no-cache"
        for name, value in SECURITY_HEADERS.items():
            assert response.headers[name] == value


def test_assets_are_cached_and_missing_assets_404(combined: TestClient) -> None:
    asset = combined.get("/assets/index-abc123.js")
    assert asset.status_code == 200
    assert "immutable" in asset.headers["cache-control"]
    assert combined.get("/assets/missing.js").status_code == 404


def test_unknown_host_is_rejected(web_dist: Path) -> None:
    with TestClient(create_combined_app(web_dist), base_url="http://evil.example") as client:
        assert client.get("/").status_code == 400


def test_missing_build_fails_at_startup(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="RT_WEB_DIST"):
        create_combined_app(tmp_path)
    with pytest.raises(RuntimeError, match="RT_WEB_DIST"):
        create_combined_app("", api=create_app())


def test_module_app_uses_setting(monkeypatch: pytest.MonkeyPatch, web_dist: Path) -> None:
    import app.serve as serve
    from app.core.config import get_settings

    monkeypatch.setenv("RT_WEB_DIST", str(web_dist))
    get_settings.cache_clear()
    monkeypatch.delitem(serve.__dict__, "app", raising=False)
    try:
        application = serve.app
        assert serve.app is application
        with pytest.raises(AttributeError):
            _ = serve.not_there  # noqa: B018
    finally:
        serve.__dict__.pop("app", None)
        get_settings.cache_clear()
