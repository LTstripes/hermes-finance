"""Preserve source ledgers and add optional reviewed funding and payout decisions."""

import sqlalchemy as sa
from alembic import op

revision = "0087_flow_review"
down_revision = "0086_sber_spending"
branch_labels = None
depends_on = None


def _create(table, *columns):
    op.create_table(
        table,
        sa.Column("id", sa.Integer, primary_key=True),
        *columns,
        sqlite_autoincrement=True,
    )


def upgrade():
    _create(
        "reviewed_funding",
        sa.Column(
            "flow_id",
            sa.String(64),
            sa.ForeignKey("historical_owner_flows.id"),
            nullable=False,
            index=True,
        ),
        sa.Column("bank_id", sa.Integer),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("binding", sa.String(64), nullable=False),
        sa.CheckConstraint("role IN ('outside','unresolved')"),
    )
    _create(
        "funding_observations",
        sa.Column("binding", sa.String(64), nullable=False, index=True),
        sa.Column("before_kopecks", sa.BigInteger, nullable=False),
        sa.Column("after_kopecks", sa.BigInteger, nullable=False),
        sa.Column("reference", sa.String(128), nullable=False),
        sa.CheckConstraint("before_kopecks >= 0 AND after_kopecks >= 0"),
    )
    _create(
        "rule_account_bindings",
        sa.Column(
            "account_id",
            sa.Integer,
            sa.ForeignKey("accounts.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column("token", sa.String(32), nullable=False),
    )
    _create(
        "reinvestment_rules",
        sa.Column("effective_from", sa.Date, nullable=False, unique=True),
        sa.Column("accounts_json", sa.Text, nullable=False),
    )
    _create(
        "income_allocations",
        sa.Column("income_key", sa.String(64), nullable=False, index=True),
        sa.Column(
            "cash_flow_id",
            sa.Integer,
            sa.ForeignKey("investment_cash_flows.id", ondelete="SET NULL"),
        ),
        sa.Column(
            "deposit_id", sa.Integer, sa.ForeignKey("deposit_snapshots.id", ondelete="SET NULL")
        ),
        sa.Column("income_id", sa.Integer, sa.ForeignKey("income_entries.id", ondelete="SET NULL")),
        sa.Column("fact_signature", sa.String(64), nullable=False),
        sa.Column("source_signature", sa.String(64), nullable=False),
        sa.Column("allocations_json", sa.Text, nullable=False),
    )


def downgrade():
    tables = (
        "income_allocations",
        "reinvestment_rules",
        "rule_account_bindings",
        "funding_observations",
        "reviewed_funding",
    )
    if any(
        op.get_bind().exec_driver_sql(f"SELECT 1 FROM {table} LIMIT 1").first() for table in tables
    ):
        raise RuntimeError("Saved funding or reinvestment decisions require forward recovery")
    for table in tables:
        op.drop_table(table)
