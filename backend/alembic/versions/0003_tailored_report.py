"""Add ``tailored_resumes.report``: the tailoring/verification report, written on INSERT.

The immutability trigger from ``0001_initial`` still rejects every UPDATE of the row, so the
report can never be changed after the resume is stored.

Revision ID: 0003_tailored_report
Revises: 0002_jobs_cache_key
"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0003_tailored_report"
down_revision = "0002_jobs_cache_key"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tailored_resumes", sa.Column("report", JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("tailored_resumes", "report")
