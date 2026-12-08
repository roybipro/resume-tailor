"""Read-only disclosure of the configured language-model provider."""

from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel

from app.core.config import get_settings

router = APIRouter(tags=["settings"])


class LlmInfo(BaseModel):
    provider: Literal["fake", "anthropic", "ollama"]
    model: str | None
    remote: bool


@router.get("/settings/llm")
def get_llm_info() -> LlmInfo:
    settings = get_settings()
    name = settings.llm_provider.strip().lower()
    if name == "anthropic":
        return LlmInfo(provider="anthropic", model=settings.anthropic_model, remote=True)
    if name == "ollama":
        return LlmInfo(provider="ollama", model=settings.ollama_model, remote=False)
    return LlmInfo(provider="fake", model=None, remote=False)
