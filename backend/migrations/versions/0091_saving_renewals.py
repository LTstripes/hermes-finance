"""Keep confirmed replacements and corrections separate from snapshot balances."""

import sqlalchemy as sa
from alembic import op

revision = "0091_saving_renewals"
down_revision = "0090_diary_labels"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "saving_renewals",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("previous_account_id", sa.Integer, sa.ForeignKey("accounts.id"), nullable=False),
        sa.Column("previous_terms_id", sa.Integer, sa.ForeignKey("saving_contracts.id")),
        sa.Column(
            "terms_id",
            sa.Integer,
            sa.ForeignKey("saving_contracts.id"),
            unique=True,
            nullable=False,
        ),
        sa.Column("parent_id", sa.Integer, sa.ForeignKey("saving_renewals.id")),
        sa.Column("revises_id", sa.Integer, sa.ForeignKey("saving_renewals.id"), unique=True),
        sa.Column("receipt", sa.String(64), unique=True, nullable=False),
        sa.Column("evidence_json", sa.Text, nullable=False),
    )


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM saving_renewals LIMIT 1")).first():
        raise RuntimeError("cannot discard confirmed savings renewals")
    op.drop_table("saving_renewals")
