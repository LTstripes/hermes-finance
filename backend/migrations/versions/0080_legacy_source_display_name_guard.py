"""Permit checked display-name restoration for legacy broker XML originals."""

from alembic import op
from sqlalchemy import inspect

revision = "0080_legacy_source_display_name_guard"
down_revision = "0079_broker_money_source_retirements"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    columns = inspect(connection).get_columns("source_intake_originals")
    names = {column["name"] for column in columns}
    if "filename" not in names:
        raise RuntimeError("source_intake_originals.filename migration is missing")
    immutable = [column["name"] for column in columns if column["name"] != "filename"]
    changed = " OR ".join(f'OLD."{name}" IS NOT NEW."{name}"' for name in immutable)
    connection.exec_driver_sql("DROP TRIGGER IF EXISTS source_intake_originals_update")
    connection.exec_driver_sql(
        "CREATE TRIGGER source_intake_originals_update "
        "BEFORE UPDATE ON source_intake_originals "
        "WHEN (" + changed + ") OR OLD.filename IS NOT NULL OR NEW.filename IS NULL "
        "OR NEW.filename = '' OR length(NEW.filename) > 255 "
        "OR instr(NEW.filename, '/') > 0 OR instr(NEW.filename, char(92)) > 0 "
        "BEGIN SELECT RAISE(ABORT, 'source intake is append-only'); END"
    )


def downgrade():
    connection = op.get_bind()
    connection.exec_driver_sql("DROP TRIGGER IF EXISTS source_intake_originals_update")
    connection.exec_driver_sql(
        "CREATE TRIGGER source_intake_originals_update "
        "BEFORE UPDATE ON source_intake_originals "
        "BEGIN SELECT RAISE(ABORT, 'source intake is append-only'); END"
    )
