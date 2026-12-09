"""Link ``profiles`` to the upload they were parsed from.

Revision ID: 0008_profile_upload
Revises: 0007_tailored_edits
"""

import sqlalchemy as sa

from alembic import op

revision = "0008_profile_upload"
down_revision = "0007_tailored_edits"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("profiles", sa.Column("upload_id", sa.String(36), nullable=True))
    op.create_foreign_key(
        "fk_profiles_upload_id", "profiles", "uploads", ["upload_id"], ["id"], ondelete="SET NULL"
    )


def downgrade() -> None:
    op.drop_constraint("fk_profiles_upload_id", "profiles", type_="foreignkey")
    op.drop_column("profiles", "upload_id")
