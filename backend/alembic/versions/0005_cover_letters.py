"""Add ``cover_letters``: generated cover letters, immutable like ``tailored_resumes``.

The ``rt_reject_update()`` trigger function from ``0001_initial`` rejects every UPDATE, so a
stored letter (and its report) can only be read or deleted with its tailored resume / owner.

Revision ID: 0005_cover_letters
Revises: 0004_bullet_decisions
"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0005_cover_letters"
down_revision = "0004_bullet_decisions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "cover_letters",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "user_id",
            sa.String(36),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "tailored_resume_id",
            sa.String(36),
            sa.ForeignKey("tailored_resumes.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("data", JSONB(), nullable=False),
        sa.Column("report", JSONB(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index("ix_cover_letters_user_id", "cover_letters", ["user_id"])
    op.create_index("ix_cover_letters_tailored_resume_id", "cover_letters", ["tailored_resume_id"])
    op.execute(
        "CREATE TRIGGER cover_letters_immutable BEFORE UPDATE ON cover_letters "
        "FOR EACH ROW EXECUTE FUNCTION rt_reject_update()"
    )


def downgrade() -> None:
    op.drop_table("cover_letters")
