"""Application tracker API (FR-14)."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api import jobs
from app.db.models import LOCAL_USER_ID, Application
from app.llm.fake import FakeProvider
from tests.conftest import FIXTURES

pytestmark = pytest.mark.db

JD = (FIXTURES / "jds" / "ml_engineer_intern.txt").read_text("utf-8")


@pytest.fixture
def client(db_client: TestClient) -> TestClient:
    overrides = db_client.app.dependency_overrides  # type: ignore[attr-defined]
    overrides[jobs.provider_dep] = FakeProvider
    overrides[jobs.rate_limit_dep] = lambda: None
    return db_client


@pytest.fixture
def tailored(client: TestClient, sample_profile_data: dict[str, object]) -> dict[str, str]:
    profile = client.post("/profiles", json=sample_profile_data).json()
    job = client.post("/jobs/analyze", json={"jd_text": JD}).json()
    body = client.post("/tailor", json={"profile_id": profile["id"], "job_id": job["job_id"]})
    assert body.status_code == 200, body.text
    return {
        "profile_id": profile["id"],
        "job_id": job["job_id"],
        "tailored_id": body.json()["tailored_id"],
    }


def test_create_get_list(client: TestClient, tailored: dict[str, str]) -> None:
    created = client.post("/applications", json={"tailored_resume_id": tailored["tailored_id"]})
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["status"] == "applied"
    assert body["applied_at"] is not None
    assert body["job_id"] == tailored["job_id"]
    assert body["tailored_resume_id"] == tailored["tailored_id"]
    assert body["profile_version_number"] == 1

    fetched = client.get(f"/applications/{body['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["resume"]["basics"]["name"]

    listed = client.get("/applications").json()
    assert [a["id"] for a in listed] == [body["id"]]
    assert "resume" not in listed[0]


def test_list_filters_by_status_newest_first(client: TestClient, tailored: dict[str, str]) -> None:
    tid = tailored["tailored_id"]
    first = client.post("/applications", json={"tailored_resume_id": tid, "status": "draft"})
    second = client.post("/applications", json={"tailored_resume_id": tid, "status": "offer"})
    ids = [a["id"] for a in client.get("/applications").json()]
    assert ids == [second.json()["id"], first.json()["id"]]
    drafts = client.get("/applications", params={"status": "draft"}).json()
    assert [a["id"] for a in drafts] == [first.json()["id"]]
    assert client.get("/applications", params={"status": "bogus"}).status_code == 422


def test_create_validation(client: TestClient, tailored: dict[str, str]) -> None:
    tid = tailored["tailored_id"]
    assert client.post("/applications", json={"tailored_resume_id": "nope"}).status_code == 404
    bad_status = {"tailored_resume_id": tid, "status": "ghosted"}
    assert client.post("/applications", json=bad_status).status_code == 422
    long_notes = {"tailored_resume_id": tid, "notes": "x" * 5001}
    assert client.post("/applications", json=long_notes).status_code == 422
    far = (datetime.now(UTC) + timedelta(days=400)).isoformat()
    assert (
        client.post(
            "/applications", json={"tailored_resume_id": tid, "applied_at": far}
        ).status_code
        == 422
    )
    extra = {"tailored_resume_id": tid, "job_id": tailored["job_id"]}
    assert client.post("/applications", json=extra).status_code == 422
    ok = client.post("/applications", json={"tailored_resume_id": tid, "notes": "x" * 5000})
    assert ok.status_code == 201


def test_patch_updates_only_allowed_fields(client: TestClient, tailored: dict[str, str]) -> None:
    app_id = client.post(
        "/applications", json={"tailored_resume_id": tailored["tailored_id"]}
    ).json()["id"]
    patched = client.patch(
        f"/applications/{app_id}", json={"status": "interviewing", "notes": "Phone screen Tue"}
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["status"] == "interviewing"
    assert patched.json()["notes"] == "Phone screen Tue"
    assert patched.json()["tailored_resume_id"] == tailored["tailored_id"]

    cleared = client.patch(f"/applications/{app_id}", json={"applied_at": None})
    assert cleared.status_code == 200
    assert cleared.json()["applied_at"] is None

    for field in ("tailored_resume_id", "job_id", "user_id"):
        res = client.patch(f"/applications/{app_id}", json={field: "other"})
        assert res.status_code == 422
    assert client.patch(f"/applications/{app_id}", json={"status": None}).status_code == 422
    assert client.patch("/applications/missing", json={"status": "offer"}).status_code == 404
    unchanged = client.get(f"/applications/{app_id}").json()
    assert unchanged["tailored_resume_id"] == tailored["tailored_id"]


def test_delete(client: TestClient, tailored: dict[str, str]) -> None:
    app_id = client.post(
        "/applications", json={"tailored_resume_id": tailored["tailored_id"]}
    ).json()["id"]
    assert client.delete(f"/applications/{app_id}").status_code == 204
    assert client.get(f"/applications/{app_id}").status_code == 404
    assert client.delete(f"/applications/{app_id}").status_code == 404
    # The tailored resume itself is untouched.
    assert client.get(f"/tailored/{tailored['tailored_id']}").status_code == 200


def test_application_keeps_exact_resume_after_profile_edit_and_retailor(
    client: TestClient, tailored: dict[str, str], sample_profile_data: dict[str, object]
) -> None:
    app_id = client.post(
        "/applications", json={"tailored_resume_id": tailored["tailored_id"]}
    ).json()["id"]
    before = client.get(f"/applications/{app_id}").json()

    edited = dict(sample_profile_data)
    basics = dict(edited["basics"])  # type: ignore[call-overload]
    basics["name"] = "Changed Name"
    edited["basics"] = basics
    put = client.put(f"/profiles/{tailored['profile_id']}", json=edited)
    assert put.status_code == 200, put.text
    again = client.post(
        "/tailor", json={"profile_id": tailored["profile_id"], "job_id": tailored["job_id"]}
    )
    assert again.status_code == 200
    assert again.json()["tailored_id"] != tailored["tailored_id"]

    after = client.get(f"/applications/{app_id}").json()
    assert after["resume"] == before["resume"]
    assert after["tailored_resume_id"] == tailored["tailored_id"]
    assert after["profile_version_number"] == 1
    assert after["resume"]["basics"]["name"] != "Changed Name"


def test_delete_me_removes_applications(
    client: TestClient, tailored: dict[str, str], db_session: Session
) -> None:
    client.post("/applications", json={"tailored_resume_id": tailored["tailored_id"]})
    assert db_session.scalar(select(func.count()).select_from(Application)) == 1
    assert client.delete("/me").status_code == 204
    assert db_session.scalar(select(func.count()).select_from(Application)) == 0


def test_orm_default_status_is_listable(
    client: TestClient, db_session: Session, tailored: dict[str, str]
) -> None:
    db_session.add(
        Application(
            user_id=LOCAL_USER_ID,
            job_id=tailored["job_id"],
            tailored_resume_id=tailored["tailored_id"],
        )
    )
    db_session.flush()
    listed = client.get("/applications")
    assert listed.status_code == 200, listed.text
    assert [a["status"] for a in listed.json()] == ["draft"]
