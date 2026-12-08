import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api import deps
from app.db.models import Job, LlmRun
from app.llm.fake import FakeProvider
from tests.conftest import FIXTURES

pytestmark = pytest.mark.db

JD = (FIXTURES / "jds" / "ml_engineer_intern.txt").read_text("utf-8")


@pytest.fixture
def provider() -> FakeProvider:
    return FakeProvider()


@pytest.fixture
def client(db_client: TestClient, provider: FakeProvider) -> TestClient:
    overrides = db_client.app.dependency_overrides  # type: ignore[attr-defined]
    overrides[deps.provider_dep] = lambda: provider
    overrides[deps.rate_limit_dep] = lambda: None
    return db_client


def test_analyze_twice_reuses_the_cached_job(
    client: TestClient, db_session: Session, provider: FakeProvider
) -> None:
    body = {"jd_text": JD, "company": "Acme", "url": "https://example.com/job"}
    first = client.post("/jobs/analyze", json=body)
    second = client.post("/jobs/analyze", json=body)
    assert first.status_code == second.status_code == 200
    a, b = first.json(), second.json()
    assert a == b  # same job, same analysis: no duplicate row
    assert len(provider.calls) == 1  # type: ignore[attr-defined]

    jobs_rows = db_session.scalars(select(Job)).all()
    assert [j.id for j in jobs_rows] == [a["job_id"]]

    runs = db_session.scalars(select(LlmRun).order_by(LlmRun.created_at)).all()
    assert sorted(r.status for r in runs) == ["cache_hit", "ok"]
    by_status = {r.status: r for r in runs}
    assert by_status["ok"].job_id == a["job_id"]
    assert by_status["cache_hit"].job_id == a["job_id"]
    assert by_status["ok"].input_tokens >= 0


def test_cache_hit_with_a_different_url_is_a_new_job(
    client: TestClient, db_session: Session, provider: FakeProvider
) -> None:
    one = client.post("/jobs/analyze", json={"jd_text": JD, "url": "https://example.com/a"})
    two = client.post("/jobs/analyze", json={"jd_text": JD, "url": "https://example.com/b"})
    three = client.post("/jobs/analyze", json={"jd_text": JD})
    ids = {r.json()["job_id"] for r in (one, two, three)}
    assert len(ids) == 3
    assert len(provider.calls) == 1  # type: ignore[attr-defined]
    assert db_session.scalar(select(func.count()).select_from(Job)) == 3


def test_list_and_get_jobs(client: TestClient) -> None:
    ids = [
        client.post("/jobs/analyze", json={"jd_text": JD, "title": t}).json()["job_id"]
        for t in ("First", "Second")
    ]
    listing = client.get("/jobs").json()
    assert [j["id"] for j in listing[:2]] == ids[::-1]
    assert all("jd_text" not in j and "analysis" not in j for j in listing)
    detail = client.get(f"/jobs/{ids[0]}").json()
    assert detail["title"] == "First"
    assert detail["analysis"]["must_haves"]
    assert detail["jd_text"]
    assert client.get("/jobs/nope").status_code == 404


def test_llm_runs_hold_no_jd_text(client: TestClient, db_session: Session) -> None:
    client.post("/jobs/analyze", json={"jd_text": JD})
    rows = db_session.execute(select(LlmRun)).scalars().all()
    assert rows
    blob = " ".join(str(v) for r in rows for v in vars(r).values())
    for line in [ln for ln in JD.splitlines() if len(ln.split()) > 4][:10]:
        assert line.strip() not in blob


def test_failed_run_is_recorded_without_job(client: TestClient, db_session: Session) -> None:
    client.app.dependency_overrides[deps.provider_dep] = lambda: FakeProvider(  # type: ignore[attr-defined]
        script=["x"] * 3
    )
    assert client.post("/jobs/analyze", json={"jd_text": JD}).status_code == 502
    run = db_session.scalars(select(LlmRun)).one()
    assert run.status == "error" and run.job_id is None
    assert db_session.scalar(select(func.count()).select_from(Job)) == 0


def test_llm_run_cost_columns_roundtrip(db_session: Session) -> None:
    from decimal import Decimal

    from app.core.telemetry import RunRecord
    from app.services.telemetry import DbRunRecorder

    DbRunRecorder(db_session).record(
        RunRecord(
            kind="t",
            prompt_version="v",
            provider="anthropic",
            model="claude-haiku-5-5",
            cache_write_tokens=5,
            cache_read_tokens=7,
            est_cost_usd=Decimal("0.001234"),
        )
    )
    db_session.flush()  # the recorder only adds; the caller commits
    row = db_session.scalars(select(LlmRun).where(LlmRun.kind == "t")).one()
    assert (row.cache_write_tokens, row.cache_read_tokens) == (5, 7)
    assert row.est_cost_usd == Decimal("0.001234")
