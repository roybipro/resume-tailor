"""Persistence for analyzed jobs and the DB-backed JD analysis cache."""

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import LOCAL_USER_ID, Job
from app.schemas.jd import JDAnalysis


class DbJDCache:
    """Reads cached analyses from ``jobs.analysis_cache_key``.

    ``set`` is intentionally a no-op: the analysis (and its cache key) is persisted with the job
    row by :func:`create_job`, so the cache entry and the job are one atomic write.
    """

    def __init__(self, session: Session, *, end_read: bool = False) -> None:
        self._session = session
        self._end_read = end_read
        """End the read transaction after each lookup so a following slow (LLM) call does not
        hold a database connection open."""

    def get(self, key: str) -> JDAnalysis | None:
        data = self._session.scalars(
            select(Job.analysis)
            .where(
                Job.user_id == LOCAL_USER_ID,
                Job.analysis_cache_key == key,
                Job.analysis.is_not(None),
            )
            .order_by(Job.created_at.desc())
            .limit(1)
        ).first()
        if self._end_read:
            self._session.commit()
        return JDAnalysis.model_validate(data) if data else None

    def set(self, key: str, value: JDAnalysis) -> None:
        return None


def find_cached_job(session: Session, key: str, url: str | None) -> Job | None:
    """The newest analyzed job with this cache key and the same ``url``, if any."""
    return session.scalars(
        select(Job)
        .where(
            Job.user_id == LOCAL_USER_ID,
            Job.analysis_cache_key == key,
            Job.analysis.is_not(None),
            Job.url.is_(None) if url is None else Job.url == url,
        )
        .order_by(Job.created_at.desc(), Job.id.desc())
        .limit(1)
    ).first()


def create_job(
    session: Session,
    *,
    title: str,
    company: str,
    url: str | None,
    jd_text: str,
    jd_hash: str,
    analysis: JDAnalysis,
    cache_key: str,
) -> Job:
    job = Job(
        user_id=LOCAL_USER_ID,
        title=title,
        company=company,
        url=url,
        jd_text=jd_text,
        jd_hash=jd_hash,
        analysis=analysis.model_dump(mode="json"),
        analysis_cache_key=cache_key,
        created_at=datetime.now(UTC),
    )
    session.add(job)
    session.flush()
    return job
