"""Commit-boundary tests using real sessions (not the rolled-back savepoint fixture)."""

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.db.models import Profile, ProfileVersion
from app.db.session import SessionLocal, get_db
from app.main import create_app

pytestmark = pytest.mark.db


@pytest.fixture
def real_client(migrated_db: None) -> Iterator[TestClient]:
    def real_db() -> Iterator[Any]:
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    application = create_app()
    application.dependency_overrides[get_db] = real_db
    with TestClient(application, headers={"X-RT-Client": "test"}) as test_client:
        try:
            yield test_client
        finally:
            test_client.delete("/me")


def _versions(profile_id: str) -> int:
    with SessionLocal() as fresh:
        return (
            fresh.scalar(
                select(func.count())
                .select_from(ProfileVersion)
                .where(ProfileVersion.profile_id == profile_id)
            )
            or 0
        )


def test_created_profile_is_committed(
    real_client: TestClient, sample_profile_data: dict[str, Any]
) -> None:
    response = real_client.post("/profiles", json=sample_profile_data)
    assert response.status_code == 201
    pid = response.json()["id"]
    with SessionLocal() as fresh:
        assert fresh.get(Profile, pid) is not None
    assert _versions(pid) == 1


def test_failed_ops_batch_leaves_versions_unchanged(
    real_client: TestClient, sample_profile_data: dict[str, Any]
) -> None:
    body = real_client.post("/profiles", json=sample_profile_data).json()
    pid = body["id"]
    bullet_id = body["current_version"]["data"]["experience"][0]["bullets"][0]["id"]
    response = real_client.post(
        f"/profiles/{pid}/ops",
        json={
            "ops": [
                {"op": "update_bullet", "bullet_id": bullet_id, "fields": {"text": "ok"}},
                {"op": "delete_bullet", "bullet_id": "does-not-exist"},
            ]
        },
    )
    assert response.status_code == 422
    assert _versions(pid) == 1


def test_delete_me_commits(real_client: TestClient, sample_profile_data: dict[str, Any]) -> None:
    pid = real_client.post("/profiles", json=sample_profile_data).json()["id"]
    assert real_client.delete("/me").status_code == 204
    with SessionLocal() as fresh:
        assert fresh.get(Profile, pid) is None
