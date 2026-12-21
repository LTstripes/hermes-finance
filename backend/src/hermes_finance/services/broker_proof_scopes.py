"""Catalogue fields actually used by broker identity and financial readers."""

from sqlalchemy import inspect, select

from hermes_finance.database import snapshot_read_result
from hermes_finance.persistence import BrokerProofMark
from hermes_finance.statement_import.mybroker import digest

# A security name participates in exact alias conflict detection. A display
# account name never identifies a statement or a counterparty.
FIELDS = {
    "accounts": ("id", "account_type", "external_code", "status"),
    "instruments": ("id", "name", "instrument_type", "isin", "currency", "is_active"),
    "security_reg_isin_mappings": ("id", "reg_number", "isin"),
}


def material_change(session, row):
    fields = FIELDS.get(row.__tablename__)
    return (
        not fields
        or row in session.new
        or row in session.deleted
        or any(inspect(row).attrs[field].history.has_changes() for field in fields)
    )


def projected(table, facts):
    if facts is None:
        return None
    return {field: facts[field] for field in FIELDS[table]}


def retained_instrument(facts, retained, target_id):
    """Rebuild a signed legacy H2 envelope without replacing its signed shape."""
    for target in (retained or {}).get("targets", ()):
        frozen = target.get("instrument")
        if (
            target["target_id"] == target_id
            and frozen
            and projected("instruments", frozen) == facts
        ):
            return frozen
    return facts


def installed(session):
    return snapshot_read_result(
        session,
        "broker_scope_schema",
        (),
        lambda: inspect(session.connection()).has_table("broker_proof_marks"),
    )


def equivalent(session, subject, value):
    """Only translate the exact material state observed during 0084 upgrade."""
    return (
        session.scalar(
            select(BrokerProofMark.legacy_digest).where(
                BrokerProofMark.subject == subject,
                BrokerProofMark.current_digest == value,
            )
        )
        or value
    )


def section_revision(session, base):
    from hermes_finance.services.mybroker_identity import _revision

    if not installed(session):
        return _revision(session)
    subject = f"section:{base.import_id}"
    mark = session.scalar(
        select(BrokerProofMark)
        .where(BrokerProofMark.subject == subject)
        .order_by(BrokerProofMark.id.desc())
        .limit(1)
    )
    # Historical sections used a global digest. Preserve that exact value up
    # to (and only up to) the first material event in this import's scope.
    if mark and mark.legacy_digest:
        return mark.legacy_digest
    return digest(["broker-section-scope-v2", base.import_id, mark.id if mark else 0])


def catalogue_impact(session, row, patch):
    """Read-only advisory for the ordinary editor and local API callers."""
    import json

    from hermes_finance.persistence import Account, BrokerMonthApply, MyBrokerImport, ReportingMonth
    from hermes_finance.services import broker_month_journal as journal
    from hermes_finance.services.broker_money import CONTRACT_V3, latest_proofs, proof_blockers
    from hermes_finance.services.broker_sections import _heads, _valid_current

    if not any(
        key in patch and patch[key] != getattr(row, key) for key in FIELDS[row.__tablename__]
    ):
        return []
    result, affected = [], set()
    for base in session.scalars(select(BrokerMonthApply)):
        if journal.kind(base) != journal.SOURCE:
            continue
        if isinstance(row, Account):
            if row.id != base.account_id:
                continue
        else:
            source = session.get(MyBrokerImport, base.import_id)
            if not any(
                binding["kind"] == "instrument" and binding["hermes_id"] == row.id
                for binding in json.loads(source.mappings_json)
            ):
                continue
        heads, _ = _heads(session, base.import_id, base.account_id, base.reporting_month_id)
        if any(_valid_current(session, *head) for head in heads.values()):
            month = session.get(ReportingMonth, base.reporting_month_id)
            affected.add(base.import_id)
            result.append(
                {
                    "account": session.get(Account, base.account_id).name,
                    "date": str(month.period_end),
                    "role": "sections",
                }
            )
    for receipt, proof, target in latest_proofs(session).values():
        facts = target.get("facts") or {}
        relevant = (
            receipt.account_id == row.id
            if isinstance(row, Account)
            else str(facts.get("instrument_id")) == str(row.id)
            # Money v3 checks a shared instrument list for every target in
            # this proof, even when only one trade names the edited security.
            or (
                proof["contract_version"] == CONTRACT_V3
                and any(
                    str(instrument["id"]) == str(row.id)
                    for instrument in proof.get("statement_evidence", {}).get("instruments", ())
                )
            )
            or (
                target["role"] == "account_funding"
                and any(item["import_id"] in affected for item in proof["sources"])
            )
        )
        if not relevant or proof_blockers(session, receipt, proof, target):
            continue
        result.append(
            {
                "account": session.get(Account, receipt.account_id).name,
                "date": facts.get("event_date")
                or str(session.get(ReportingMonth, receipt.reporting_month_id).period_end),
                "role": target["role"],
            }
        )
    return result
