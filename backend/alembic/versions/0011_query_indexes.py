"""Composite indexes for the list / cache / decision queries and the applications FK.

Revision ID: 0011_query_indexes
Revises: 0010_encrypt_columns
"""

from alembic import op

revision = "0011_query_indexes"
down_revision = "0010_encrypt_columns"
branch_labels = None
depends_on = None

INDEXES = [
    ("ix_jobs_user_created", "jobs", ["user_id", "created_at"]),
    ("ix_jobs_user_cache_key_created", "jobs", ["user_id", "analysis_cache_key", "created_at"]),
    ("ix_tailored_resumes_user_created", "tailored_resumes", ["user_id", "created_at"]),
    ("ix_applications_user_created", "applications", ["user_id", "created_at"]),
    ("ix_applications_tailored_resume_id", "applications", ["tailored_resume_id"]),
    (
        "ix_tailored_decisions_resume_target_id",
        "tailored_decisions",
        ["tailored_resume_id", "target_id", "id"],
    ),
]


def upgrade() -> None:
    for name, table, columns in INDEXES:
        op.create_index(name, table, columns)


def downgrade() -> None:
    for name, table, _ in reversed(INDEXES):
        op.drop_index(name, table_name=table)
