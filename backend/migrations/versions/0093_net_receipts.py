"""Separate unknown payroll components from a confirmed zero."""

import sqlalchemy as sa
from alembic import op

revision = "0093_net_receipts"
down_revision = "0092_statement_partial"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("income_entries") as batch:
        for name in ("gross_amount_kopecks", "tax_amount_kopecks"):
            batch.alter_column(name, existing_type=sa.BigInteger(), nullable=True)
        batch.create_check_constraint(
            "ck_income_entries_components",
            "(gross_amount_kopecks IS NOT NULL AND tax_amount_kopecks IS NOT NULL) OR "
            "(income_type IN ('salary', 'bonus') AND gross_amount_kopecks IS NULL AND "
            "tax_amount_kopecks IS NULL AND net_amount_kopecks > 0)",
        )


def downgrade():
    if (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT 1 FROM income_entries WHERE gross_amount_kopecks IS NULL OR tax_amount_kopecks IS NULL LIMIT 1"
            )
        )
        .first()
    ):
        raise RuntimeError("cannot discard unknown payroll components")
    with op.batch_alter_table("income_entries") as batch:
        batch.drop_constraint("ck_income_entries_components", type_="check")
        for name in ("gross_amount_kopecks", "tax_amount_kopecks"):
            batch.alter_column(name, existing_type=sa.BigInteger(), nullable=False)
