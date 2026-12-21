from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr, field_validator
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
    # Also accepts a plain exported ANTHROPIC_API_KEY (the SDK reads it) when this is unset.
    anthropic_api_key: SecretStr | None = None
    anthropic_model: str = "claude-haiku-5-5"
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "llama3.1"
    fernet_key: SecretStr | None = None
    # Previous keys, only used to decrypt during rotation (comma-separated or a JSON list).
    fernet_old_keys: SecretStr = SecretStr("")
    # Where an auto-generated dev key lives; empty = ~/.config/resume-tailor/fernet.key.
    # Deliberately outside storage_dir so the key never sits next to the data it protects.
    fernet_key_file: str = ""
    # When true, never auto-generate a key: RT_FERNET_KEY must be set (use for any real deploy).
    require_fernet_key: bool = False
    storage_dir: str = "./storage"
    max_upload_mb: int = 5
    # Stored upload files with no database row (parsed but never committed) older than this are
    # deleted at startup / by scripts/sweep_uploads.py.
    upload_orphan_ttl_hours: float = 24
    jd_rate_limit_per_minute: int = 30
    render_max_concurrency: int = 2
    # Extra font directories for Typst (os.pathsep separated), added to the system fonts.
    font_paths: str = ""
    # Built web app (web/dist) served by app.serve with the API under /api; empty = not served.
    web_dist: str = ""
    cors_origins: list[str] = ["http://localhost:5174"]
    # Accepted Host headers (DNS-rebinding defence for the unauthenticated local API).
    allowed_hosts: list[str] = ["localhost", "127.0.0.1", "[::1]"]
    # Verifier (FR-10/FR-11). The NLI cross-encoder is used only if the ``ml`` extra is
    # installed AND the model is already in the local Hugging Face cache (never downloaded).
    nli_model: str = "cross-encoder/nli-deberta-v3-xsmall"
    nli_threshold: float = 0.5
    verifier_mode: Literal["revert", "flag"] = "revert"

    @field_validator("fernet_key", "anthropic_api_key", mode="before")
    @classmethod
    def _empty_to_none(cls, value: object) -> object:
        return None if value == "" else value


@lru_cache
def get_settings() -> Settings:
    return Settings()
