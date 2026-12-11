"""PRD success metrics the app tracks: user edits per tailored resume and callback rate."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.api import deps
from app.db.models import LOCAL_USER_ID, TailoredEdit
from app.llm.fake import FakeProvider
from tests.conftest import FIXTURES

pytestmark = pytest.mark.db

JD = (FIXTURES / "jds" / "ml_engineer_intern.txt").read_text("utf-8")


@pytest.fixture
def client(db_client: TestClient) -> TestClient:
    overrides = db_client.app.dependency_overrides  # type: ignore[attr-defined]
    overrides[deps.provider_dep] = FakeProvider
    overrides[deps.rate_limit_dep] = lambda: None
    return db_client


def _tailor(client: TestClient, profile_id: str, job_id: str) -> str:
    body = client.post("/tailor", json={"profile_id": profile_id, "job_id": job_id})
    assert body.status_code == 200, body.text
    return str(body.json()["tailored_id"])


def _edit(db: Session, tailored_id: str, target: str, text: str | None) -> None:
    db.add(
        TailoredEdit(
            user_id=LOCAL_USER_ID, tailored_resume_id=tailored_id, target_id=target, text=text
        )
    )
    db.flush()


def test_metrics_count_edits_and_callbacks(
    client: TestClient, db_session: Session, sample_profile_data: dict[str, object]
) -> None:
    before = client.get("/metrics").json()
    profile_id = client.post("/profiles", json=sample_profile_data).json()["id"]
    job_id = client.post("/jobs/analyze", json={"jd_text": JD}).json()["job_id"]
    first, second = _tailor(client, profile_id, job_id), _tailor(client, profile_id, job_id)

    _edit(db_session, first, "b1", "edited once")
    _edit(db_session, first, "b1", "edited twice")
    _edit(db_session, first, "b1", None)  # a revert is not an edit
    _edit(db_session, second, "b2", "edited")

    def app(status: str, **extra: object) -> dict:  # type: ignore[type-arg]
        body = {"tailored_resume_id": first, "status": status, **extra}
        response = client.post("/applications", json=body)
        assert response.status_code == 201, response.text
        return response.json()  # type: ignore[no-any-return]

    app("draft", callback=True)  # drafts were never sent: not counted
    applied = app("applied")
    app("interviewing")
    app("rejected", callback=True)
    assert applied["callback"] is False

    after = client.get("/metrics").json()
    edits, callbacks = after["edits"], after["callbacks"]
    assert edits["tailored_resumes"] - before["edits"]["tailored_resumes"] == 2
    assert edits["total_edits"] - before["edits"]["total_edits"] == 3
    assert edits["edited_resumes"] - before["edits"]["edited_resumes"] == 2
    assert edits["target_avg_below"] == 3.0
    assert edits["avg_edits_per_resume"] == round(
        edits["total_edits"] / edits["tailored_resumes"], 3
    )
    assert callbacks["applications_sent"] - before["callbacks"]["applications_sent"] == 3
    assert callbacks["callbacks"] - before["callbacks"]["callbacks"] == 2
    assert callbacks["callback_rate"] == round(
        callbacks["callbacks"] / callbacks["applications_sent"], 3
    )


def test_callback_survives_a_later_rejection(
    client: TestClient, sample_profile_data: dict[str, object]
) -> None:
    profile_id = client.post("/profiles", json=sample_profile_data).json()["id"]
    job_id = client.post("/jobs/analyze", json={"jd_text": JD}).json()["job_id"]
    tid = _tailor(client, profile_id, job_id)
    created = client.post("/applications", json={"tailored_resume_id": tid}).json()
    assert created["callback"] is False
    url = f"/applications/{created['id']}"

    assert client.patch(url, json={"status": "interviewing"}).json()["callback"] is True
    rejected = client.patch(url, json={"status": "rejected"}).json()
    assert (rejected["status"], rejected["callback"]) == ("rejected", True)
    # The user can correct a mistaken callback once the status no longer implies one.
    assert client.patch(url, json={"callback": False}).json()["callback"] is False
    assert client.patch(url, json={"callback": True}).json()["callback"] is True


def test_callback_false_conflicts_with_interviewing(
    client: TestClient, sample_profile_data: dict[str, object]
) -> None:
    profile_id = client.post("/profiles", json=sample_profile_data).json()["id"]
    job_id = client.post("/jobs/analyze", json={"jd_text": JD}).json()["job_id"]
    tid = _tailor(client, profile_id, job_id)
    bad = client.post(
        "/applications", json={"tailored_resume_id": tid, "status": "offer", "callback": False}
    )
    assert bad.status_code == 422 and bad.json()["code"] == "callback_conflict"

    created = client.post("/applications", json={"tailored_resume_id": tid, "status": "offer"})
    url = f"/applications/{created.json()['id']}"
    conflict = client.patch(url, json={"callback": False})
    assert conflict.status_code == 422 and conflict.json()["code"] == "callback_conflict"
    assert client.get(url).json()["callback"] is True
    assert client.patch(url, json={"callback": None}).status_code == 422
