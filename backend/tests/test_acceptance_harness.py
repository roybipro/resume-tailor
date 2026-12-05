"""Unit tests for the acceptance harness plumbing (no database, no network).

The acceptance checks themselves run in ``tests/acceptance`` (Postgres needed).
"""

import importlib.util
import os
import sys
from collections.abc import Iterator
from types import ModuleType
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.api import jobs
from app.core.config import Settings
from app.eval import acceptance as acc
from app.llm.base import LLMOutputError, LLMProvider, Message
from app.llm.fake import FakeProvider
from app.main import create_app


class Pet(BaseModel):
    name: str


def _client() -> TestClient:
    return TestClient(create_app())  # no ``with``: the app is never started


def _call(provider: LLMProvider) -> Any:
    return provider.complete_json(
        system="s", messages=[Message("user", "u")], schema=Pet, max_tokens=50
    )


# ---- provider selection ----------------------------------------------------------------------


def test_provider_name_defaults_to_fake() -> None:
    assert acc.acceptance_provider_name({}) == "fake"
    assert acc.acceptance_provider_name({acc.ACCEPTANCE_PROVIDER_ENV: "  "}) == "fake"
    assert acc.acceptance_provider_name({acc.ACCEPTANCE_PROVIDER_ENV: " Anthropic "}) == "anthropic"


def test_provider_name_rejects_unknown() -> None:
    with pytest.raises(ValueError, match="RT_ACCEPTANCE_PROVIDER"):
        acc.acceptance_provider_name({acc.ACCEPTANCE_PROVIDER_ENV: "openai"})


def test_configure_uses_fake_provider_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(acc.ACCEPTANCE_PROVIDER_ENV, raising=False)
    client = acc.configure(_client())
    overrides = client.app.dependency_overrides  # type: ignore[attr-defined]
    assert overrides[jobs.provider_dep] is FakeProvider
    assert overrides[jobs.rate_limit_dep]() is None
    assert acc.provider_meter(client) is None
    assert acc.provider_info(client) == ("fake", "fake-1")


@pytest.mark.parametrize("name", ["anthropic", "ollama"])
def test_env_var_selects_live_provider_factory(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    seen: list[Settings] = []

    def fake_get_provider(settings: Settings) -> LLMProvider:
        seen.append(settings)
        return FakeProvider(model=f"{settings.llm_provider}-model")

    monkeypatch.setattr(acc, "get_provider", fake_get_provider)
    monkeypatch.setenv(acc.ACCEPTANCE_PROVIDER_ENV, name)
    client = acc.configure(_client())

    factory = client.app.dependency_overrides[jobs.provider_dep]  # type: ignore[attr-defined]
    assert isinstance(factory, acc.LiveProviderFactory)
    assert [s.llm_provider for s in seen] == [name]
    provider = factory()
    assert provider is factory() is acc.provider_meter(client)  # one shared, metered instance
    assert isinstance(provider, acc.MeteredProvider)
    assert acc.provider_info(client) == ("fake", f"{name}-model")


def test_live_settings_take_the_model_from_the_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RT_ANTHROPIC_MODEL", "claude-test-model")
    settings = acc.live_settings("anthropic")
    assert settings.llm_provider == "anthropic"
    assert settings.anthropic_model == "claude-test-model"


def test_explicit_provider_argument_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(acc.ACCEPTANCE_PROVIDER_ENV, "anthropic")
    client = acc.configure(_client(), provider="fake")
    assert client.app.dependency_overrides[jobs.provider_dep] is FakeProvider  # type: ignore[attr-defined]


# ---- metering --------------------------------------------------------------------------------


def test_metered_provider_records_usage_retries_and_failures() -> None:
    inner = FakeProvider(script=["not json", '{"name": "rex"}', *(["nope"] * 3)])
    meter = acc.MeteredProvider(inner)
    assert _call(meter).parsed.name == "rex"
    with pytest.raises(LLMOutputError):
        _call(meter)

    ok, failed = meter.calls
    assert ok.ok and ok.attempts == 2 and ok.input_tokens > 0 and ok.output_tokens > 0
    assert not failed.ok and failed.error is not None and failed.error.startswith("LLMOutputError")
    usage = acc.llm_usage(meter.calls)
    assert usage["calls"] == 2
    assert usage["failed"] == 1
    assert usage["retried"] == 1
    assert usage["input_tokens"] == ok.input_tokens
    assert usage["errors"][0].startswith("Pet: LLMOutputError")


# ---- grounding evidence ----------------------------------------------------------------------


def _report(status: str = "ok", *, reverted: int = 0) -> dict[str, Any]:
    items = [
        {
            "id": f"b{i}",
            "kind": "bullet",
            "outcome": "reverted",
            "problems": ["numbers: 40% not in source", "entailment: not entailed"],
        }
        for i in range(reverted)
    ]
    return {
        "status": status,
        "summary_source": "llm",
        "summary_flags": [],
        "verification": {
            "method": "lexical",
            "policy": "revert",
            "checked": 5,
            "passed": 5 - reverted,
            "reverted": reverted,
            "flagged": 0,
            "invariant_violations": 0,
            "items": items,
        },
    }


def test_grounding_evidence_lists_reasons_by_check() -> None:
    ev = acc.grounding_evidence(_report(reverted=1))
    assert ev["tailor_status"] == "ok"
    assert ev["verified"] == 5 and ev["verified_reverted"] == 1
    assert ev["verifier_reasons"] == [
        "b0 (reverted): numbers: 40% not in source",
        "b0 (reverted): entailment: not entailed",
    ]
    assert ev["verifier_reasons_by_check"] == {"numbers": 1, "entailment": 1}


def test_grounding_evidence_without_verification() -> None:
    ev = acc.grounding_evidence({"status": "fallback"})
    assert ev["tailor_status"] == "fallback"
    assert ev["verified"] == 0 and ev["verifier_reasons"] == []


def test_grounding_totals_and_rates() -> None:
    per_jd = [
        {
            "jd": "a",
            "bullets": 10,
            "rephrased": 3,
            "reverted": 1,
            "flagged": 0,
            "violations": 0,
            **acc.grounding_evidence(_report(reverted=1)),
        },
        {
            "jd": "b",
            "bullets": 10,
            "rephrased": 0,
            "reverted": 0,
            "flagged": 0,
            "violations": 0,
            **acc.grounding_evidence(_report("fallback")),
        },
        {"jd": "c", "error": "AssertionError: analyze c: 503"},
    ]
    t = acc.grounding_totals(per_jd)
    assert (t["jds"], t["failed_jds"], t["fallback_jds"]) == (3, 1, 1)
    assert t["bullets"] == 20 and t["rewrite_attempts"] == 4
    assert t["revert_rate"] == 0.25
    assert t["flag_rate"] == 0.0
    assert t["rephrase_rate"] == 0.15
    assert t["verified"] == 10 and t["verifier_revert_rate"] == 0.1
    assert t["reasons_by_check"] == {"entailment": 1, "numbers": 1}


def test_per_jd_check_turns_pipeline_failure_into_failed_check() -> None:
    check = acc.per_jd_check(acc.ac5, acc.PipelineFailure("ml", "LLMUnavailableError: down"))
    assert not check.ok
    assert check.evidence == {"jd": "ml", "error": "LLMUnavailableError: down"}


# ---- report script ---------------------------------------------------------------------------


@pytest.fixture
def report_script() -> Iterator[ModuleType]:
    """Import ``scripts/acceptance_report.py`` without leaking its env changes."""
    saved = dict(os.environ)
    path = acc.BACKEND_DIR / "scripts" / "acceptance_report.py"
    spec = importlib.util.spec_from_file_location("acceptance_report_under_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        os.environ.clear()
        os.environ.update(saved)
        sys.modules.pop("acceptance_report_under_test", None)


def test_report_output_and_header_depend_on_provider(report_script: ModuleType) -> None:
    assert report_script.output_path("fake").name == "ACCEPTANCE.md"
    assert report_script.output_path("anthropic").name == "ACCEPTANCE_LIVE.md"
    assert "no LLM API key" in report_script.provider_line("fake", "fake-1")
    live = report_script.provider_line("anthropic", "claude-haiku-4-5")
    assert "anthropic" in live and "claude-haiku-4-5" in live and "no LLM API key" not in live
    assert not any("No API key was used" in item for item in report_script.MANUAL_LIVE)
    assert any("No API key was used" in item for item in report_script.MANUAL)


def test_report_ac5_section_shows_totals_reasons_and_failures(report_script: ModuleType) -> None:
    ok = {
        "jd": "a",
        "bullets": 10,
        "rephrased": 3,
        "reverted": 1,
        "flagged": 0,
        "violations": 0,
        **acc.grounding_evidence(_report(reverted=1)),
    }
    failed = {"jd": "c", "error": "LLMOutputError: never valid"}
    lines = report_script._ac5([ok, failed], acc.grounding_totals([ok, failed]))
    text = "\n".join(lines)
    assert "| c | - | - |" in text
    assert "Totals over 2 JDs (1 failed, 0 fell back to extractive)" in text
    assert "1 reverted of 4 rewrite attempts (25.0%)" in text
    assert "- a: b0 (reverted): numbers: 40% not in source" in text
    assert "- c: pipeline failed: LLMOutputError: never valid" in text
