"""Opt-in live tests against the real Anthropic API (``uv run --extra anthropic pytest -m live``).

They cost a few API calls and skip cleanly when the ``anthropic`` package or ``ANTHROPIC_API_KEY``
is missing. The model comes from ``RT_ANTHROPIC_MODEL`` (default ``claude-haiku-5-5``).
"""

import importlib.util
import os
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.core.config import Settings
from app.eval import acceptance as acc
from app.llm.base import Message

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        not (
            os.environ.get("ANTHROPIC_API_KEY")
            or os.environ.get("RT_ANTHROPIC_API_KEY")
            or Settings().anthropic_api_key
        ),
        reason="ANTHROPIC_API_KEY / RT_ANTHROPIC_API_KEY not set",
    ),
    pytest.mark.skipif(
        importlib.util.find_spec("anthropic") is None,
        reason="anthropic package missing (uv sync --extra anthropic)",
    ),
]

LIVE_JDS = acc.jd_names()[:2]


class Capital(BaseModel):
    country: str
    capital: str


def test_live_structured_json_call() -> None:
    from app.llm.registry import get_provider

    provider = get_provider(Settings(llm_provider="anthropic"))
    result = provider.complete_json(
        system="Answer the question.",
        messages=[Message("user", "What is the capital of France?")],
        schema=Capital,
        max_tokens=200,
    )
    assert result.parsed.capital.strip().lower() == "paris"
    assert result.usage.input_tokens > 0 and result.usage.output_tokens > 0


@pytest.fixture
def live_client(db_client: TestClient) -> TestClient:
    return acc.configure(db_client, "anthropic")


@pytest.mark.db
@pytest.mark.parametrize("jd", LIVE_JDS)
def test_live_acceptance_pipeline_keeps_grounding(live_client: TestClient, jd: str) -> None:
    """A couple of JDs end to end with the real model; every grounding check stays enforced."""
    profile: dict[str, Any] = acc.create_profile(live_client)
    run = acc.try_pipeline(live_client, profile, jd)
    assert isinstance(run, acc.PipelineRun), getattr(run, "error", "")
    for check in (acc.ac4(run), acc.ac5(run), acc.ac7(run)):
        assert check.ok, "; ".join(check.failures)
    meter = acc.provider_meter(live_client)
    assert meter is not None and meter.calls
