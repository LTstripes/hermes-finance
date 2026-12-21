"""0084 SQL shared with metadata-created databases. Keep this revision frozen."""

from hermes_finance.services.broker_proof_scopes import FIELDS


def install(connection, *, legacy=False):
    # Retain the original trigger bodies (including Skip retirement) and change
    # only which UPDATE columns are meaningful. Never alter published migrations.
    for name, table in (
        ("correction_change_accounts_update", "accounts"),
        ("correction_change_instruments_update", "instruments"),
        ("skip_change_accounts_update", "accounts"),
        ("intake_dependency_accounts_update", "accounts"),
        ("intake_dependency_instruments_update", "instruments"),
        ("return_proof_security_reg_isin_mappings_update", "security_reg_isin_mappings"),
    ):
        sql = connection.exec_driver_sql(
            "SELECT sql FROM sqlite_master WHERE type='trigger' AND name=?", (name,)
        ).scalar_one()
        columns = [r[1] for r in connection.exec_driver_sql(f"PRAGMA table_info({table})")]
        fields = columns if legacy else FIELDS[table]
        changed = " OR ".join(f"OLD.{field} IS NOT NEW.{field}" for field in fields)
        if table == "security_reg_isin_mappings" or name.startswith("intake_dependency_"):
            changed = f"EXISTS (SELECT 1 FROM source_intake_originals) AND ({changed})"
        prefix, tail = sql.split(" WHEN ", 1)
        body = tail.split(" BEGIN ", 1)[1]
        connection.exec_driver_sql(f"DROP TRIGGER {name}")
        connection.exec_driver_sql(f"{prefix} WHEN {changed} BEGIN {body}")

    if legacy:
        return
    for op in ("UPDATE", "DELETE"):
        connection.exec_driver_sql(
            f"CREATE TRIGGER IF NOT EXISTS broker_marks_no_{op.lower()} BEFORE {op} "
            "ON broker_proof_marks BEGIN SELECT RAISE(ABORT,'broker proof history is append-only'); END"
        )
    # An overlap in another period/account cannot alter an accepted section.
    # Use old AND new source bindings so changing them back still needs review.
    for table in ("accounts", "instruments", "broker_identity_mappings", "mybroker_imports"):
        columns = [r[1] for r in connection.exec_driver_sql(f"PRAGMA table_info({table})")]
        changed = " OR ".join(
            f"OLD.{field} IS NOT NEW.{field}" for field in FIELDS.get(table, columns)
        )
        for op, sides in (("INSERT", ("NEW",)), ("UPDATE", ("OLD", "NEW")), ("DELETE", ("OLD",))):
            conditions = []
            for side in sides:
                if table == "mybroker_imports":
                    condition = f"""s.id={side}.id OR (
                        s.covered_from <= {side}.covered_to AND s.covered_to >= {side}.covered_from
                        AND EXISTS (SELECT 1 FROM json_each(CASE WHEN json_valid({side}.mappings_json)
                          THEN {side}.mappings_json ELSE '[]' END) v
                          WHERE json_extract(v.value,'$.kind')='account'
                            AND json_extract(v.value,'$.hermes_id')=b.account_id))"""
                elif table == "accounts":
                    condition = f"b.account_id={side}.id"
                else:
                    match = (
                        f"json_extract(m.value,'$.kind')='instrument' AND json_extract(m.value,'$.hermes_id')={side}.id"
                        if table == "instruments"
                        else f"json_extract(m.value,'$.mapping_id')={side}.id OR "
                        f"(json_extract(m.value,'$.kind')={side}.subject_kind AND "
                        f"json_extract(m.value,'$.identity')={side}.provider_identity)"
                    )
                    condition = f"""EXISTS (SELECT 1 FROM json_each(CASE WHEN json_valid(s.mappings_json)
                        THEN s.mappings_json ELSE '[]' END) m WHERE {match})"""
                conditions.append(condition)
            when = f"WHEN {changed}" if op == "UPDATE" else ""
            connection.exec_driver_sql(f"""CREATE TRIGGER IF NOT EXISTS broker_mark_{table}_{op.lower()}
                AFTER {op} ON {table} {when} BEGIN
                INSERT INTO broker_proof_marks(subject)
                SELECT DISTINCT 'section:' || s.id FROM mybroker_imports s
                JOIN broker_month_applies b ON b.import_id=s.id
                WHERE {" OR ".join(conditions)}; END""")
