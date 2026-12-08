"""Database-backed run recorder (``llm_runs``). Rows hold metrics only, never prompts or JD text."""

import logging
from collections.abc import Iterable
from dataclasses import replace

from sqlalchemy.orm import Session

from app.core.telemetry import RunRecord, RunRecorder
from app.db.models import LOCAL_USER_ID, LlmRun

logger = logging.getLogger(__name__)


class DbRunRecorder:
    """Adds ``llm_runs`` rows to the caller's session; the caller owns the commit."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def record(self, run: RunRecord) -> None:
        self._session.add(
            LlmRun(
                user_id=LOCAL_USER_ID,
                job_id=run.job_id,
                kind=run.kind,
                prompt_version=run.prompt_version,
                provider=run.provider,
                model=run.model,
                latency_ms=run.latency_ms,
                input_tokens=run.input_tokens,
                output_tokens=run.output_tokens,
                cache_write_tokens=run.cache_write_tokens,
                cache_read_tokens=run.cache_read_tokens,
                est_cost_usd=run.est_cost_usd,
                status=run.status,
                error=run.error,
                verifier_result=dict(run.verifier_result) if run.verifier_result else None,
            )
        )


def flush_runs(
    runs: Iterable[RunRecord],
    recorder: RunRecorder,
    db: Session,
    *,
    job_id: str | None = None,
) -> None:
    """Write buffered ``runs`` and commit once. Telemetry is best effort: a failure is logged
    and rolled back, never raised. ``job_id`` (when given) is stamped on every run."""
    try:
        for run in runs:
            recorder.record(replace(run, job_id=job_id) if job_id is not None else run)
        db.commit()
    except Exception:
        logger.exception("failed to record run telemetry")
        db.rollback()
