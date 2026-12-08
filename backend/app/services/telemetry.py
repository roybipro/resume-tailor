"""Database-backed run recorder (``llm_runs``). Rows hold metrics only, never prompts or JD text."""

from sqlalchemy.orm import Session

from app.core.telemetry import RunRecord
from app.db.models import LOCAL_USER_ID, LlmRun


class DbRunRecorder:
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
        self._session.commit()
