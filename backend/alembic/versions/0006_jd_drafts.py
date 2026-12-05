"""Add ``jd_drafts``: job descriptions sent by the browser extension, valid for 24 hours.

Revision ID: 0006_jd_drafts
Revises: 0005_cover_letters
"""

import sqlalchemy as sa

from alembic import op

revision = "0006_jd_drafts"
down_revision = "0005_cover_letters"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "jd_drafts",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "user_id",
            sa.String(36),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("jd_text", sa.Text(), nullable=False),
        sa.Column("title", sa.String(200), nullable=True),
        sa.Column("company", sa.String(200), nullable=True),
        sa.Column("url", sa.String(2000), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_jd_drafts_user_id", "jd_drafts", ["user_id"])


def downgrade() -> None:
    op.drop_table("jd_drafts")
