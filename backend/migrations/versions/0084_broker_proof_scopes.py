"""Bound catalogue changes without rewriting any historical proof."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.orm import Session

from hermes_finance.broker_scope_schema import install
from hermes_finance.persistence import BrokerMonthApply, BrokerProofMark, SourceReturnProof
from hermes_finance.services import broker_month_journal as journal
from hermes_finance.services.broker_dividends import identity
from hermes_finance.services.mybroker_identity import _build_revision

revision = "0084_broker_proof_scopes"
down_revision = "0083_month_diary_expenses"
branch_labels = None
depends_on = None


def _legacy_marks(session):
    # Recompute both fingerprints from the SAME current database, never from
    # the claimed proof. A previously stale signature cannot match by upgrade.
    sections, dividends = set(), set()
    for row in session.scalars(sa.select(BrokerMonthApply)):
        kind = journal.kind(row)
        if kind == journal.SECTIONS:
            sections.add(row.import_id)
        if kind == journal.MONEY_V2:
            for item in journal.payload(row).get("dividend_evidence", ()):
                proof = item["identity_proof"]
                dividends.add((proof["registration"], proof["instrument_id"]))
    if sections or session.scalar(sa.select(SourceReturnProof.id).limit(1)):
        old = _build_revision(session, legacy=True)
        for key in sorted(sections):
            yield {"subject": f"section:{key}", "legacy_digest": old, "current_digest": None}
        yield {
            "subject": "catalogue",
            "legacy_digest": old,
            "current_digest": _build_revision(session, legacy=False),
        }
    for registration, instrument in sorted(dividends):
        old = identity(session, registration, instrument, legacy=True)
        current = identity(session, registration, instrument, legacy=False)
        if old and current:
            yield {
                "subject": "dividend",
                "legacy_digest": old["identity_digest"],
                "current_digest": current["identity_digest"],
            }


def upgrade():
    connection = op.get_bind()
    op.create_table(
        "broker_proof_marks",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("subject", sa.String(128), nullable=False),
        sa.Column("current_digest", sa.String(64)),
        sa.Column("legacy_digest", sa.String(64)),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_broker_proof_subject", "broker_proof_marks", ["subject", "id"])
    with Session(bind=connection) as session:
        marks = list(_legacy_marks(session))
    if marks:
        connection.execute(sa.insert(BrokerProofMark.__table__), marks)
    install(connection)


def downgrade():
    connection = op.get_bind()
    # The catalogue digest is a derived compatibility cache, never a
    # historical event. Section marks and payment equivalences must survive.
    if connection.exec_driver_sql(
        "SELECT 1 FROM broker_proof_marks WHERE subject != 'catalogue' LIMIT 1"
    ).first():
        raise RuntimeError("cannot discard broker proof history")
    for table in ("accounts", "instruments", "broker_identity_mappings", "mybroker_imports"):
        for op_name in ("insert", "update", "delete"):
            connection.exec_driver_sql(f"DROP TRIGGER broker_mark_{table}_{op_name}")
    install(connection, legacy=True)
    op.drop_table("broker_proof_marks")
