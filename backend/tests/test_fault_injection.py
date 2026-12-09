"""Fault injection through the HTTP API: provider failures must become clean errors (or a
fallback result), use the single error format, and leave a telemetry row behind."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api import deps
from app.db.models import LlmRun
from app.llm.base import (
    LLMAuthError,
    LLMRateLimitedError,
    LLMTimeoutError,
    LLMUnavailableError,
    RawCompletion,
)
from app.llm.fake import FakeProvider
from tests.conftest import FIXTURES

pytestmark = pytest.mark.db

JD = (FIXTURES / "jds" / "ml_engineer_intern.txt").read_text("utf-8")


class RaisingProvider(FakeProvider):
    """Fails every call with ``error``."""

    def __init__(self, error: Exception) -> None:
        super().__init__()
        self._error = error

    def complete_text(self, **kwargs: object) -> RawCompletion:  # type: ignore[override]
        self.calls.append(("", []))
        raise self._error


def _use(client: TestClient, provider: FakeProvider) -> None:
    client.app.dependency_overrides[deps.provider_dep] = lambda: provider  # type: ignore[attr-defined]


@pytest.fixture
def api(db_client: TestClient) -> TestClient:
    overrides = db_client.app.dependency_overrides  # type: ignore[attr-defined]
    overrides[deps.provider_dep] = FakeProvider
    overrides[deps.rate_limit_dep] = lambda: None
    return db_client


def _assert_error(response: object, status: int, code: str) -> dict[str, object]:
    body = response.json()  # type: ignore[attr-defined]
    assert response.status_code == status, body  # type: ignore[attr-defined]
    assert isinstance(body["detail"], str) and body["detail"]
    assert body["code"] == code
    assert "Traceback" not in body["detail"]
    return body  # type: ignore[no-any-return]


def _runs(db: Session, kind: str) -> list[LlmRun]:
    db.expire_all()
    return list(db.scalars(select(LlmRun).where(LlmRun.kind == kind).order_by(LlmRun.created_at)))


# --- POST /jobs/analyze -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (LLMUnavailableError("down"), 503, "llm_unavailable"),
        (LLMTimeoutError("slow"), 504, "llm_timeout"),
        (LLMAuthError("bad key"), 502, "llm_auth_failed"),
    ],
)
def test_analyze_provider_failure(
    api: TestClient, db_session: Session, error: Exception, status: int, code: str
) -> None:
    _use(api, RaisingProvider(error))
    response = api.post("/jobs/analyze", json={"jd_text": JD})
    _assert_error(response, status, code)
    runs = _runs(db_session, "jd_analysis")
    assert [(r.status, r.error, r.job_id) for r in runs] == [("error", type(error).__name__, None)]


def test_analyze_rate_limited_has_retry_after(api: TestClient, db_session: Session) -> None:
    _use(api, RaisingProvider(LLMRateLimitedError("slow down", retry_after=12.2)))
    response = api.post("/jobs/analyze", json={"jd_text": JD})
    _assert_error(response, 429, "llm_rate_limited")
    assert response.headers["Retry-After"] == "13"
    assert [r.status for r in _runs(db_session, "jd_analysis")] == ["error"]


def test_analyze_garbage_output_retries_then_502(api: TestClient, db_session: Session) -> None:
    provider = FakeProvider(script=["not json at all"] * 5)
    _use(api, provider)
    response = api.post("/jobs/analyze", json={"jd_text": JD})
    _assert_error(response, 502, "llm_bad_output")
    assert provider.call_count > 1  # retried before giving up
    runs = _runs(db_session, "jd_analysis")
    assert [(r.status, r.error) for r in runs] == [("error", "LLMOutputError")]


def test_analyze_unexpected_error_is_a_clean_500_with_telemetry(
    db_client: TestClient, db_session: Session
) -> None:
    class Exploding(FakeProvider):
        def complete_text(self, **kwargs: object) -> RawCompletion:  # type: ignore[override]
            raise RuntimeError("secret internal path /srv/x")

    overrides = db_client.app.dependency_overrides  # type: ignore[attr-defined]
    overrides[deps.provider_dep] = Exploding
    overrides[deps.rate_limit_dep] = lambda: None
    from fastapi.testclient import TestClient as Client

    with Client(db_client.app, headers=dict(db_client.headers), raise_server_exceptions=False) as c:
        response = c.post("/jobs/analyze", json={"jd_text": JD})
    body = _assert_error(response, 500, "internal_error")
    assert "secret" not in str(body)


def test_analyze_too_short_is_422_with_code(api: TestClient) -> None:
    _assert_error(api.post("/jobs/analyze", json={"jd_text": "tiny"}), 422, "jd_too_short")


# --- POST /tailor and cover letters: the engines fall back to deterministic output --------------


@pytest.fixture
def tailored(api: TestClient, sample_profile_data: dict[str, object]) -> dict[str, str]:
    profile = api.post("/profiles", json=sample_profile_data).json()
    job = api.post("/jobs/analyze", json={"jd_text": JD}).json()
    return {"profile_id": profile["id"], "job_id": job["job_id"]}


FAILURES = [
    pytest.param(lambda: RaisingProvider(LLMUnavailableError("down")), "LLMUnavailableError"),
    pytest.param(
        lambda: RaisingProvider(LLMRateLimitedError("slow", retry_after=3)),
        "LLMRateLimitedError",
    ),
    pytest.param(lambda: RaisingProvider(LLMTimeoutError("slow")), "LLMTimeoutError"),
    pytest.param(lambda: FakeProvider(script=["garbage"] * 6), "LLMOutputError"),
]


@pytest.mark.parametrize(("make", "error_name"), FAILURES)
def test_tailor_provider_failure_falls_back(
    api: TestClient,
    db_session: Session,
    tailored: dict[str, str],
    make: object,
    error_name: str,
) -> None:
    _use(api, make())  # type: ignore[operator]
    response = api.post("/tailor", json=tailored)
    assert response.status_code == 200, response.text
    assert response.json()["report"]["status"] == "fallback"
    runs = _runs(db_session, "tailor")
    assert [(r.status, r.error) for r in runs] == [("fallback", error_name)]


@pytest.mark.parametrize(("make", "error_name"), FAILURES)
def test_cover_letter_provider_failure_falls_back(
    api: TestClient,
    db_session: Session,
    tailored: dict[str, str],
    make: object,
    error_name: str,
) -> None:
    tailored_id = api.post("/tailor", json=tailored).json()["tailored_id"]
    _use(api, make())  # type: ignore[operator]
    response = api.post(f"/tailored/{tailored_id}/cover-letter")
    assert response.status_code == 200, response.text
    assert response.json()["report"]["status"] == "fallback"
    runs = [r for r in _runs(db_session, "cover") if r.status != "ok"]
    assert [(r.status, r.error) for r in runs] == [("fallback", error_name)]


def test_tailor_and_cover_provider_unavailable_at_dependency_level(
    api: TestClient, tailored: dict[str, str]
) -> None:
    """``provider_dep`` itself failing (no SDK / key) is a clean 503 in the shared format."""
    from app.api.errors import llm_http_error

    def broken() -> FakeProvider:
        raise llm_http_error(LLMRateLimitedError("x", retry_after=2))

    api.app.dependency_overrides[deps.provider_dep] = broken  # type: ignore[attr-defined]
    response = api.post("/tailor", json=tailored)
    _assert_error(response, 429, "llm_rate_limited")
    assert response.headers["Retry-After"] == "2"
    _assert_error(api.post("/tailored/x/cover-letter"), 429, "llm_rate_limited")
