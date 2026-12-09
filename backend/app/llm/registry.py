from app.core.config import Settings
from app.llm.base import LLMProvider, LLMUnavailableError


def get_provider(settings: Settings) -> LLMProvider:
    """Pick the provider named by ``settings.llm_provider`` (fake | anthropic | ollama)."""
    choice = settings.llm_provider.strip().lower()
    if choice == "fake":
        from app.llm.fake import FakeProvider

        return FakeProvider()
    if choice == "anthropic":
        from app.llm.anthropic_provider import AnthropicProvider

        key = settings.anthropic_api_key
        return AnthropicProvider(
            settings.anthropic_model, api_key=key.get_secret_value() if key else None
        )
    if choice == "ollama":
        from app.llm.ollama_provider import OllamaProvider

        return OllamaProvider(settings.ollama_base_url, settings.ollama_model)
    raise LLMUnavailableError(
        f"Unknown LLM provider '{settings.llm_provider}' (expected fake, anthropic or ollama)"
    )
