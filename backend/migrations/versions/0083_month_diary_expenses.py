"""Opt-in diary receipts, no backfill of existing reports."""

import sqlalchemy as sa
from alembic import op

revision = "0083_month_diary_expenses"
down_revision = "0082_annual_tax_facts"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "month_diary_expenses",
        sa.Column(
            "reporting_month_id",
            sa.Integer,
            sa.ForeignKey("reporting_months.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("receipt_json", sa.Text, nullable=False),
    )


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM month_diary_expenses LIMIT 1")).first():
        raise RuntimeError("cannot discard accepted expense receipts")
    op.drop_table("month_diary_expenses")
