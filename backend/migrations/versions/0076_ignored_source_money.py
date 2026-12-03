"""Allow explicitly ignored source-money observations."""

from alembic import op
from hermes_finance.source_return_proof_schema import install_sql_guards

revision = "0076_ignored_source_money"
down_revision = "0075_instrument_reference_data"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("source_intake_money_classifications") as batch:
        batch.drop_constraint("ck_source_money_classification", type_="check")
        batch.create_check_constraint(
            "ck_source_money_classification",
            "classification IN ('external_deposit','external_withdrawal','coupon','dividend',"
            "'fee','tax','trade_settlement','internal_transfer','ignored','unknown')",
        )
    install_sql_guards(op.get_bind(), scoped=True)


def downgrade():
    if (
        op.get_bind()
        .exec_driver_sql(
            "SELECT 1 FROM source_intake_money_classifications "
            "WHERE classification='ignored' LIMIT 1"
        )
        .first()
    ):
        raise RuntimeError("Saved ignored source-money classifications require forward recovery")
    with op.batch_alter_table("source_intake_money_classifications") as batch:
        batch.drop_constraint("ck_source_money_classification", type_="check")
        batch.create_check_constraint(
            "ck_source_money_classification",
            "classification IN ('external_deposit','external_withdrawal','coupon','dividend',"
            "'fee','tax','trade_settlement','internal_transfer','unknown')",
        )
    install_sql_guards(op.get_bind(), scoped=True)
