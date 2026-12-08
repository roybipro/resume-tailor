import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture
def bare() -> TestClient:
    """A client that does NOT add the X-RT-Client header."""
    return TestClient(create_app())


def test_post_without_client_header_is_403(bare: TestClient) -> None:
    r = bare.post("/jobs/analyze", json={"jd_text": "x"})
    assert r.status_code == 403
    assert r.json() == {"detail": "missing X-RT-Client header", "code": "missing_client_header"}


def test_delete_without_client_header_is_403(bare: TestClient) -> None:
    r = bare.delete("/me")
    assert r.status_code == 403
    assert r.json() == {"detail": "missing X-RT-Client header", "code": "missing_client_header"}


def test_empty_client_header_is_403(bare: TestClient) -> None:
    assert bare.post("/jobs/analyze", json={}, headers={"X-RT-Client": " "}).status_code == 403


def test_get_without_client_header_is_ok(bare: TestClient) -> None:
    assert bare.get("/health").status_code == 200


def test_cors_preflight_passes_and_allows_header(bare: TestClient) -> None:
    r = bare.options(
        "/jobs/analyze",
        headers={
            "Origin": "http://localhost:5174",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "x-rt-client, content-type",
        },
    )
    assert r.status_code == 200
    assert "x-rt-client" in r.headers["access-control-allow-headers"].lower()


def test_foreign_origin_preflight_is_refused(bare: TestClient) -> None:
    r = bare.options(
        "/jobs/analyze",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "x-rt-client",
        },
    )
    assert r.status_code == 400


def test_disallowed_host_is_400(bare: TestClient) -> None:
    r = bare.get("/health", headers={"Host": "evil.example"})
    assert r.status_code == 400


@pytest.mark.parametrize("host", ["localhost:8010", "127.0.0.1:8010", "[::1]:8010", "[::1]"])
def test_loopback_hosts_allowed(bare: TestClient, host: str) -> None:
    assert bare.get("/health", headers={"Host": host}).status_code == 200
