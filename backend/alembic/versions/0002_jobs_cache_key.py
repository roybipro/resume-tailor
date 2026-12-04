"""Add ``jobs.analysis_cache_key`` so JD analyses can be reused across requests.

Revision ID: 0002_jobs_cache_key
Revises: 0001_initial
"""

import sqlalchemy as sa

from alembic import op

revision = "0002_jobs_cache_key"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("analysis_cache_key", sa.String(64), nullable=True))
    op.create_index("ix_jobs_analysis_cache_key", "jobs", ["analysis_cache_key"])


def downgrade() -> None:
    op.drop_index("ix_jobs_analysis_cache_key", table_name="jobs")
    op.drop_column("jobs", "analysis_cache_key")
