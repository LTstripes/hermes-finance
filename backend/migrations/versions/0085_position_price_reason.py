"""Keep the owner's basis for carrying forward a specific last price."""

import sqlalchemy as sa
from alembic import op

revision = "0085_position_price_reason"
down_revision = "0083_month_diary_expenses"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "position_snapshots", sa.Column("price_carry_reason", sa.String(16), nullable=True)
    )


def downgrade() -> None:
    if (
        op.get_bind()
        .execute(
            sa.text("SELECT 1 FROM position_snapshots WHERE price_carry_reason IS NOT NULL LIMIT 1")
        )
        .first()
    ):
        raise RuntimeError("cannot discard confirmed valuation reasons")
    op.drop_column("position_snapshots", "price_carry_reason")
