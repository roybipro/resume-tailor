import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.api import deps
from app.db.models import LOCAL_USER_ID, Job
from app.llm.fake import FakeProvider
from app.schemas.match import MatchReport
from tests.conftest import FIXTURES

pytestmark = pytest.mark.db

JD = (FIXTURES / "jds" / "ml_engineer_intern.txt").read_text("utf-8")


@pytest.fixture
def client(db_client: TestClient) -> TestClient:
    overrides = db_client.app.dependency_overrides  # type: ignore[attr-defined]
    overrides[deps.provider_dep] = FakeProvider
    overrides[deps.rate_limit_dep] = lambda: None
    return db_client


def _profile_id(client: TestClient, data: dict[str, object]) -> str:
    response = client.post("/profiles", json=data)
    assert response.status_code == 201
    return str(response.json()["id"])


def _job_id(client: TestClient) -> str:
    response = client.post("/jobs/analyze", json={"jd_text": JD})
    assert response.status_code == 200
    return str(response.json()["job_id"])


def test_job_match_report(client: TestClient, sample_profile_data: dict[str, object]) -> None:
    profile_id = _profile_id(client, sample_profile_data)
    job_id = _job_id(client)
    response = client.get(f"/jobs/{job_id}/match", params={"profile_id": profile_id})
    assert response.status_code == 200, response.text
    report = MatchReport.model_validate(response.json())
    assert report.source == "profile" and report.job_id == job_id
    assert report.profile_id == profile_id and report.profile_version_id
    assert 0 <= report.match_score <= 100
    assert any(r.status == "covered" for r in report.requirements)
    assert client.get(f"/jobs/{job_id}/match", params={"profile_id": profile_id}).json() == (
        response.json()
    )


def test_job_match_errors(
    client: TestClient, db_session: Session, sample_profile_data: dict[str, object]
) -> None:
    profile_id = _profile_id(client, sample_profile_data)
    job_id = _job_id(client)
    assert client.get(f"/jobs/{job_id}/match").status_code == 422  # profile_id required
    missing = client.get(f"/jobs/{job_id}/match", params={"profile_id": "nope"})
    assert missing.status_code == 404 and missing.json()["detail"] == "Profile not found."
    no_job = client.get("/jobs/nope/match", params={"profile_id": profile_id})
    assert no_job.status_code == 404 and no_job.json()["detail"] == "Job not found."

    bare = Job(user_id=LOCAL_USER_ID, title="", company="", jd_text=JD, jd_hash="x" * 64)
    db_session.add(bare)
    db_session.flush()
    unanalyzed = client.get(f"/jobs/{bare.id}/match", params={"profile_id": profile_id})
    assert unanalyzed.status_code == 409


def test_tailored_match_report(client: TestClient, sample_profile_data: dict[str, object]) -> None:
    profile_id = _profile_id(client, sample_profile_data)
    job_id = _job_id(client)
    tailored = client.post("/tailor", json={"profile_id": profile_id, "job_id": job_id})
    assert tailored.status_code == 200, tailored.text
    tailored_id = tailored.json()["tailored_id"]
    response = client.get(f"/tailored/{tailored_id}/match")
    assert response.status_code == 200, response.text
    report = MatchReport.model_validate(response.json())
    assert report.source == "tailored" and report.tailored_id == tailored_id
    assert report.job_id == job_id
    assert 0 <= report.match_score <= 100
    full = client.get(f"/jobs/{job_id}/match", params={"profile_id": profile_id}).json()
    assert report.match_score <= full["match_score"]


def test_tailored_match_not_found_and_unanalyzed(
    client: TestClient, db_session: Session, sample_profile_data: dict[str, object]
) -> None:
    assert client.get("/tailored/nope/match").status_code == 404
    profile_id = _profile_id(client, sample_profile_data)
    job_id = _job_id(client)
    tailored_id = client.post("/tailor", json={"profile_id": profile_id, "job_id": job_id}).json()[
        "tailored_id"
    ]
    job = db_session.get(Job, job_id)
    assert job is not None
    job.analysis = None
    db_session.flush()
    assert client.get(f"/tailored/{tailored_id}/match").status_code == 409
