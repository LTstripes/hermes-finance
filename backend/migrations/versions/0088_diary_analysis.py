"""Optional analysis choices and the provenance of new mortgage snapshots."""

import sqlalchemy as sa
from alembic import op

revision = "0088_diary_analysis"
down_revision = "0086_sber_spending"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "property_balance_sources",
        sa.Column(
            "property_id",
            sa.Integer,
            sa.ForeignKey("property_snapshots.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("origin", sa.String(12), nullable=False),
        sa.Column("observed_on", sa.Date),
        sa.Column("balance_kopecks", sa.BigInteger, nullable=False),
        sa.CheckConstraint("origin IN ('confirmed','carried') AND balance_kopecks >= 0"),
    )
    op.create_table(
        "diary_analysis_marks",
        sa.Column("receipt", sa.String(64), primary_key=True),
        sa.Column(
            "operation_id", sa.Integer, sa.ForeignKey("spending_operations.id", ondelete="CASCADE")
        ),
        sa.Column("entry_id", sa.Integer, sa.ForeignKey("expense_entries.id", ondelete="CASCADE")),
        sa.Column("cadence", sa.String(20)),
        sa.Column("mortgage", sa.String(20)),
        sa.Column("event", sa.String(80)),
        sa.Column("group_name", sa.String(64)),
        sa.Column("refund_of", sa.String(64)),
        sa.CheckConstraint("(operation_id IS NULL) <> (entry_id IS NULL)"),
    )
    op.create_table(
        "diary_analysis_groups",
        sa.Column("alias", sa.String(64), primary_key=True),
        sa.Column("group_name", sa.String(64), nullable=False),
    )
    op.create_table(
        "diary_analysis_preferences",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("threshold_kopecks", sa.BigInteger, nullable=False),
        sa.CheckConstraint("id = 1 AND threshold_kopecks > 0"),
    )


def downgrade():
    tables = (
        "diary_analysis_preferences",
        "diary_analysis_groups",
        "diary_analysis_marks",
        "property_balance_sources",
    )
    for table in tables:
        if op.get_bind().execute(sa.text(f"SELECT 1 FROM {table} LIMIT 1")).first():
            raise RuntimeError("cannot discard saved diary decisions or mortgage evidence")
    for table in tables:
        op.drop_table(table)
