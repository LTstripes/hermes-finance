"""Enable Sber PDF as a diary source, preserving occurrence IDs and all references."""

from alembic import op

revision = "0086_sber_spending"
down_revision = "0085_position_price_reason"
branch_labels = None
depends_on = None


# Both source checks in 0069 are anonymous. Keep their other anonymous checks,
# including the self-reference, and the period columns added in 0070.
_TABLES = {
    "spending_uploads": """
        id INTEGER NOT NULL PRIMARY KEY,
        source VARCHAR(32) NOT NULL,
        month VARCHAR(7) NOT NULL,
        account TEXT NOT NULL,
        filename TEXT NOT NULL,
        sha256 VARCHAR(64) NOT NULL,
        date_from DATE NOT NULL,
        date_to DATE NOT NULL,
        uploaded_at DATETIME NOT NULL,
        period_from DATE,
        period_to DATE,
        account_name TEXT DEFAULT '' NOT NULL,
        CHECK (date_to >= date_from)
    """,
    "spending_operations": """
        id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
        upload_id INTEGER NOT NULL REFERENCES spending_uploads(id),
        source VARCHAR(32) NOT NULL,
        month VARCHAR(7) NOT NULL,
        operation_date DATE,
        transaction_date DATE,
        amount_kopecks BIGINT NOT NULL,
        direction VARCHAR(32) NOT NULL,
        currency VARCHAR(8) NOT NULL,
        status VARCHAR(64) NOT NULL,
        category VARCHAR(128) NOT NULL,
        description TEXT NOT NULL,
        account TEXT NOT NULL,
        card TEXT NOT NULL,
        payment VARCHAR(16) NOT NULL,
        kind VARCHAR(32) NOT NULL,
        reason VARCHAR(64),
        merchant_key TEXT NOT NULL,
        fingerprint VARCHAR(64) NOT NULL,
        ordinal INTEGER NOT NULL,
        raw_json TEXT NOT NULL,
        decision VARCHAR(32),
        decision_category_id INTEGER REFERENCES spending_categories(id),
        duplicate_of_id INTEGER REFERENCES spending_operations(id),
        needs_review BOOLEAN NOT NULL,
        CONSTRAINT uq_spending_occurrence UNIQUE (source, month, fingerprint, ordinal),
        CHECK (ordinal > 0 AND amount_kopecks != 0),
        CHECK (decision IS NULL OR decision IN ('expense','refund','not_spending','duplicate','separate'))
    """,
}


def _rebuild(*, allow_sber):
    connection = op.get_bind()
    run = connection.exec_driver_sql
    sources = "'alfa_csv','manual_md'" + (",'sber_pdf'" if allow_sber else "")
    if not allow_sber and any(
        run(f"SELECT 1 FROM {table} WHERE source='sber_pdf' LIMIT 1").first() for table in _TABLES
    ):
        raise RuntimeError("Saved Sber uploads require forward recovery")
    # Rebuilding can otherwise recycle deleted high IDs referenced by review receipts.
    previous = run("SELECT seq FROM sqlite_sequence WHERE name='spending_operations'").scalar()
    for table, definition in _TABLES.items():
        run(f"CREATE TABLE new_{table} ({definition}, CHECK (source IN ({sources})))")
        columns = [r[1] for r in run(f"PRAGMA table_info(new_{table})")]
        if set(columns) != {r[1] for r in run(f"PRAGMA table_info({table})")}:
            raise RuntimeError("Unexpected spending diary columns")
        names = ",".join(columns)
        run(f"INSERT INTO new_{table} ({names}) SELECT {names} FROM {table}")
        run(f"DROP TABLE {table}")
        run(f"ALTER TABLE new_{table} RENAME TO {table}")
    run("CREATE INDEX ix_spending_operations_month ON spending_operations (month)")
    run("DELETE FROM sqlite_sequence WHERE name='spending_operations'")
    if previous is not None:
        run("INSERT INTO sqlite_sequence(name,seq) VALUES ('spending_operations',?)", (previous,))


def upgrade():
    _rebuild(allow_sber=True)


def downgrade():
    _rebuild(allow_sber=False)
