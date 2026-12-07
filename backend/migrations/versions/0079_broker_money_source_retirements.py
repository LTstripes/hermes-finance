"""Retain permanent Money ownership when its exclusive payout target is withdrawn."""

import sqlalchemy as sa
from alembic import op

revision = "0079_broker_money_source_retirements"
down_revision = "0078_investment_proof_display_names"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("broker_money_occurrence_owners", recreate="always") as batch:
        batch.drop_constraint("ck_broker_money_target", type_="check")
        batch.add_column(sa.Column("retired_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("retirement_request_id", sa.String(64), nullable=True))
        batch.add_column(sa.Column("retired_investment_cash_flow_id", sa.Integer(), nullable=True))
        batch.create_check_constraint(
            "ck_broker_money_target",
            "(role IN ('coupon','dividend') AND historical_owner_flow_id IS NULL AND "
            "((investment_cash_flow_id IS NOT NULL AND retired_at IS NULL AND "
            "retirement_request_id IS NULL AND retired_investment_cash_flow_id IS NULL) OR "
            "(retired_at IS NOT NULL AND retirement_request_id IS NOT NULL AND "
            "((investment_cash_flow_id IS NOT NULL AND retired_investment_cash_flow_id IS NULL) "
            "OR (investment_cash_flow_id IS NULL AND retired_investment_cash_flow_id IS NOT NULL))))) "
            "OR (role = 'account_funding' AND historical_owner_flow_id IS NOT NULL AND "
            "investment_cash_flow_id IS NULL AND retired_investment_cash_flow_id IS NULL AND "
            "((retired_at IS NULL AND retirement_request_id IS NULL) OR "
            "(retired_at IS NOT NULL AND retirement_request_id IS NOT NULL)))",
        )


def downgrade():
    connection = op.get_bind()
    if connection.execute(
        sa.text("SELECT COUNT(*) FROM broker_money_occurrence_owners WHERE retired_at IS NOT NULL")
    ).scalar():
        raise RuntimeError("cannot downgrade source-retired permanent Money ownership")
    with op.batch_alter_table("broker_money_occurrence_owners", recreate="always") as batch:
        batch.drop_constraint("ck_broker_money_target", type_="check")
        batch.drop_column("retired_investment_cash_flow_id")
        batch.drop_column("retirement_request_id")
        batch.drop_column("retired_at")
        batch.create_check_constraint(
            "ck_broker_money_target",
            "(role IN ('coupon', 'dividend') AND investment_cash_flow_id IS NOT NULL AND "
            "historical_owner_flow_id IS NULL) OR (role = 'account_funding' AND "
            "historical_owner_flow_id IS NOT NULL AND investment_cash_flow_id IS NULL)",
        )
