"""Initial schema: users, profiles and versions, uploads, jobs, runs, resumes, applications.

Revision ID: 0001_initial
Revises:
"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None

LOCAL_USER_ID = "00000000-0000-0000-0000-000000000001"
_NOW = sa.text("now()")


def _id() -> sa.Column[str]:
    return sa.Column("id", sa.String(36), primary_key=True)


def _created() -> sa.Column[sa.DateTime]:
    return sa.Column("created_at", sa.DateTime(timezone=True), server_default=_NOW, nullable=False)


def _user() -> sa.Column[str]:
    return sa.Column(
        "user_id",
        sa.String(36),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    users = op.create_table("users", _id(), _created())

    op.create_table(
        "profiles",
        _id(),
        _user(),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("current_version_id", sa.String(36), nullable=True),
        _created(),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=_NOW, nullable=False),
    )
    op.create_table(
        "profile_versions",
        _id(),
        _user(),
        sa.Column(
            "profile_id",
            sa.String(36),
            sa.ForeignKey("profiles.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("version_number", sa.Integer, nullable=False),
        sa.Column("data", JSONB, nullable=False),
        sa.Column("note", sa.String(500), nullable=False, server_default=""),
        _created(),
        sa.UniqueConstraint("profile_id", "version_number", name="uq_profile_version"),
    )
    op.create_foreign_key(
        "fk_profiles_current_version_id",
        "profiles",
        "profile_versions",
        ["current_version_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.create_table(
        "uploads",
        sa.Column("id", sa.String(36), primary_key=True),
        _user(),
        sa.Column("filename", sa.String(255), nullable=False, server_default=""),
        sa.Column("content_type", sa.String(100), nullable=False, server_default=""),
        sa.Column("size", sa.BigInteger, nullable=False, server_default="0"),
        _created(),
    )
    op.create_table(
        "jobs",
        _id(),
        _user(),
        sa.Column("title", sa.String(200), nullable=False, server_default=""),
        sa.Column("company", sa.String(200), nullable=False, server_default=""),
        sa.Column("url", sa.String(2000), nullable=True),
        sa.Column("jd_text", sa.Text, nullable=False),
        sa.Column("jd_hash", sa.String(64), nullable=False, index=True),
        sa.Column("analysis", JSONB, nullable=True),
        _created(),
    )
    op.create_table(
        "llm_runs",
        _id(),
        _user(),
        sa.Column(
            "job_id",
            sa.String(36),
            sa.ForeignKey("jobs.id", ondelete="SET NULL"),
            nullable=True,
            index=True,
        ),
        sa.Column("kind", sa.String(50), nullable=False),
        sa.Column("prompt_version", sa.String(50), nullable=False, server_default=""),
        sa.Column("provider", sa.String(50), nullable=False, server_default=""),
        sa.Column("model", sa.String(100), nullable=False, server_default=""),
        sa.Column("latency_ms", sa.Integer, nullable=False, server_default="0"),
        sa.Column("input_tokens", sa.Integer, nullable=False, server_default="0"),
        sa.Column("output_tokens", sa.Integer, nullable=False, server_default="0"),
        sa.Column("status", sa.String(30), nullable=False, server_default="ok"),
        sa.Column("error", sa.Text, nullable=True),
        sa.Column("verifier_result", JSONB, nullable=True),
        _created(),
    )
    op.create_table(
        "tailored_resumes",
        _id(),
        _user(),
        sa.Column(
            "job_id",
            sa.String(36),
            sa.ForeignKey("jobs.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "profile_version_id",
            sa.String(36),
            sa.ForeignKey("profile_versions.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("data", JSONB, nullable=False),
        _created(),
    )
    op.create_table(
        "applications",
        _id(),
        _user(),
        sa.Column(
            "job_id",
            sa.String(36),
            sa.ForeignKey("jobs.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "tailored_resume_id",
            sa.String(36),
            sa.ForeignKey("tailored_resumes.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("status", sa.String(30), nullable=False, server_default="saved"),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("notes", sa.Text, nullable=False, server_default=""),
        _created(),
    )

    op.bulk_insert(users, [{"id": LOCAL_USER_ID}])

    # Versions and tailored resumes are immutable history: reject any UPDATE.
    op.execute(
        """
        CREATE FUNCTION rt_reject_update() RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION '% rows are immutable', TG_TABLE_NAME;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    for table in ("profile_versions", "tailored_resumes"):
        op.execute(
            f"CREATE TRIGGER {table}_immutable BEFORE UPDATE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION rt_reject_update()"
        )


def downgrade() -> None:
    op.drop_table("applications")
    op.drop_table("tailored_resumes")
    op.drop_table("llm_runs")
    op.drop_table("jobs")
    op.drop_table("uploads")
    op.drop_constraint("fk_profiles_current_version_id", "profiles", type_="foreignkey")
    op.drop_table("profile_versions")
    op.drop_table("profiles")
    op.drop_table("users")
    op.execute("DROP FUNCTION IF EXISTS rt_reject_update()")
