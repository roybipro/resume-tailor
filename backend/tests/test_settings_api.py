import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings


@pytest.mark.parametrize(
    ("provider", "model", "remote"),
    [
        ("fake", None, False),
        ("anthropic", "claude-test", True),
        ("ollama", "llama-test", False),
    ],
)
def test_llm_info(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    model: str | None,
    remote: bool,
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "llm_provider", provider)
    monkeypatch.setattr(settings, "anthropic_model", "claude-test")
    monkeypatch.setattr(settings, "ollama_model", "llama-test")
    response = client.get("/settings/llm")
    assert response.status_code == 200
    assert response.json() == {"provider": provider, "model": model, "remote": remote}
