from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="RT_", env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    database_url: str = "postgresql+psycopg://resume:resume@localhost:5434/resume_tailor"
    llm_provider: str = "fake"
    anthropic_model: str = "claude-haiku-4-5"
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "llama3.1"
    fernet_key: str | None = None
    storage_dir: str = "./storage"
    max_upload_mb: int = 5
    cors_origins: list[str] = ["http://localhost:5174"]


@lru_cache
def get_settings() -> Settings:
    return Settings()
