"""Append-only owner bond facts and independent savings terms."""

import sqlalchemy as sa
from alembic import op

revision = "0089_owner_reference"
down_revision = "0088_diary_analysis"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "saving_contracts",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "account_id",
            sa.Integer,
            sa.ForeignKey("accounts.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("effective_on", sa.Date, nullable=False),
        sa.Column("revision", sa.Integer, nullable=False),
        sa.Column("terms_json", sa.Text, nullable=False),
        sa.UniqueConstraint("account_id", "effective_on", "revision"),
    )
    op.create_table(
        "bond_facts",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("isin", sa.String(12), nullable=False),
        sa.Column("field", sa.String(128), nullable=False),
        sa.Column("value_json", sa.Text, nullable=False),
        sa.Column("source", sa.String(512), nullable=False),
        sa.Column("published_on", sa.Date),
        sa.Column("checked_on", sa.Date, nullable=False),
    )
    op.create_index("ix_bond_facts_lookup", "bond_facts", ["isin", "field"])


def downgrade():
    if (
        op.get_bind()
        .execute(
            sa.text("SELECT 1 FROM bond_facts UNION ALL SELECT 1 FROM saving_contracts LIMIT 1")
        )
        .first()
    ):
        raise RuntimeError("cannot discard confirmed reference history")
    op.drop_table("bond_facts")
    op.drop_table("saving_contracts")
