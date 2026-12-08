"""Cache-token and estimated-cost columns on ``llm_runs``.

Revision ID: 0008_llm_run_cost
Revises: 0007_profile_upload
"""

import sqlalchemy as sa

from alembic import op

revision = "0008_llm_run_cost"
down_revision = "0007_profile_upload"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("llm_runs", sa.Column("cache_write_tokens", sa.Integer(), nullable=True))
    op.add_column("llm_runs", sa.Column("cache_read_tokens", sa.Integer(), nullable=True))
    op.add_column("llm_runs", sa.Column("est_cost_usd", sa.Numeric(12, 6), nullable=True))


def downgrade() -> None:
    op.drop_column("llm_runs", "est_cost_usd")
    op.drop_column("llm_runs", "cache_read_tokens")
    op.drop_column("llm_runs", "cache_write_tokens")
