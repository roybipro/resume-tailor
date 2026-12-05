from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.api import jobs
from app.db.models import JdDraft
from tests.conftest import FIXTURES

pytestmark = pytest.mark.db

JD = (FIXTURES / "jds" / "ml_engineer_intern.txt").read_text("utf-8")
EXT_ORIGIN = "chrome-extension://" + "a" * 32


@pytest.fixture
def client(db_client: TestClient) -> TestClient:
    db_client.app.dependency_overrides[jobs.rate_limit_dep] = lambda: None  # type: ignore[attr-defined]
    return db_client


def test_create_and_get_draft(client: TestClient, db_session: Session) -> None:
    res = client.post(
        "/jobs/drafts",
        json={"jd_text": JD, "title": "ML Intern", "company": "Acme", "url": "https://x.example/j"},
    )
    assert res.status_code == 200
    draft_id = res.json()["draft_id"]
    row = db_session.scalars(select(JdDraft)).one()
    assert row.expires_at - row.created_at.astimezone(UTC) < timedelta(hours=24, minutes=1)
    got = client.get(f"/jobs/drafts/{draft_id}")
    assert got.status_code == 200
    body = got.json()
    assert body["title"] == "ML Intern" and body["company"] == "Acme"
    assert body["url"] == "https://x.example/j"
    assert body["jd_text"].startswith(JD.split()[0])


def test_draft_is_sanitised_and_capped(client: TestClient) -> None:
    dirty = "​word\x00 ‮" + " word" * 30000
    res = client.post("/jobs/drafts", json={"jd_text": dirty})
    assert res.status_code == 200
    text = client.get(f"/jobs/drafts/{res.json()['draft_id']}").json()["jd_text"]
    assert len(text) <= 20_000
    assert "\x00" not in text and "​" not in text and "‮" not in text


def test_too_short_draft_rejected(client: TestClient) -> None:
    res = client.post("/jobs/drafts", json={"jd_text": "too short"})
    assert res.status_code == 422


def test_javascript_url_rejected(client: TestClient) -> None:
    res = client.post("/jobs/drafts", json={"jd_text": JD, "url": "javascript:alert(1)"})
    assert res.status_code == 422


def test_expired_draft_is_404(client: TestClient, db_session: Session) -> None:
    draft_id = client.post("/jobs/drafts", json={"jd_text": JD}).json()["draft_id"]
    db_session.execute(update(JdDraft).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
    assert client.get(f"/jobs/drafts/{draft_id}").status_code == 404
    assert client.get("/jobs/drafts/nope").status_code == 404


def test_delete_me_removes_drafts(client: TestClient, db_session: Session) -> None:
    client.post("/jobs/drafts", json={"jd_text": JD})
    assert db_session.scalars(select(JdDraft)).all()
    assert client.delete("/me").status_code == 204
    assert db_session.scalars(select(JdDraft)).all() == []


def test_cors_allows_extension_origin_only(client: TestClient) -> None:
    ok = client.options(
        "/jobs/drafts",
        headers={"Origin": EXT_ORIGIN, "Access-Control-Request-Method": "POST"},
    )
    assert ok.headers.get("access-control-allow-origin") == EXT_ORIGIN
    bad = client.options(
        "/jobs/drafts",
        headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"},
    )
    assert "access-control-allow-origin" not in bad.headers
    bad_ext = client.options(
        "/jobs/drafts",
        headers={"Origin": "chrome-extension://short", "Access-Control-Request-Method": "POST"},
    )
    assert "access-control-allow-origin" not in bad_ext.headers
