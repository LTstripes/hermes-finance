"""Allow re-owning Money occurrences after source retirement."""

import sqlalchemy as sa
from alembic import op

revision = "0081_broker_money_occurrence_reupload_index"
down_revision = "0080_legacy_source_display_name_guard"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("broker_money_occurrence_owners", recreate="always") as batch:
        batch.drop_constraint("uq_broker_money_occurrence", type_="unique")
    op.create_index(
        "uq_broker_money_occurrence_active",
        "broker_money_occurrence_owners",
        ["import_id", "section", "ordinal"],
        unique=True,
        sqlite_where=sa.text("retired_at IS NULL"),
    )


def downgrade():
    connection = op.get_bind()
    duplicates = connection.execute(
        sa.text(
            "SELECT 1 FROM broker_money_occurrence_owners "
            "GROUP BY import_id, section, ordinal HAVING COUNT(*) > 1 LIMIT 1"
        )
    ).first()
    if duplicates is not None:
        raise RuntimeError("cannot downgrade re-owned retired Money occurrences")
    op.drop_index("uq_broker_money_occurrence_active", table_name="broker_money_occurrence_owners")
    with op.batch_alter_table("broker_money_occurrence_owners", recreate="always") as batch:
        batch.create_unique_constraint(
            "uq_broker_money_occurrence",
            ["import_id", "section", "ordinal"],
        )
