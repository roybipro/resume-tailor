"""Self-reported interview callback on applications (PRD metric "interview callback rate").

Revision ID: 0012_application_callback
Revises: 0011_query_indexes
"""

import sqlalchemy as sa

from alembic import op

revision = "0012_application_callback"
down_revision = "0011_query_indexes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "applications",
        sa.Column("callback", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    # An application already interviewing or with an offer got a callback.
    op.execute("UPDATE applications SET callback = true WHERE status IN ('interviewing', 'offer')")


def downgrade() -> None:
    op.drop_column("applications", "callback")
