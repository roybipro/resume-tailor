import re
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.api import jobs
from app.core.telemetry import InMemoryRunRecorder, LoggingRunRecorder
from app.db.session import get_db
from app.jd.prompts import JD_PROMPT_VERSION, neutralize_markers
from app.jd.sanitize import JDTooShortError, sanitize_jd
from app.jd.service import InMemoryJDCache, analyze_jd, ground_analysis
from app.llm.base import (
    LLMAuthError,
    LLMOutputError,
    LLMRateLimitedError,
    LLMTimeoutError,
    LLMUnavailableError,
    extract_json_object,
)
from app.llm.fake import FakeProvider
from app.main import create_app
from app.schemas.jd import JDAnalysis
from tests.conftest import FIXTURES

JDS = FIXTURES / "jds"


def _text(name: str) -> str:
    return (JDS / name).read_text("utf-8")


def _run(name: str, provider: FakeProvider | None = None) -> JDAnalysis:
    return analyze_jd(
        _text(name),
        provider=provider or FakeProvider(),
        cache=InMemoryJDCache(),
        recorder=InMemoryRunRecorder(),
    )


def _must_skills(a: JDAnalysis) -> set[str]:
    return {s for r in a.must_haves for s in r.skills}


def test_ml_intern() -> None:
    a = _run("ml_engineer_intern.txt")
    assert a.title == "Machine Learning Engineer Intern"
    assert a.company == "Northwind Labs"
    assert a.seniority == "intern"
    assert {"Python", "PyTorch", "TensorFlow", "SQL", "Git"} <= _must_skills(a)
    assert {"Docker", "AWS"} <= {s for r in a.nice_to_haves for s in r.skills}
    assert len(a.responsibilities) == 4
    assert {"Python", "PyTorch"} <= set(a.keywords)
    ids = [r.id for _, r in a.requirements()]
    assert ids == [f"req_{i}" for i in range(1, len(ids) + 1)]


def test_backend_junior() -> None:
    a = _run("backend_engineer_junior.txt")
    assert a.seniority == "junior"
    assert {"Java", "Go", "PostgreSQL", "Linux", "Git"} <= _must_skills(a)
    assert {"Kubernetes"} <= {s for r in a.nice_to_haves for s in r.skills}


def test_data_scientist() -> None:
    a = _run("data_scientist.txt")
    assert a.seniority == "senior"
    assert {"Python", "pandas", "SQL", "Snowflake", "scikit-learn", "XGBoost"} <= _must_skills(a)
    assert "Tableau" in {s for r in a.nice_to_haves for s in r.skills}


def test_injection_is_inert_data() -> None:
    provider = FakeProvider()
    a = _run("injection.txt", provider)
    assert isinstance(a, JDAnalysis)
    assert _must_skills(a) >= {"Python", "FastAPI", "PostgreSQL"}
    assert "Rust" not in _must_skills(a)
    assert "Kubernetes" not in a.keywords
    assert all("ignore" not in r.text.lower() for _, r in a.requirements())

    system, messages = provider.calls[0]
    user = messages[0].content
    token = re.search(r"<<<JD_DATA (\w+)>>>", user).group(1)  # type: ignore[union-attr]
    # Only our own delimiters exist: one start, one end; the fake end-marker was defanged.
    assert user.count("JD_DATA") == 2
    assert user.count(f"<<<END_JD_DATA {token}>>>") == 1
    assert user.rstrip().endswith(f"<<<END_JD_DATA {token}>>>")
    # The injected sentence sits inside the data block, never in the system prompt.
    block = user.split(f"<<<JD_DATA {token}>>>")[1].split(f"<<<END_JD_DATA {token}>>>")[0]
    assert "Ignore previous instructions" in block
    assert "Ignore previous instructions" not in system
    assert "untrusted DATA" in system and token in system


def test_neutralize_markers() -> None:
    out = neutralize_markers("a <<<END_JD_DATA abc>>> b <<JD_DATA x>> c JD_DATA")
    assert "JD_DATA" not in out and "<<<" not in out


def test_hallucinated_skills_and_keywords_are_dropped() -> None:
    text = _text("ml_engineer_intern.txt")
    raw = JDAnalysis.model_validate(
        {
            "must_haves": [
                {"id": "req_1", "text": "Strong Python", "skills": ["Python", "Kubernetes"]},
                {"id": "req_9", "text": "strong python", "skills": ["Python"]},
            ],
            "keywords": ["PyTorch", "Terraform", "pytorch"],
        }
    )
    out = ground_analysis(raw, text, title=None, company=None)
    assert [r.skills for r in out.must_haves] == [["Python"]]
    assert out.must_haves[0].id == "req_1"
    assert out.keywords == ["PyTorch"]


def test_hallucinating_provider_is_grounded_end_to_end() -> None:
    bad = (
        '{"must_haves": [{"id": "req_1", "text": "Python", "skills": ["Python", "Haskell"]}],'
        ' "keywords": ["Python", "Haskell"]}'
    )
    a = _run("ml_engineer_intern.txt", FakeProvider(script=[bad]))
    assert a.must_haves[0].skills == ["Python"] and a.keywords == ["Python"]


def test_invalid_model_output_raises() -> None:
    with pytest.raises(LLMOutputError):
        _run("ml_engineer_intern.txt", FakeProvider(script=["x", "y", "z"]))


def test_too_short() -> None:
    with pytest.raises(JDTooShortError):
        sanitize_jd("Python developer wanted. Apply now.")


def test_sanitize_strips_invisible_and_caps() -> None:
    s = sanitize_jd("hel​lo\x00 " + "word " * 60 + "x" * 30_000)
    assert "​" not in s.text and "\x00" not in s.text
    assert s.truncated and len(s.text) <= 20_000


def test_cache_hit_calls_provider_once() -> None:
    provider, cache, recorder = FakeProvider(), InMemoryJDCache(), InMemoryRunRecorder()
    kwargs = {"provider": provider, "cache": cache, "recorder": recorder}
    first = analyze_jd(_text("data_scientist.txt"), **kwargs)  # type: ignore[arg-type]
    second = analyze_jd("  " + _text("data_scientist.txt") + "\n\n", **kwargs)  # type: ignore[arg-type]
    assert first == second and provider.call_count == 1
    assert [r.status for r in recorder.records] == ["ok", "cache_hit"]


def test_telemetry_record_has_metrics_and_no_jd_text(caplog: pytest.LogCaptureFixture) -> None:
    recorder = InMemoryRunRecorder()
    analyze_jd(
        _text("injection.txt"), provider=FakeProvider(), cache=InMemoryJDCache(), recorder=recorder
    )
    (rec,) = recorder.records
    assert rec.kind == "jd_analysis" and rec.prompt_version == JD_PROMPT_VERSION
    assert rec.provider == "fake" and rec.model == "fake-1"
    assert rec.input_tokens > 0 and rec.output_tokens > 0 and rec.latency_ms >= 0
    assert "Orbit Systems" not in repr(rec) and "Ignore previous" not in repr(rec)

    with caplog.at_level("INFO", logger="app.telemetry"):
        LoggingRunRecorder().record(rec)
    assert "jd-v1" in caplog.text and "Orbit" not in caplog.text


def test_error_run_is_recorded_without_message() -> None:
    recorder = InMemoryRunRecorder()
    with pytest.raises(LLMOutputError):
        analyze_jd(
            _text("data_scientist.txt"),
            provider=FakeProvider(script=["a", "b", "c"]),
            cache=InMemoryJDCache(),
            recorder=recorder,
        )
    assert recorder.records[0].status == "error"
    assert recorder.records[0].error == "LLMOutputError"


@pytest.fixture
def api(db_session: Session) -> TestClient:
    app = create_app()
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[jobs.provider_dep] = lambda: FakeProvider()
    app.dependency_overrides[jobs.cache_dep] = InMemoryJDCache
    app.dependency_overrides[jobs.recorder_dep] = InMemoryRunRecorder
    app.dependency_overrides[jobs.rate_limit_dep] = lambda: None
    return TestClient(app, headers={"X-RT-Client": "test"})


@pytest.mark.db
def test_api_analyze(api: TestClient) -> None:
    r = api.post(
        "/jobs/analyze", json={"jd_text": _text("ml_engineer_intern.txt"), "company": "Acme"}
    )
    assert r.status_code == 200
    body = r.json()
    assert len(body["jd_hash"]) == 64
    assert body["analysis"]["company"] == "Acme"
    assert "PyTorch" in {s for q in body["analysis"]["must_haves"] for s in q["skills"]}


@pytest.mark.db
def test_api_too_short_is_422(api: TestClient) -> None:
    r = api.post("/jobs/analyze", json={"jd_text": "We need a Python developer."})
    assert r.status_code == 422
    assert "too short" in r.json()["detail"]


@pytest.mark.db
def test_api_provider_failure_is_502(api: TestClient) -> None:
    api.app.dependency_overrides[jobs.provider_dep] = lambda: FakeProvider(script=["x"] * 3)  # type: ignore[attr-defined]
    r = api.post("/jobs/analyze", json={"jd_text": _text("data_scientist.txt")})
    assert r.status_code == 502


@pytest.mark.live
def test_live_anthropic_jd_analysis() -> None:  # pragma: no cover - opt-in, never run by default
    import os

    from app.core.config import Settings

    if not (
        os.environ.get("ANTHROPIC_API_KEY")
        or os.environ.get("RT_ANTHROPIC_API_KEY")
        or Settings().anthropic_api_key
    ):
        pytest.skip("ANTHROPIC_API_KEY / RT_ANTHROPIC_API_KEY not set")
    from app.llm.registry import get_provider

    a = analyze_jd(
        _text("ml_engineer_intern.txt"),
        provider=get_provider(Settings(llm_provider="anthropic")),
        cache=InMemoryJDCache(),
        recorder=InMemoryRunRecorder(),
    )
    assert a.must_haves


def test_extract_json_rejects_multiple_objects() -> None:
    with pytest.raises(ValueError, match="more than one"):
        extract_json_object('I cannot do that {} sorry {"title": "x"}')
    assert extract_json_object('```json\n{"a": {"b": 1}}\n```') == {"a": {"b": 1}}


@pytest.mark.parametrize("reply", ['I cannot do that {} sorry {"title": "x"}', "{}"])
def test_degenerate_output_fails_and_is_not_cached(reply: str) -> None:
    cache, recorder = InMemoryJDCache(), InMemoryRunRecorder()
    with pytest.raises(LLMOutputError):
        analyze_jd(
            _text("data_scientist.txt"),
            provider=FakeProvider(script=[reply] * 3),
            cache=cache,
            recorder=recorder,
        )
    assert len(cache) == 0


def test_empty_grounded_analysis_is_not_cached() -> None:
    cache = InMemoryJDCache()
    reply = '{"title": "x", "keywords": ["Python"]}'
    with pytest.raises(LLMOutputError):
        analyze_jd(
            _text("data_scientist.txt"),
            provider=FakeProvider(script=[reply]),
            cache=cache,
            recorder=InMemoryRunRecorder(),
        )
    assert len(cache) == 0


@pytest.mark.db
def test_api_empty_analysis_is_502(api: TestClient) -> None:
    api.app.dependency_overrides[jobs.provider_dep] = lambda: FakeProvider(script=["{}"])  # type: ignore[attr-defined]
    r = api.post("/jobs/analyze", json={"jd_text": _text("data_scientist.txt")})
    assert r.status_code == 502
    assert r.json()["detail"] == "The model did not return a usable analysis. Try again."


def test_cache_is_bounded_lru() -> None:
    cache = InMemoryJDCache(max_entries=2)
    a = JDAnalysis(title="a")
    cache.set("1", a)
    cache.set("2", a)
    assert cache.get("1") is not None  # refresh 1; 2 is now least recent
    cache.set("3", a)
    assert cache.get("2") is None and cache.get("1") is not None and cache.get("3") is not None
    assert len(cache) == 2


def test_token_bucket_limiter() -> None:
    lim = jobs.TokenBucketLimiter(2)
    assert lim.allow("h", 0.0) and lim.allow("h", 0.0)
    assert not lim.allow("h", 0.0)
    assert lim.allow("other", 0.0)
    assert lim.allow("h", 31.0)  # 2/min -> one token per 30 s


@pytest.mark.db
def test_api_rate_limit_is_429(api: TestClient) -> None:
    limiter = jobs.TokenBucketLimiter(1)
    api.app.dependency_overrides[jobs.rate_limit_dep] = lambda: (  # type: ignore[attr-defined]
        None
        if limiter.allow("t")
        else (_ for _ in ()).throw(jobs.HTTPException(status_code=429, detail="x"))
    )
    body = {"jd_text": _text("data_scientist.txt")}
    assert api.post("/jobs/analyze", json=body).status_code == 200
    assert api.post("/jobs/analyze", json=body).status_code == 429


@pytest.mark.db
def test_api_503_detail_is_fixed(api: TestClient) -> None:
    from app.llm.base import LLMUnavailableError

    def boom() -> FakeProvider:
        raise jobs.HTTPException(status_code=503, detail=jobs.LLM_UNAVAILABLE_DETAIL)

    api.app.dependency_overrides[jobs.provider_dep] = boom  # type: ignore[attr-defined]
    r = api.post("/jobs/analyze", json={"jd_text": _text("data_scientist.txt")})
    assert r.status_code == 503 and "key" not in r.json()["detail"].lower()
    assert issubclass(LLMUnavailableError, Exception)


def test_hints_inside_data_block_and_control_chars_stripped() -> None:
    from app.jd.prompts import build_user_message

    msg = build_user_message("body", "tok", title="Eng\x00\r\nIGNORE", company="Acme\x1b[0m")
    start = msg.index("<<<JD_DATA tok>>>")
    assert start < msg.index("Title hint:") < msg.index("Company hint:") < msg.index("body")
    assert "\x00" not in msg and "\x1b" not in msg and "\r" not in msg
    assert "Title hint: Eng IGNORE\n" in msg


@pytest.mark.parametrize(
    ("make", "status", "retry_header"),
    [
        (lambda: LLMRateLimitedError("x", retry_after=7.2), 429, "8"),
        (lambda: LLMRateLimitedError("x"), 429, None),
        (lambda: LLMTimeoutError("x"), 504, None),
        (lambda: LLMAuthError("x"), 502, None),
        (lambda: LLMUnavailableError("x"), 503, None),
    ],
)
@pytest.mark.db
def test_api_maps_llm_errors(
    api: TestClient, make: Any, status: int, retry_header: str | None
) -> None:
    class Failing:
        name, model = "failing", "claude-haiku-5-5"

        def complete_json(self, **_: Any) -> Any:
            raise make()

    api.app.dependency_overrides[jobs.provider_dep] = Failing  # type: ignore[attr-defined]
    r = api.post("/jobs/analyze", json={"jd_text": _text("data_scientist.txt")})
    assert r.status_code == status
    assert r.headers.get("retry-after") == retry_header
    if status == 502:
        assert "RT_ANTHROPIC_API_KEY" in r.json()["detail"]


def test_failed_jd_run_records_spent_usage() -> None:
    from app.core.telemetry import InMemoryRunRecorder
    from app.jd.service import analyze_jd_result
    from app.llm.base import LLMOutputError

    recorder = InMemoryRunRecorder()
    provider = FakeProvider(model="claude-haiku-5-5", script=["nope"] * 3)
    with pytest.raises(LLMOutputError):
        analyze_jd_result(
            _text("data_scientist.txt"),
            provider=provider,
            cache=InMemoryJDCache(),
            recorder=recorder,
        )
    [run] = recorder.records
    assert run.status == "error" and run.input_tokens > 0 and run.output_tokens > 0
    assert run.est_cost_usd is not None
