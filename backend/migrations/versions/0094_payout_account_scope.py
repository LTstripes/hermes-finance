"""Preserve the previous account flags for closed payout forecasts on a settings change."""

import sqlalchemy as sa
from alembic import op

revision = "0094_payout_account_scope"
down_revision = "0093_net_receipts"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "payout_account_scopes",
        sa.Column(
            "reporting_month_id",
            sa.Integer(),
            sa.ForeignKey("reporting_months.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "account_id",
            sa.Integer(),
            sa.ForeignKey("accounts.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("include_in_capital", sa.Boolean(), nullable=False),
        sa.Column("include_in_returns", sa.Boolean(), nullable=False),
    )


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM payout_account_scopes LIMIT 1")).first():
        raise RuntimeError("cannot discard closed payout membership")
    op.drop_table("payout_account_scopes")
