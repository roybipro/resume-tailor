"""Add ``tailored_decisions``: append-only accept/reject decisions on tailored bullets.

``tailored_resumes`` stays immutable; the user's choices live in this table and the latest row
per ``(tailored_resume_id, target_id)`` wins.

Revision ID: 0004_bullet_decisions
Revises: 0003_tailored_report
"""

import sqlalchemy as sa

from alembic import op

revision = "0004_bullet_decisions"
down_revision = "0003_tailored_report"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tailored_decisions",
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
        sa.Column("decision", sa.String(10), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("decision IN ('accept', 'reject')", name="ck_tailored_decisions_value"),
    )
    op.create_index("ix_tailored_decisions_user_id", "tailored_decisions", ["user_id"])
    op.create_index(
        "ix_tailored_decisions_tailored_resume_id", "tailored_decisions", ["tailored_resume_id"]
    )


def downgrade() -> None:
    op.drop_table("tailored_decisions")
