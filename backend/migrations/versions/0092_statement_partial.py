"""Retain owner-reviewed partial statement evidence and pending payment decisions."""

import sqlalchemy as sa
from alembic import op

revision = "0092_statement_partial"
down_revision = "0091_saving_renewals"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "spending_operations",
        sa.Column(
            "pending_decision",
            sa.String(8),
            sa.CheckConstraint("pending_decision IN ('accept','exclude')"),
        ),
    )
    op.add_column("spending_uploads", sa.Column("closing_delta_kopecks", sa.BigInteger()))
    op.create_table(
        "spending_partial_statements",
        sa.Column(
            "upload_id", sa.Integer(), sa.ForeignKey("spending_uploads.id"), primary_key=True
        ),
        sa.Column("bank_kopecks", sa.BigInteger(), nullable=False),
        sa.Column("original_pdf", sa.LargeBinary(), nullable=False),
    )


def downgrade():
    if (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT 1 FROM spending_partial_statements UNION ALL "
                "SELECT 1 FROM spending_uploads WHERE closing_delta_kopecks IS NOT NULL UNION ALL "
                "SELECT 1 FROM spending_operations WHERE pending_decision IS NOT NULL LIMIT 1"
            )
        )
        .first()
    ):
        raise RuntimeError("cannot discard reviewed statement evidence")
    op.drop_table("spending_partial_statements")
    op.drop_column("spending_uploads", "closing_delta_kopecks")
    op.drop_column("spending_operations", "pending_decision")
