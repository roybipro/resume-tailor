"""Slow work (LLM calls, Typst) must not run inside an open database transaction, and the
telemetry recorder must leave committing to its caller."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api import deps
from app.core.telemetry import RunRecord
from app.db.models import LlmRun
from app.db.session import SessionLocal
from app.llm.base import RawCompletion
from app.llm.fake import FakeProvider
from app.services.telemetry import DbRunRecorder, flush_runs
from tests.conftest import FIXTURES

pytestmark = pytest.mark.db

JD = (FIXTURES / "jds" / "ml_engineer_intern.txt").read_text("utf-8")


class TransactionSpy(FakeProvider):
    """Records whether the request's session had a transaction open at each LLM call."""

    def __init__(self, session: Session) -> None:
        super().__init__()
        self._session = session
        self.in_transaction: list[bool] = []

    def complete_text(self, **kwargs: object) -> RawCompletion:  # type: ignore[override]
        self.in_transaction.append(self._session.in_transaction())
        return super().complete_text(**kwargs)  # type: ignore[arg-type]


@pytest.fixture
def api(db_client: TestClient) -> TestClient:
    overrides = db_client.app.dependency_overrides  # type: ignore[attr-defined]
    overrides[deps.provider_dep] = FakeProvider
    overrides[deps.rate_limit_dep] = lambda: None
    return db_client


def test_no_transaction_open_during_llm_calls(
    api: TestClient, db_session: Session, sample_profile_data: dict[str, object]
) -> None:
    spy = TransactionSpy(db_session)
    api.app.dependency_overrides[deps.provider_dep] = lambda: spy  # type: ignore[attr-defined]
    profile_id = api.post("/profiles", json=sample_profile_data).json()["id"]

    job_id = api.post("/jobs/analyze", json={"jd_text": JD}).json()["job_id"]
    assert spy.in_transaction and not any(spy.in_transaction)

    spy.in_transaction.clear()
    tailored = api.post("/tailor", json={"profile_id": profile_id, "job_id": job_id})
    assert tailored.status_code == 200
    assert spy.in_transaction and not any(spy.in_transaction)

    spy.in_transaction.clear()
    cover = api.post(f"/tailored/{tailored.json()['tailored_id']}/cover-letter")
    assert cover.status_code == 200
    assert spy.in_transaction and not any(spy.in_transaction)


def test_recorder_does_not_commit_the_callers_session() -> None:
    run = RunRecord(kind="txn-test", prompt_version="v", provider="p", model="m")
    with SessionLocal() as session:
        DbRunRecorder(session).record(run)
        session.rollback()  # the caller owns the transaction: nothing was committed
        assert session.scalars(select(LlmRun).where(LlmRun.kind == "txn-test")).all() == []


def test_flush_runs_commits_once_and_stamps_job_id(db_session: Session) -> None:
    runs = [RunRecord(kind="flush-test", prompt_version="v", provider="p", model="m")] * 2
    flush_runs(runs, DbRunRecorder(db_session), db_session)
    assert not db_session.in_transaction()
    rows = db_session.scalars(select(LlmRun).where(LlmRun.kind == "flush-test")).all()
    assert len(rows) == 2 and all(r.job_id is None for r in rows)


def test_flush_runs_is_best_effort(db_session: Session) -> None:
    class Broken:
        def record(self, run: RunRecord) -> None:
            raise RuntimeError("telemetry store down")

    flush_runs(
        [RunRecord(kind="x", prompt_version="v", provider="p", model="m")], Broken(), db_session
    )  # does not raise


def test_no_transaction_open_during_export_renders(
    api: TestClient,
    db_session: Session,
    sample_profile_data: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.api import cover as cover_api
    from app.api import tailor as tailor_api

    seen: list[bool] = []

    def spy(result: bytes):  # type: ignore[no-untyped-def]
        def render(*args: object, **kwargs: object) -> bytes:
            seen.append(db_session.in_transaction())
            return result

        return render

    monkeypatch.setattr(tailor_api, "render_or_http_error", spy(b"%PDF-resume"))
    monkeypatch.setattr(tailor_api, "render_docx", spy(b"PK-docx"))
    monkeypatch.setattr(cover_api, "render_cover_pdf", spy(b"%PDF-cover"))
    monkeypatch.setattr(cover_api, "typst_available", lambda: True)

    profile_id = api.post("/profiles", json=sample_profile_data).json()["id"]
    job_id = api.post("/jobs/analyze", json={"jd_text": JD}).json()["job_id"]
    tailored_id = api.post("/tailor", json={"profile_id": profile_id, "job_id": job_id}).json()[
        "tailored_id"
    ]
    cover_id = api.post(f"/tailored/{tailored_id}/cover-letter").json()["cover_letter_id"]

    pdf = api.get(f"/tailored/{tailored_id}/pdf")
    docx = api.get(f"/tailored/{tailored_id}/docx")
    cover_pdf = api.get(f"/cover-letters/{cover_id}/pdf")
    assert (pdf.content, docx.content, cover_pdf.content) == (
        b"%PDF-resume",
        b"PK-docx",
        b"%PDF-cover",
    )
    assert cover_pdf.headers["content-disposition"].startswith("attachment; filename=")
    assert seen == [False, False, False]
