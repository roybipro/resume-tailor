"""Run telemetry: one record per LLM-backed operation. Never holds prompts, JD text or keys."""

import json
import logging
from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import Literal, Protocol

RunStatus = Literal["ok", "error", "cache_hit", "fallback"]
"""``fallback``: the LLM failed but a deterministic result was still produced (tailoring)."""

logger = logging.getLogger("app.telemetry")


@dataclass(frozen=True)
class RunRecord:
    kind: str
    prompt_version: str
    provider: str
    model: str
    latency_ms: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0
    est_cost_usd: Decimal | None = None
    """Estimated USD (see ``app.llm.pricing``); ``None`` when the model has no listed price."""
    status: RunStatus = "ok"
    error: str | None = None  # exception class name only
    job_id: str | None = None
    verifier_result: dict[str, int | str] | None = None
    """Verifier counts plus the entailment method and policy, e.g. ``{"rephrased": 3,
    "reverted": 1, "verified": 4, "method": "lexical", "policy": "revert", ...}``."""


class RunRecorder(Protocol):
    def record(self, run: RunRecord) -> None: ...


class InMemoryRunRecorder:
    def __init__(self) -> None:
        self.records: list[RunRecord] = []

    def record(self, run: RunRecord) -> None:
        self.records.append(run)


class LoggingRunRecorder:
    """Emits each record as one JSON log line."""

    def record(self, run: RunRecord) -> None:
        logger.info(json.dumps({"event": "llm_run", **asdict(run)}, sort_keys=True, default=str))
