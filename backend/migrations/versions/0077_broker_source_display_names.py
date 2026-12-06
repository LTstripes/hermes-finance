"""Retain source basenames for the current-month broker file list."""

import sqlalchemy as sa
from alembic import op

revision = "0077_broker_source_display_names"
down_revision = "0076_current_payout_forecasts"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("source_intake_originals", sa.Column("filename", sa.Text(), nullable=True))


def downgrade():
    op.drop_column("source_intake_originals", "filename")
