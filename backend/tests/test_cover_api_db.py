"""Cover letter API (FR-13): generate, read, download, immutability, deletion, migration."""

from dataclasses import dataclass

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import func, inspect, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from alembic import command
from app.api import deps
from app.cover.engine import check_letter
from app.cover.schemas import CoverLetter
from app.db.models import CoverLetter as CoverLetterRow
from app.db.models import LlmRun, ProfileVersion
from app.db.models import TailoredResume as TailoredResumeRow
from app.db.session import engine
from app.llm.fake import FakeProvider
from app.render.typst import count_pages, typst_available
from app.schemas.profile import MasterProfile
from app.schemas.tailored import TailoredResume
from app.verify.verifier import Verifier
from tests.conftest import BACKEND_DIR, FIXTURES

pytestmark = pytest.mark.db

JD = (FIXTURES / "jds" / "ml_engineer_intern.txt").read_text("utf-8")


@dataclass(frozen=True)
class Tailored:
    id: str
    profile_id: str


@pytest.fixture
def api(db_client: TestClient) -> TestClient:
    overrides = db_client.app.dependency_overrides  # type: ignore[attr-defined]
    overrides[deps.provider_dep] = FakeProvider
    overrides[deps.rate_limit_dep] = lambda: None
    return db_client


@pytest.fixture
def tailored(api: TestClient, sample_profile_data: dict[str, object]) -> Tailored:
    created = api.post("/profiles", json=sample_profile_data)
    assert created.status_code == 201
    job = api.post("/jobs/analyze", json={"jd_text": JD})
    assert job.status_code == 200
    body = api.post(
        "/tailor", json={"profile_id": created.json()["id"], "job_id": job.json()["job_id"]}
    )
    assert body.status_code == 200
    return Tailored(body.json()["tailored_id"], created.json()["id"])


def _generate(api: TestClient, tailored_id: str) -> dict[str, object]:
    response = api.post(f"/tailored/{tailored_id}/cover-letter")
    assert response.status_code == 200, response.text
    body: dict[str, object] = response.json()
    return body


def test_generate_read_and_download(
    api: TestClient, db_session: Session, tailored: Tailored
) -> None:
    body = _generate(api, tailored.id)
    assert set(body) == {"cover_letter_id", "letter", "report"}
    letter = CoverLetter.model_validate(body["letter"])
    report = body["report"]
    assert isinstance(report, dict) and report["status"] == "ok"
    assert letter.factual()

    # Grounded against the stored tailored resume's sources and the stored profile version.
    row = db_session.get(TailoredResumeRow, tailored.id)
    assert row is not None
    version = db_session.get(ProfileVersion, row.profile_version_id)
    assert version is not None
    profile = MasterProfile.model_validate(version.data)
    resume = TailoredResume.model_validate(row.data)
    assert check_letter(letter, profile, resume, Verifier()) == []
    resume_bullets = {b.source_bullet_id for _, _, b in resume.iter_bullets()}
    for sentence in letter.factual():
        assert set(sentence.source_ids) <= resume_bullets | {
            e.source_entry_id for s in resume.sections for e in s.entries
        } | {"summary"}

    cover_id = body["cover_letter_id"]
    fetched = api.get(f"/cover-letters/{cover_id}")
    assert fetched.status_code == 200
    assert fetched.json()["letter"] == body["letter"]
    assert fetched.json()["report"] == body["report"]
    assert fetched.json()["tailored_resume_id"] == tailored.id

    listed = api.get(f"/tailored/{tailored.id}/cover-letters")
    assert [item["id"] for item in listed.json()] == [cover_id]

    txt = api.get(f"/cover-letters/{cover_id}/txt")
    assert txt.status_code == 200
    assert txt.headers["content-type"].startswith("text/plain")
    assert "attachment" in txt.headers["content-disposition"]
    assert txt.text == letter.to_text()

    runs = db_session.scalars(select(LlmRun).where(LlmRun.kind == "cover")).all()
    assert len(runs) == 1
    assert runs[0].prompt_version == "cover-v1"
    assert runs[0].verifier_result is not None

    if typst_available():
        pdf = api.get(f"/cover-letters/{cover_id}/pdf")
        assert pdf.status_code == 200
        assert pdf.headers["content-type"] == "application/pdf"
        assert count_pages(pdf.content) == 1
        assert api.get(f"/cover-letters/{cover_id}/pdf?paper=a4").status_code == 200
        assert api.get(f"/cover-letters/{cover_id}/pdf?paper=legal").status_code == 422


def test_not_found(api: TestClient) -> None:
    assert api.post("/tailored/nope/cover-letter").status_code == 404
    assert api.get("/cover-letters/nope").status_code == 404
    assert api.get("/cover-letters/nope/txt").status_code == 404
    assert api.get("/cover-letters/nope/pdf").status_code == 404


def test_rows_are_immutable(api: TestClient, db_session: Session, tailored: Tailored) -> None:
    cover_id = _generate(api, tailored.id)["cover_letter_id"]
    with pytest.raises(DBAPIError, match="immutable"), db_session.begin_nested():
        db_session.execute(
            text("UPDATE cover_letters SET data = '{}'::jsonb WHERE id = :id"), {"id": cover_id}
        )


def _letters(db_session: Session) -> int:
    return db_session.scalar(select(func.count()).select_from(CoverLetterRow)) or 0


def test_delete_me_removes_letters(
    api: TestClient, db_session: Session, tailored: Tailored
) -> None:
    _generate(api, tailored.id)
    assert _letters(db_session) == 1
    assert api.delete("/me").status_code == 204
    assert _letters(db_session) == 0


def test_deleting_the_profile_cascades(
    api: TestClient, db_session: Session, tailored: Tailored
) -> None:
    cover_id = _generate(api, tailored.id)["cover_letter_id"]
    assert api.delete(f"/profiles/{tailored.profile_id}").status_code == 204
    assert _letters(db_session) == 0
    assert api.get(f"/cover-letters/{cover_id}").status_code == 404


# --- migration ------------------------------------------------------------------------------


def _table_exists() -> bool:
    with engine.connect() as connection:
        return "cover_letters" in inspect(connection).get_table_names()


def test_migration_0005_up_and_down(migrated_db: None) -> None:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    assert _table_exists()
    try:
        command.downgrade(cfg, "0004_bullet_decisions")
        assert not _table_exists()
    finally:
        command.upgrade(cfg, "head")
    assert _table_exists()
    with engine.connect() as connection:
        triggers = connection.execute(
            text("SELECT tgname FROM pg_trigger WHERE tgname = 'cover_letters_immutable'")
        ).all()
    assert len(triggers) == 1
