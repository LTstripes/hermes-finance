"""Independent, versioned annual document evidence. No financial backfill."""

import sqlalchemy as sa
from alembic import op

revision = "0082_annual_tax_facts"
down_revision = "0081_broker_money_occurrence_reupload_index"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "annual_tax_facts",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "account_id",
            sa.Integer,
            sa.ForeignKey("accounts.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("tax_year", sa.Integer, nullable=False),
        sa.Column("line_key", sa.String(64), nullable=False),
        sa.Column(
            "previous_id",
            sa.Integer,
            sa.ForeignKey("annual_tax_facts.id", ondelete="RESTRICT"),
            unique=True,
        ),
        sa.Column("document_json", sa.Text, nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("tax_year BETWEEN 1900 AND 9999", name="ck_annual_tax_year"),
    )
    op.create_index(
        "uq_annual_tax_line",
        "annual_tax_facts",
        ["account_id", "tax_year", "line_key"],
        unique=True,
        sqlite_where=sa.text("previous_id IS NULL"),
    )


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM annual_tax_facts LIMIT 1")).first():
        raise RuntimeError("cannot discard annual document evidence")
    op.drop_table("annual_tax_facts")
