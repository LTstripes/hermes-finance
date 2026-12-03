"""Current reference payout schedules, separate from reporting-month history."""

import sqlalchemy as sa
from alembic import op

revision = "0076_current_payout_forecasts"
down_revision = "0075_instrument_reference_data"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "current_payout_forecasts",
        sa.Column(
            "position_id",
            sa.Integer(),
            sa.ForeignKey("position_snapshots.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("forecast_version", sa.String(32), primary_key=True),
        sa.Column("provider_uid", sa.String(128), nullable=False),
        sa.Column("position_quantity", sa.Numeric(18, 6), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("events_json", sa.Text(), nullable=False),
    )


def downgrade():
    op.drop_table("current_payout_forecasts")
