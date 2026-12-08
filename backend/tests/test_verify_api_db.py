"""Stored tailoring report, export safety of flagged text, ``POST /verify`` and the
``0003_tailored_report`` migration."""

from datetime import UTC, datetime

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from alembic import command
from app.api import deps
from app.db.models import LOCAL_USER_ID
from app.db.models import TailoredResume as TailoredResumeRow
from app.db.session import engine
from app.llm.fake import FakeProvider
from app.render.ats import extract_pdf_text, normalise
from app.render.typst import typst_available
from app.schemas.tailored import TailoredResume
from tests.conftest import BACKEND_DIR, FIXTURES

JD = (FIXTURES / "jds" / "ml_engineer_intern.txt").read_text("utf-8")
INVENTED = "Spearheaded a quantum blockchain rewrite for 900 enterprise customers"


@pytest.fixture
def api(client: TestClient) -> TestClient:
    client.app.dependency_overrides[deps.rate_limit_dep] = lambda: None  # type: ignore[attr-defined]
    return client


@pytest.fixture
def db_api(db_client: TestClient) -> TestClient:
    overrides = db_client.app.dependency_overrides  # type: ignore[attr-defined]
    overrides[deps.provider_dep] = FakeProvider
    overrides[deps.rate_limit_dep] = lambda: None
    return db_client


def _tailor(client: TestClient, profile_data: dict[str, object]) -> dict[str, object]:
    created = client.post("/profiles", json=profile_data)
    assert created.status_code == 201
    job = client.post("/jobs/analyze", json={"jd_text": JD})
    assert job.status_code == 200
    response = client.post(
        "/tailor", json={"profile_id": created.json()["id"], "job_id": job.json()["job_id"]}
    )
    assert response.status_code == 200, response.text
    body: dict[str, object] = response.json()
    return body


# --- POST /verify ---------------------------------------------------------------------------

SOURCE = "Raised backend test coverage from 52% to 85% with Jest"


def test_verify_endpoint_ok(api: TestClient) -> None:
    response = api.post(
        "/verify",
        json={"source_texts": [SOURCE], "candidate": "Improved test coverage from 52% to 85%"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True and body["method"] == "lexical" and body["mode"] == "rephrase"
    assert [c["name"] for c in body["checks"]] == [
        "numbers",
        "skills",
        "rephrase",
        "relations",
        "entailment",
    ]
    assert all(c["passed"] and c["detail"] == "ok" for c in body["checks"])


def test_verify_endpoint_reports_failures(api: TestClient) -> None:
    response = api.post(
        "/verify",
        json={
            "source_texts": [SOURCE],
            "candidate": "Led a team that raised coverage from 85% to 52% with Jest and Docker",
        },
    )
    assert response.status_code == 200
    body = response.json()
    failed = {c["name"]: c for c in body["checks"] if not c["passed"]}
    assert body["ok"] is False
    assert {"skills", "rephrase", "relations", "entailment"} <= set(failed)
    assert "Docker" in failed["skills"]["detail"]
    assert "swapped numbers" in failed["relations"]["detail"]


def test_verify_endpoint_keep_numbers_and_mode(api: TestClient) -> None:
    body = {"source_texts": [SOURCE], "candidate": "Raised backend test coverage with Jest"}
    assert api.post("/verify", json=body).json()["ok"] is True
    strict = api.post("/verify", json={**body, "keep_numbers": True}).json()
    assert strict["ok"] is False
    several = api.post(
        "/verify", json={**body, "source_texts": [SOURCE, "Built a REST API with FastAPI"]}
    ).json()
    assert several["mode"] == "extractive"


@pytest.mark.parametrize(
    "body",
    [
        {"source_texts": [], "candidate": "x"},
        {"source_texts": ["x"], "candidate": ""},
        {"source_texts": ["x"], "candidate": "y" * 1001},
        {"source_texts": ["x"], "candidate": "y", "extra": 1},
        {"source_texts": ["x"], "candidate": "y", "mode": "anything"},
    ],
)
def test_verify_endpoint_validates_input(api: TestClient, body: dict[str, object]) -> None:
    assert api.post("/verify", json=body).status_code == 422


def test_verify_endpoint_is_rate_limited(client: TestClient) -> None:
    def deny() -> None:
        raise HTTPException(status_code=429, detail="Too many requests.")

    client.app.dependency_overrides[deps.rate_limit_dep] = deny  # type: ignore[attr-defined]
    response = client.post("/verify", json={"source_texts": ["a"], "candidate": "a"})
    assert response.status_code == 429


# --- persisted report -----------------------------------------------------------------------


@pytest.mark.db
def test_report_is_persisted_and_returned(
    db_api: TestClient, db_session: Session, sample_profile_data: dict[str, object]
) -> None:
    body = _tailor(db_api, sample_profile_data)
    tailored_id = str(body["tailored_id"])
    row = db_session.get(TailoredResumeRow, tailored_id)
    assert row is not None and row.report is not None
    assert row.report["status"] == "ok"
    assert row.report["verification"]["method"] == "lexical"
    assert row.report["verification"]["policy"] == "revert"

    fetched = db_api.get(f"/tailored/{tailored_id}")
    assert fetched.status_code == 200
    report = fetched.json()["report"]
    assert report == body["report"]
    assert set(report) >= {
        "status",
        "dropped",
        "reverted",
        "rephrased",
        "unchanged",
        "flagged",
        "summary_source",
        "summary_flags",
        "verification",
    }
    assert report["rephrased"] and report["flagged"] == []
    verification = report["verification"]
    assert verification["checked"] >= len(report["rephrased"])
    assert verification["reverted"] == 0 and verification["items"] == []


@pytest.mark.db
def test_report_cannot_be_updated(
    db_api: TestClient, db_session: Session, sample_profile_data: dict[str, object]
) -> None:
    tailored_id = str(_tailor(db_api, sample_profile_data)["tailored_id"])
    with pytest.raises(DBAPIError, match="immutable"), db_session.begin_nested():
        db_session.execute(
            text("UPDATE tailored_resumes SET report = '{}'::jsonb WHERE id = :id"),
            {"id": tailored_id},
        )


@pytest.mark.db
def test_rows_without_report_return_null(
    db_api: TestClient, db_session: Session, sample_profile_data: dict[str, object]
) -> None:
    tailored_id = str(_tailor(db_api, sample_profile_data)["tailored_id"])
    original = db_session.get(TailoredResumeRow, tailored_id)
    assert original is not None
    legacy = TailoredResumeRow(
        user_id=LOCAL_USER_ID,
        job_id=original.job_id,
        profile_version_id=original.profile_version_id,
        data=original.data,
        created_at=datetime.now(UTC),
    )
    db_session.add(legacy)
    db_session.flush()
    response = db_api.get(f"/tailored/{legacy.id}")
    assert response.status_code == 200 and response.json()["report"] is None


# --- export safety --------------------------------------------------------------------------


def _store_flagged(
    db_api: TestClient,
    db_session: Session,
    profile_data: dict[str, object],
    accepted: bool | None,
) -> tuple[str, str]:
    """A stored resume whose first bullet is flagged with invented text. Returns (id, source)."""
    body = _tailor(db_api, profile_data)
    original = db_session.get(TailoredResumeRow, str(body["tailored_id"]))
    assert original is not None
    resume = TailoredResume.model_validate(original.data)
    _, _, bullet = resume.iter_bullets()[0]
    bullet.text = INVENTED
    bullet.status = "flagged"
    bullet.flags = ["rephrase: scope word 'Spearheaded' is not in the source"]
    bullet.accepted = accepted
    row = TailoredResumeRow(
        user_id=LOCAL_USER_ID,
        job_id=original.job_id,
        profile_version_id=original.profile_version_id,
        data=TailoredResume.model_validate(resume.model_dump()).model_dump(mode="json"),
        report=original.report,
        created_at=datetime.now(UTC),
    )
    db_session.add(row)
    db_session.flush()
    return row.id, bullet.original_text


@pytest.mark.db
@pytest.mark.skipif(not typst_available(), reason="typst CLI not installed")
@pytest.mark.parametrize("accepted", [None, False])
def test_pdf_never_shows_unaccepted_flagged_text(
    db_api: TestClient,
    db_session: Session,
    sample_profile_data: dict[str, object],
    accepted: bool | None,
) -> None:
    tailored_id, source = _store_flagged(db_api, db_session, sample_profile_data, accepted)
    # The stored resume (for review) keeps the flagged text ...
    stored = db_api.get(f"/tailored/{tailored_id}").json()["resume"]
    assert INVENTED in str(stored)
    # ... but the download shows the original bullet instead.
    pdf = db_api.get(f"/tailored/{tailored_id}/pdf")
    assert pdf.status_code == 200
    shown = normalise(extract_pdf_text(pdf.content)[0])
    assert normalise("quantum blockchain") not in shown
    assert normalise(source)[:40] in shown


@pytest.mark.db
@pytest.mark.skipif(not typst_available(), reason="typst CLI not installed")
def test_pdf_shows_flagged_text_once_accepted(
    db_api: TestClient, db_session: Session, sample_profile_data: dict[str, object]
) -> None:
    tailored_id, _ = _store_flagged(db_api, db_session, sample_profile_data, accepted=True)
    pdf = db_api.get(f"/tailored/{tailored_id}/pdf")
    assert pdf.status_code == 200
    assert normalise("quantum blockchain") in normalise(extract_pdf_text(pdf.content)[0])


# --- migration ------------------------------------------------------------------------------


def _alembic() -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    return cfg


def _report_column_exists() -> bool:
    with engine.connect() as connection:
        columns = inspect(connection).get_columns("tailored_resumes")
    return any(c["name"] == "report" for c in columns)


@pytest.mark.db
def test_migration_0003_up_and_down(migrated_db: None) -> None:
    cfg = _alembic()
    assert _report_column_exists()
    try:
        command.downgrade(cfg, "0002_jobs_cache_key")
        assert not _report_column_exists()
    finally:
        command.upgrade(cfg, "head")
    assert _report_column_exists()
    with engine.connect() as connection:
        version = connection.execute(text("SELECT version_num FROM alembic_version")).scalar()
    assert version == ScriptDirectory.from_config(cfg).get_current_head()
