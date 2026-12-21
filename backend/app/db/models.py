"""ORM models for the initial MVP schema (single local user; every table has ``user_id``).

``profile_versions`` and ``tailored_resumes`` are immutable: a database trigger (see migration
``0001_initial``) rejects UPDATEs, so history can only grow or be deleted with its owner.

Columns typed ``EncryptedText`` / ``EncryptedJSON`` (``app.db.types``) hold resume, JD, note and
letter content as Fernet tokens (migration ``0010_encrypt_columns``); SQL can only test them for
``NULL``. Job title/company/URL, hashes, IDs, statuses, timestamps and telemetry stay plaintext.
"""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.types import EncryptedJSON, EncryptedText

LOCAL_USER_ID = "00000000-0000-0000-0000-000000000001"
"""The one fixed local user (see docs/PLAN.md: single-user MVP)."""


def _uuid() -> str:
    return str(uuid.uuid4())


def _pk() -> Mapped[str]:
    return mapped_column(String(36), primary_key=True, default=_uuid)


def _created_at() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


def _user_fk() -> Mapped[str]:
    return mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = _pk()
    created_at: Mapped[datetime] = _created_at()


class Profile(Base):
    __tablename__ = "profiles"

    id: Mapped[str] = _pk()
    user_id: Mapped[str] = _user_fk()
    name: Mapped[str] = mapped_column(EncryptedText, nullable=False)
    current_version_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey(
            "profile_versions.id",
            ondelete="SET NULL",
            use_alter=True,
            name="fk_profiles_current_version_id",
        ),
        nullable=True,
    )
    upload_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("uploads.id", ondelete="SET NULL"), nullable=True
    )
    """The resume upload this profile was parsed from (removed together with the profile)."""
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class ProfileVersion(Base):
    __tablename__ = "profile_versions"
    __table_args__ = (UniqueConstraint("profile_id", "version_number", name="uq_profile_version"),)

    id: Mapped[str] = _pk()
    user_id: Mapped[str] = _user_fk()
    profile_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("profiles.id", ondelete="CASCADE"), nullable=False, index=True
    )
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    data: Mapped[dict[str, Any]] = mapped_column(EncryptedJSON, nullable=False)
    note: Mapped[str] = mapped_column(EncryptedText, nullable=False, default="")
    created_at: Mapped[datetime] = _created_at()


class Upload(Base):
    __tablename__ = "uploads"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    """The storage upload ID (see ``app.parsing.storage``)."""
    user_id: Mapped[str] = _user_fk()
    filename: Mapped[str] = mapped_column(EncryptedText, nullable=False, default="")
    content_type: Mapped[str] = mapped_column(String(100), nullable=False, default="")
    # Stored (encrypted) size in bytes, not the plaintext length.
    size: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    created_at: Mapped[datetime] = _created_at()


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        Index("ix_jobs_user_created", "user_id", "created_at"),
        # The JD cache lookup: newest job for (user, cache key).
        Index("ix_jobs_user_cache_key_created", "user_id", "analysis_cache_key", "created_at"),
    )

    id: Mapped[str] = _pk()
    user_id: Mapped[str] = _user_fk()
    title: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    company: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    url: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    jd_text: Mapped[str] = mapped_column(EncryptedText, nullable=False)
    jd_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    analysis: Mapped[dict[str, Any] | None] = mapped_column(EncryptedJSON, nullable=True)
    analysis_cache_key: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    created_at: Mapped[datetime] = _created_at()


class JdDraft(Base):
    """A JD captured by the browser extension, waiting to be imported into the New job form.

    ``url`` is stored for display only and is never fetched by the backend.
    """

    __tablename__ = "jd_drafts"

    id: Mapped[str] = _pk()
    user_id: Mapped[str] = _user_fk()
    jd_text: Mapped[str] = mapped_column(EncryptedText, nullable=False)
    title: Mapped[str | None] = mapped_column(String(200), nullable=True)
    company: Mapped[str | None] = mapped_column(String(200), nullable=True)
    url: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    created_at: Mapped[datetime] = _created_at()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class LlmRun(Base):
    """Telemetry for one LLM call (no prompt or resume text is stored here)."""

    __tablename__ = "llm_runs"

    id: Mapped[str] = _pk()
    user_id: Mapped[str] = _user_fk()
    job_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True, index=True
    )
    kind: Mapped[str] = mapped_column(String(50), nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(50), nullable=False, default="")
    provider: Mapped[str] = mapped_column(String(50), nullable=False, default="")
    model: Mapped[str] = mapped_column(String(100), nullable=False, default="")
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cache_write_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cache_read_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    est_cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6), nullable=True)
    """Estimated USD cost (``app.llm.pricing``); NULL for unpriced models and pre-0009 rows."""
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="ok")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    verifier_result: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = _created_at()


class TailoredResume(Base):
    __tablename__ = "tailored_resumes"
    __table_args__ = (Index("ix_tailored_resumes_user_created", "user_id", "created_at"),)

    id: Mapped[str] = _pk()
    user_id: Mapped[str] = _user_fk()
    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    profile_version_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("profile_versions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    data: Mapped[dict[str, Any]] = mapped_column(EncryptedJSON, nullable=False)
    report: Mapped[dict[str, Any] | None] = mapped_column(EncryptedJSON, nullable=True)
    """Tailoring + verification report (migration ``0003_tailored_report``); ``None`` for
    rows stored before it existed."""
    created_at: Mapped[datetime] = _created_at()


class Application(Base):
    __tablename__ = "applications"
    __table_args__ = (Index("ix_applications_user_created", "user_id", "created_at"),)

    id: Mapped[str] = _pk()
    user_id: Mapped[str] = _user_fk()
    job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    tailored_resume_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("tailored_resumes.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    status: Mapped[str] = mapped_column(String(30), nullable=False, default="draft")
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    callback: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    """The employer answered with a screen or interview (PRD metric "interview callback rate",
    self-reported). Kept apart from ``status`` so a later rejection does not erase it; statuses
    ``interviewing`` and ``offer`` imply it (migration ``0012_application_callback``)."""
    notes: Mapped[str] = mapped_column(EncryptedText, nullable=False, default="")
    created_at: Mapped[datetime] = _created_at()


class TailoredDecision(Base):
    """One accept/reject decision on a tailored bullet (or the summary). Append-only: the latest
    decision per ``(tailored_resume_id, target_id)`` wins (migration ``0004_bullet_decisions``)."""

    __tablename__ = "tailored_decisions"
    __table_args__ = (
        CheckConstraint("decision IN ('accept', 'reject')", name="ck_tailored_decisions_value"),
        # "Latest decision per target": filtered by resume, grouped by target, ordered by id.
        Index("ix_tailored_decisions_resume_target_id", "tailored_resume_id", "target_id", "id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = _user_fk()
    tailored_resume_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("tailored_resumes.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    target_id: Mapped[str] = mapped_column(String(100), nullable=False)
    """A bullet ID (the profile bullet it cites) or ``"summary"``."""
    decision: Mapped[str] = mapped_column(String(10), nullable=False)
    created_at: Mapped[datetime] = _created_at()


class TailoredEdit(Base):
    """One free-text edit of a tailored bullet by the user, or a revert to the generated text.

    Append-only like ``tailored_decisions`` (migration ``0007_tailored_edits``): the latest row
    per ``(tailored_resume_id, target_id)`` wins. ``text`` is ``None`` for a revert. Each row
    with text counts as one user edit (PRD metric "user edits per tailored resume").
    ``warnings`` holds the grounding problems the verifier found in the edit (numbers, skills,
    number relations / negation not backed by the cited source); ``verdict`` is the full
    verifier verdict, kept for observability."""

    __tablename__ = "tailored_edits"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = _user_fk()
    tailored_resume_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("tailored_resumes.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    target_id: Mapped[str] = mapped_column(String(100), nullable=False)
    """The bullet ID (the profile bullet it cites)."""
    text: Mapped[str | None] = mapped_column(EncryptedText, nullable=True)
    warnings: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    verdict: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = _created_at()


class CoverLetter(Base):
    """A generated cover letter (FR-13). Immutable like ``tailored_resumes`` (migration
    ``0005_cover_letters``); deleted with its tailored resume."""

    __tablename__ = "cover_letters"

    id: Mapped[str] = _pk()
    user_id: Mapped[str] = _user_fk()
    tailored_resume_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("tailored_resumes.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    data: Mapped[dict[str, Any]] = mapped_column(EncryptedJSON, nullable=False)
    report: Mapped[dict[str, Any]] = mapped_column(EncryptedJSON, nullable=False)
    created_at: Mapped[datetime] = _created_at()
