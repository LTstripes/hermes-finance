"""Permit checked display-name restoration for legacy broker XML originals."""

from alembic import op

revision = "0080_legacy_source_display_name_guard"
down_revision = "0079_broker_money_source_retirements"
branch_labels = None
depends_on = None


def upgrade():
    from hermes_finance.services.source_intake import install_original_filename_sql_guard

    install_original_filename_sql_guard(op.get_bind())


def downgrade():
    connection = op.get_bind()
    connection.exec_driver_sql("DROP TRIGGER IF EXISTS source_intake_originals_update")
    connection.exec_driver_sql(
        "CREATE TRIGGER source_intake_originals_update "
        "BEFORE UPDATE ON source_intake_originals "
        "BEGIN SELECT RAISE(ABORT, 'source intake is append-only'); END"
    )
