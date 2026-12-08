import time
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.api import jobs
from app.db.models import LOCAL_USER_ID, Job, LlmRun
from app.db.models import TailoredResume as TailoredResumeRow
from app.llm.fake import FakeProvider
from app.render.ats import ats_check
from app.render.typst import count_pages, typst_available
from app.schemas.profile import MasterProfile
from app.schemas.tailored import TailoredResume, check_citations
from tests.conftest import FIXTURES

pytestmark = pytest.mark.db

JD = (FIXTURES / "jds" / "ml_engineer_intern.txt").read_text("utf-8")


@pytest.fixture
def client(db_client: TestClient) -> TestClient:
    overrides = db_client.app.dependency_overrides  # type: ignore[attr-defined]
    overrides[jobs.provider_dep] = FakeProvider
    overrides[jobs.rate_limit_dep] = lambda: None
    return db_client


def _profile_id(client: TestClient, sample_profile_data: dict[str, object]) -> str:
    response = client.post("/profiles", json=sample_profile_data)
    assert response.status_code == 201
    return str(response.json()["id"])


def _job_id(client: TestClient) -> str:
    response = client.post("/jobs/analyze", json={"jd_text": JD})
    assert response.status_code == 200
    return str(response.json()["job_id"])


def test_end_to_end_from_pdf(client: TestClient, db_session: Session) -> None:
    started = time.perf_counter()
    pdf = (FIXTURES / "resume_sample.pdf").read_bytes()
    parsed = client.post("/profiles/parse", files={"file": ("r.pdf", pdf, "application/pdf")})
    assert parsed.status_code == 200
    created = client.post(
        "/profiles",
        json={"upload_id": parsed.json()["upload_id"], "profile": parsed.json()["profile"]},
    )
    assert created.status_code == 201
    profile = created.json()
    job_id = _job_id(client)

    response = client.post("/tailor", json={"profile_id": profile["id"], "job_id": job_id})
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body["report"]) >= {"dropped", "reverted", "rephrased", "unchanged"}
    assert body["report"]["status"] == "ok"

    fetched = client.get(f"/tailored/{body['tailored_id']}")
    assert fetched.status_code == 200
    stored = fetched.json()
    exported = None
    if typst_available():
        exported = client.get(f"/tailored/{body['tailored_id']}/pdf")
        assert exported.status_code == 200
        assert exported.headers["content-type"] == "application/pdf"
    elapsed = time.perf_counter() - started
    assert stored["resume"] == body["resume"]
    assert stored["job_id"] == job_id
    assert stored["profile_version_id"] == profile["current_version"]["id"]
    assert elapsed < 60

    resume = TailoredResume.model_validate(stored["resume"])
    master = MasterProfile.model_validate(profile["current_version"]["data"])
    assert check_citations(resume, master) == []
    assert resume.iter_bullets()
    assert resume.profile_version_id == profile["current_version"]["id"]
    if exported is not None:
        assert count_pages(exported.content) == 1
        assert ats_check(exported.content, resume).ok

    run = db_session.scalars(select(LlmRun).where(LlmRun.kind == "tailor")).one()
    assert run.job_id == job_id and run.status == "ok"
    assert run.prompt_version == "tailor-v1"
    assert run.verifier_result is not None
    assert run.verifier_result["rephrased"] == len(body["report"]["rephrased"])


def test_tailor_uses_current_version_and_lists(
    client: TestClient, sample_profile_data: dict[str, object]
) -> None:
    profile_id = _profile_id(client, sample_profile_data)
    job_id = _job_id(client)
    first = client.post("/tailor", json={"profile_id": profile_id, "job_id": job_id})
    assert first.status_code == 200

    # Edit the profile: the next tailoring must cite the new version.
    current = client.get(f"/profiles/{profile_id}").json()["current_version"]
    data = current["data"]
    data["experience"][0]["bullets"][1]["text"] = (
        "Built an ETL pipeline with Python and Apache Airflow that processes 2M records per day"
    )
    assert client.put(f"/profiles/{profile_id}", json=data).status_code == 200
    second = client.post(
        "/tailor", json={"profile_id": profile_id, "job_id": job_id, "max_pages": 2}
    )
    assert second.status_code == 200
    resume = second.json()["resume"]
    assert resume["profile_version_id"] != first.json()["resume"]["profile_version_id"]
    texts = [
        b["original_text"] for s in resume["sections"] for e in s["entries"] for b in e["bullets"]
    ]
    assert any("2M records" in t for t in texts)
    assert not any("1.2M records" in t for t in texts)

    listing = client.get("/tailored", params={"job_id": job_id}).json()
    assert [t["id"] for t in listing] == [second.json()["tailored_id"], first.json()["tailored_id"]]
    assert all("resume" not in t for t in listing)
    assert client.get("/tailored", params={"job_id": "other"}).json() == []
    assert len(client.get("/tailored").json()) == 2


def test_errors(
    client: TestClient, db_session: Session, sample_profile_data: dict[str, object]
) -> None:
    profile_id = _profile_id(client, sample_profile_data)
    job_id = _job_id(client)
    missing = "00000000-0000-0000-0000-00000000dead"
    assert client.post("/tailor", json={"profile_id": missing, "job_id": job_id}).status_code == 404
    assert (
        client.post("/tailor", json={"profile_id": profile_id, "job_id": missing}).status_code
        == 404
    )
    bad = {"profile_id": profile_id, "job_id": job_id, "max_pages": 3}
    assert client.post("/tailor", json=bad).status_code == 422
    extra = {"profile_id": profile_id, "job_id": job_id, "basics": {"name": "x"}}
    assert client.post("/tailor", json=extra).status_code == 422
    assert client.get(f"/tailored/{missing}").status_code == 404

    unanalyzed = Job(
        user_id=LOCAL_USER_ID,
        jd_text="text",
        jd_hash="0" * 64,
        analysis=None,
        created_at=datetime.now(UTC),
    )
    db_session.add(unanalyzed)
    db_session.flush()
    response = client.post("/tailor", json={"profile_id": profile_id, "job_id": unanalyzed.id})
    assert response.status_code == 409


def test_llm_failure_returns_fallback_resume(
    client: TestClient, db_session: Session, sample_profile_data: dict[str, object]
) -> None:
    profile_id = _profile_id(client, sample_profile_data)
    job_id = _job_id(client)
    overrides = client.app.dependency_overrides  # type: ignore[attr-defined]
    overrides[jobs.provider_dep] = lambda: FakeProvider(script=["garbage"] * 3)
    response = client.post("/tailor", json={"profile_id": profile_id, "job_id": job_id})
    assert response.status_code == 200
    body = response.json()
    assert body["report"]["status"] == "fallback"
    assert body["report"]["rephrased"] == [] and body["report"]["unchanged"]
    run = db_session.scalars(select(LlmRun).where(LlmRun.kind == "tailor")).one()
    assert run.status == "fallback" and run.error == "LLMOutputError"


def test_tailored_rows_are_immutable(
    client: TestClient, db_session: Session, sample_profile_data: dict[str, object]
) -> None:
    profile_id = _profile_id(client, sample_profile_data)
    job_id = _job_id(client)
    tailored_id = client.post("/tailor", json={"profile_id": profile_id, "job_id": job_id}).json()[
        "tailored_id"
    ]
    assert db_session.get(TailoredResumeRow, tailored_id) is not None
    with pytest.raises(DBAPIError), db_session.begin_nested():
        db_session.execute(
            text("UPDATE tailored_resumes SET data = '{}'::jsonb WHERE id = :id"),
            {"id": tailored_id},
        )


class _BrokenRecorder:
    def record(self, run: object) -> None:
        raise RuntimeError("telemetry store down")


def test_telemetry_failure_after_commit_is_not_a_500(
    client: TestClient, db_session: Session, sample_profile_data: dict[str, object]
) -> None:
    profile_id = _profile_id(client, sample_profile_data)
    job_id = _job_id(client)
    overrides = client.app.dependency_overrides  # type: ignore[attr-defined]
    overrides[jobs.recorder_dep] = _BrokenRecorder
    response = client.post("/tailor", json={"profile_id": profile_id, "job_id": job_id})
    assert response.status_code == 200
    tailored_id = response.json()["tailored_id"]
    assert client.get(f"/tailored/{tailored_id}").status_code == 200


def test_export_pdf_unknown_id_is_404(client: TestClient) -> None:
    assert client.get("/tailored/does-not-exist/pdf").status_code == 404


def test_tailor_accepts_template_and_uses_it_for_page_budget(
    client: TestClient, sample_profile_data: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.api import tailor as tailor_api

    seen: list[str] = []
    real = tailor_api.make_page_counter

    def spy(template: str = "classic", paper: str = "us-letter") -> object:
        seen.append(template)
        return real(template, paper)

    monkeypatch.setattr(tailor_api, "make_page_counter", spy)
    profile_id = _profile_id(client, sample_profile_data)
    job_id = _job_id(client)
    ok = client.post(
        "/tailor", json={"profile_id": profile_id, "job_id": job_id, "template": "compact"}
    )
    assert ok.status_code == 200
    bad = client.post(
        "/tailor", json={"profile_id": profile_id, "job_id": job_id, "template": "nope"}
    )
    assert bad.status_code == 422
    if typst_available():
        assert seen == ["compact"]


def test_tailor_survives_render_failure_during_fitting(
    client: TestClient, sample_profile_data: dict[str, object]
) -> None:
    from app.api import tailor as tailor_api
    from app.render.typst import RenderError

    def broken(resume: object) -> int:
        raise RenderError("typst exploded")

    profile_id = _profile_id(client, sample_profile_data)
    job_id = _job_id(client)
    overrides = client.app.dependency_overrides  # type: ignore[attr-defined]
    overrides[tailor_api.page_counter_dep] = lambda: broken
    response = client.post("/tailor", json={"profile_id": profile_id, "job_id": job_id})
    assert response.status_code == 200, response.text
