"""Optional owner decisions, with no backfill of a purchase or a report."""

import sqlalchemy as sa
from alembic import op

revision = "0090_diary_labels"
down_revision = "0089_owner_reference"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("diary_analysis_marks", sa.Column("category", sa.String(128)))
    op.add_column("diary_analysis_marks", sa.Column("expense_type", sa.String(16)))
    op.add_column("diary_analysis_marks", sa.Column("payment_part", sa.Boolean))
    op.add_column("diary_analysis_marks", sa.Column("payment_receipt", sa.String(64)))
    op.add_column("spending_categories", sa.Column("type_selected", sa.Boolean))
    op.create_table(
        "diary_export_labels",
        sa.Column("alias", sa.String(64), primary_key=True),
        sa.Column("label", sa.String(64), nullable=False),
    )


def downgrade():
    if (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT 1 FROM diary_export_labels UNION ALL "
                "SELECT 1 FROM spending_categories WHERE type_selected IS NOT NULL UNION ALL "
                "SELECT 1 FROM diary_analysis_marks WHERE category IS NOT NULL "
                "OR expense_type IS NOT NULL OR payment_part IS NOT NULL "
                "OR payment_receipt IS NOT NULL LIMIT 1"
            )
        )
        .first()
    ):
        raise RuntimeError("cannot discard saved diary classifications")
    op.drop_table("diary_export_labels")
    op.drop_column("spending_categories", "type_selected")
    for name in ("payment_receipt", "payment_part", "expense_type", "category"):
        op.drop_column("diary_analysis_marks", name)
