"""Add ``tailored_edits``: append-only free-text edits of tailored bullets by the user.

``tailored_resumes`` stays immutable; edits (and reverts to the generated text, ``text`` NULL)
live in this table and the latest row per ``(tailored_resume_id, target_id)`` wins. The number
of rows with text is the per-resume "user edits" count (PRD success metric).

Revision ID: 0007_tailored_edits
Revises: 0006_jd_drafts
"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0007_tailored_edits"
down_revision = "0006_jd_drafts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tailored_edits",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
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
        sa.Column("target_id", sa.String(100), nullable=False),
        sa.Column("text", sa.Text(), nullable=True),
        sa.Column("warnings", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("verdict", JSONB, nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index("ix_tailored_edits_user_id", "tailored_edits", ["user_id"])
    op.create_index(
        "ix_tailored_edits_tailored_resume_id", "tailored_edits", ["tailored_resume_id"]
    )


def downgrade() -> None:
    op.drop_table("tailored_edits")
