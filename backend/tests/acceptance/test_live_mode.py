"""The opt-in live-provider plumbing of the acceptance harness, exercised offline."""

import pytest
from fastapi.testclient import TestClient

from app.eval import acceptance as acc
from app.llm.fake import FakeProvider


def test_provider_name_defaults_to_fake_and_validates() -> None:
    assert acc.acceptance_provider_name({}) == "fake"
    assert acc.acceptance_provider_name({"RT_ACCEPTANCE_PROVIDER": " Anthropic "}) == "anthropic"
    with pytest.raises(ValueError, match="RT_ACCEPTANCE_PROVIDER"):
        acc.acceptance_provider_name({"RT_ACCEPTANCE_PROVIDER": "gpt"})


@pytest.mark.db
@pytest.mark.acceptance
def test_metered_provider_records_calls_and_grounding_evidence(
    db_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(acc, "get_provider", lambda settings: FakeProvider())
    assert acc.provider_meter(acc.configure(db_client, "fake")) is None
    client = acc.configure(db_client, "anthropic")
    meter = acc.provider_meter(client)
    assert meter is not None
    jd = acc.jd_names()[0]
    run = acc.try_pipeline(client, acc.create_profile(client), jd)
    assert isinstance(run, acc.PipelineRun)
    usage = acc.llm_usage(meter.calls)
    assert usage["calls"] >= 1 and usage["failed"] == 0
    evidence = acc.ac5(run).evidence
    assert evidence["tailor_status"] == "ok" and "reasons" in evidence
    # AC8's citation rule is reported, not enforced, for a live model.
    check = acc.ac8(client, acc.create_profile(client), deterministic=False)
    assert "same_citations_as_clean" in check.evidence


def test_failed_pipeline_becomes_a_failed_check() -> None:
    failure = acc.PipelineFailure("jd", "LLMUnavailableError: boom")
    check = acc.per_jd_check(acc.ac5, failure)
    assert not check.ok and check.evidence["error"].endswith("boom")


@pytest.mark.db
def test_env_provider_never_leaks_into_fake_paths(
    db_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.api import jobs
    from app.eval import metrics

    monkeypatch.setenv("RT_ACCEPTANCE_PROVIDER", "anthropic")
    configured = acc.configure(db_client)
    assert configured.app.dependency_overrides[jobs.provider_dep] is FakeProvider  # type: ignore[attr-defined]
    assert acc.provider_meter(configured) is None
    metrics.configure_provider(db_client, "fake")
    assert db_client.app.dependency_overrides[jobs.provider_dep] is FakeProvider  # type: ignore[attr-defined]
    with acc.acceptance_client() as client:
        assert client.app.dependency_overrides[jobs.provider_dep] is FakeProvider  # type: ignore[attr-defined]


def test_failure_text_is_content_free() -> None:
    assert acc.describe_failure(RuntimeError("secret resume text")) == "RuntimeError"
    from app.llm.base import LLMUnavailableError

    assert acc.describe_failure(LLMUnavailableError("down")) == "LLMUnavailableError: down"
    assert acc.describe_failure(acc.PipelineStepError("tailor x: HTTP 503")).endswith("HTTP 503")
