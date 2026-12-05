from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_REPO_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="RT_",
        env_file=(_REPO_ROOT / ".env", ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = "postgresql+psycopg://resume:resume@localhost:5434/resume_tailor"
    llm_provider: str = "fake"
    anthropic_model: str = "claude-haiku-4-5"
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "llama3.1"
    fernet_key: str | None = None
    storage_dir: str = "./storage"
    max_upload_mb: int = 5
    jd_rate_limit_per_minute: int = 30
    render_max_concurrency: int = 2
    cors_origins: list[str] = ["http://localhost:5174"]
    # Allow-list pattern for browser-extension origins (Chrome extension IDs are 32 chars a-p).
    # Set to an empty string to disable; pin it to your own extension ID to be stricter.
    cors_origin_regex: str | None = r"^chrome-extension://[a-p]{32}$"
    # Verifier (FR-10/FR-11). The NLI cross-encoder is used only if the ``ml`` extra is
    # installed AND the model is already in the local Hugging Face cache (never downloaded).
    nli_model: str = "cross-encoder/nli-deberta-v3-xsmall"
    nli_threshold: float = 0.5
    verifier_mode: Literal["revert", "flag"] = "revert"

    @field_validator("fernet_key", "cors_origin_regex", mode="before")
    @classmethod
    def _empty_to_none(cls, value: object) -> object:
        return None if value == "" else value


@lru_cache
def get_settings() -> Settings:
    return Settings()
