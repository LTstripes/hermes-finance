"""Confirmed savings-account movements for composition returns."""

import sqlalchemy as sa
from alembic import op

revision = "0074_deposit_return_evidence"
down_revision = "0073_alfa_savings_links"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "deposit_return_evidence",
        sa.Column(
            "snapshot_id",
            sa.Integer(),
            sa.ForeignKey("deposit_snapshots.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("schedule_json", sa.Text(), nullable=False),
    )


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM deposit_return_evidence LIMIT 1")).first():
        raise RuntimeError("Saved deposit return evidence requires forward recovery")
    op.drop_table("deposit_return_evidence")
