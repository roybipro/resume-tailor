"""``limit`` / ``offset`` on list endpoints; plain-list bodies plus ``X-Total-Count``."""

import pytest
from fastapi.testclient import TestClient

from app.api import deps
from app.llm.fake import FakeProvider
from tests.conftest import FIXTURES

pytestmark = pytest.mark.db

JD = (FIXTURES / "jds" / "ml_engineer_intern.txt").read_text("utf-8")


@pytest.fixture
def api(db_client: TestClient) -> TestClient:
    overrides = db_client.app.dependency_overrides  # type: ignore[attr-defined]
    overrides[deps.provider_dep] = FakeProvider
    overrides[deps.rate_limit_dep] = lambda: None
    return db_client


def _total(response: object) -> int:
    return int(response.headers["X-Total-Count"])  # type: ignore[attr-defined]


def test_jobs_pagination(api: TestClient) -> None:
    ids = [
        api.post("/jobs/analyze", json={"jd_text": JD, "title": f"Job {i}"}).json()["job_id"]
        for i in range(5)
    ]
    newest_first = ids[::-1]

    everything = api.get("/jobs")
    assert isinstance(everything.json(), list) and _total(everything) == 5
    assert [j["id"] for j in everything.json()] == newest_first

    page = api.get("/jobs", params={"limit": 2, "offset": 1})
    assert [j["id"] for j in page.json()] == newest_first[1:3]
    assert _total(page) == 5

    past_end = api.get("/jobs", params={"offset": 50})
    assert past_end.json() == [] and _total(past_end) == 5


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 201}, {"offset": -1}, {"limit": "x"}])
@pytest.mark.parametrize("path", ["/jobs", "/tailored", "/applications", "/profiles"])
def test_bad_page_params_are_422(api: TestClient, path: str, params: dict[str, object]) -> None:
    response = api.get(path, params=params)
    assert response.status_code == 422
    assert response.json()["code"] == "validation_error"


def test_default_and_max_limit(api: TestClient) -> None:
    assert api.get("/jobs", params={"limit": 200}).status_code == 200
    assert api.get("/jobs").status_code == 200


def test_profiles_tailored_applications_pagination(
    api: TestClient, sample_profile_data: dict[str, object]
) -> None:
    profiles = [api.post("/profiles", json=sample_profile_data).json()["id"] for _ in range(3)]
    listed = api.get("/profiles", params={"limit": 2})
    assert len(listed.json()) == 2 and _total(listed) == 3
    last = api.get("/profiles", params={"offset": 2}).json()
    assert len(last) == 1 and last[0]["id"] in profiles  # same-transaction rows tie on time

    job_id = api.post("/jobs/analyze", json={"jd_text": JD}).json()["job_id"]
    tailored = [
        api.post("/tailor", json={"profile_id": profiles[0], "job_id": job_id}).json()[
            "tailored_id"
        ]
        for _ in range(3)
    ]
    page = api.get("/tailored", params={"job_id": job_id, "limit": 2, "offset": 1})
    assert [t["id"] for t in page.json()] == tailored[::-1][1:3]
    assert _total(page) == 3
    assert _total(api.get("/tailored", params={"job_id": "other"})) == 0

    for tid in tailored:
        assert api.post("/applications", json={"tailored_resume_id": tid}).status_code == 201
    apps = api.get("/applications", params={"limit": 2})
    assert len(apps.json()) == 2 and _total(apps) == 3
    rest = api.get("/applications", params={"limit": 2, "offset": 2})
    assert len(rest.json()) == 1
    applied = api.get("/applications", params={"status": "applied", "limit": 1})
    assert len(applied.json()) == 1 and _total(applied) == 3
    assert _total(api.get("/applications", params={"status": "offer"})) == 0


def test_total_count_header_is_exposed_to_browsers(api: TestClient) -> None:
    response = api.get("/jobs", headers={"Origin": "http://localhost:5174"})
    assert "x-total-count" in response.headers["access-control-expose-headers"].lower()
