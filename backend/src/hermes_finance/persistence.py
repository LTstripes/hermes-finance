from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Final

from sqlalchemy import (
    DDL,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    event,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from hermes_finance.actual_payout_schema import LINK_CHECK, LIVE
from hermes_finance.domain.iis import TaxBenefitStatus

APP_SETTINGS_ID: Final = 1
DEFAULT_BASE_CURRENCY: Final = "RUB"
DEFAULT_LOCALE: Final = "ru-RU"
DEFAULT_TIMEZONE: Final = "Europe/Moscow"
DEFAULT_PASSIVE_INCOME_GOAL_KOPECKS: Final = 10_000_000
DEFAULT_FORMULA_VERSION: Final = "v1"
DEFAULT_PASSIVE_INCOME_HISTORY_START_MONTH: Final = None


class Base(DeclarativeBase):
    pass


# Register optional diary annotations for the same metadata and Alembic target.
from hermes_finance import persistence_diary_analysis as _diary_analysis  # noqa: E402,F401


class SpendingReservePlan(Base):
    __tablename__ = "spending_reserve_plans"
    __table_args__ = (
        CheckConstraint("id = 1 AND revision >= 1", name="ck_spending_reserve_singleton"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    revision: Mapped[int] = mapped_column(Integer)
    settings_json: Mapped[str] = mapped_column(Text)


class SpendingCategory(Base):
    __tablename__ = "spending_categories"
    __table_args__ = (CheckConstraint("expense_type IN ('mandatory','comfortable','other')"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    name_key: Mapped[str] = mapped_column(String(128), unique=True)
    expense_type: Mapped[str] = mapped_column(String(32), default="other")
    type_selected: Mapped[bool | None] = mapped_column(Boolean)


class SpendingPaymentRule(Base):
    __tablename__ = "spending_payment_rules"
    __table_args__ = (
        CheckConstraint("operation_id IS NULL OR entry_id IS NULL"),
        CheckConstraint("period_months IS NULL OR period_months > 0"),
        CheckConstraint("amount_kopecks IS NULL OR amount_kopecks >= 0"),
        {"sqlite_autoincrement": True},
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    operation_id: Mapped[int | None] = mapped_column(
        ForeignKey("spending_operations.id", ondelete="SET NULL"), unique=True
    )
    entry_id: Mapped[int | None] = mapped_column(
        ForeignKey("expense_entries.id", ondelete="SET NULL"), unique=True
    )
    month: Mapped[str] = mapped_column(String(7), index=True)
    source: Mapped[str] = mapped_column(String(32))
    title: Mapped[str] = mapped_column(Text)
    note: Mapped[str] = mapped_column(Text, default="")
    mandatory_override: Mapped[bool | None] = mapped_column(Boolean)
    repeat: Mapped[bool] = mapped_column(Boolean, default=False)
    was_recurring: Mapped[bool] = mapped_column(Boolean, default=False)
    archived: Mapped[bool] = mapped_column(Boolean, default=False)
    period_months: Mapped[int | None] = mapped_column(Integer)
    next_due: Mapped[date | None] = mapped_column(Date)
    amount_kopecks: Mapped[int | None] = mapped_column(BigInteger)
    version: Mapped[int] = mapped_column(Integer, default=1)


class SpendingPaymentOccurrence(Base):
    """One owner's decision about one observed purchase and one existing schedule."""

    __tablename__ = "spending_payment_occurrences"
    __table_args__ = (
        UniqueConstraint("rule_id", "operation_id"),
        UniqueConstraint("rule_id", "entry_id"),
        CheckConstraint("operation_id IS NULL OR entry_id IS NULL"),
        CheckConstraint("decision IN ('payment','separate')"),
        Index(
            "uq_spending_occ_paid_operation",
            "operation_id",
            unique=True,
            sqlite_where=text("decision='payment'"),
        ),
        Index(
            "uq_spending_occ_paid_entry",
            "entry_id",
            unique=True,
            sqlite_where=text("decision='payment'"),
        ),
        {"sqlite_autoincrement": True},
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    rule_id: Mapped[int] = mapped_column(ForeignKey("spending_payment_rules.id"), index=True)
    operation_id: Mapped[int | None] = mapped_column(
        ForeignKey("spending_operations.id", ondelete="SET NULL")
    )
    entry_id: Mapped[int | None] = mapped_column(
        ForeignKey("expense_entries.id", ondelete="SET NULL")
    )
    month: Mapped[str] = mapped_column(String(7))
    source: Mapped[str] = mapped_column(String(32))
    title: Mapped[str] = mapped_column(Text)
    decision: Mapped[str] = mapped_column(String(16))
    evidence: Mapped[str] = mapped_column(String(64))


class SpendingRule(Base):
    __tablename__ = "spending_rules"
    __table_args__ = (
        UniqueConstraint("scope", "key", name="uq_spending_rule"),
        CheckConstraint("scope IN ('merchant','bank_category')"),
        CheckConstraint("action IN ('expense','refund','not_spending')"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    scope: Mapped[str] = mapped_column(String(32))
    key: Mapped[str] = mapped_column(Text)
    action: Mapped[str] = mapped_column(String(32))
    category_id: Mapped[int | None] = mapped_column(ForeignKey("spending_categories.id"))


class SpendingOperation(Base):
    __tablename__ = "spending_operations"
    __table_args__ = (
        UniqueConstraint(
            "source", "month", "fingerprint", "ordinal", name="uq_spending_occurrence"
        ),
        CheckConstraint("ordinal > 0 AND amount_kopecks != 0"),
        CheckConstraint("source IN ('alfa_csv','manual_md','sber_pdf')"),
        CheckConstraint(
            "decision IS NULL OR decision IN ('expense','refund','not_spending','duplicate','separate')"
        ),
        {"sqlite_autoincrement": True},
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    upload_id: Mapped[int] = mapped_column(ForeignKey("spending_uploads.id"))
    source: Mapped[str] = mapped_column(String(32))
    month: Mapped[str] = mapped_column(String(7), index=True)
    operation_date: Mapped[date | None] = mapped_column(Date)
    transaction_date: Mapped[date | None] = mapped_column(Date)
    amount_kopecks: Mapped[int] = mapped_column(BigInteger)
    direction: Mapped[str] = mapped_column(String(32))
    currency: Mapped[str] = mapped_column(String(8))
    status: Mapped[str] = mapped_column(String(64))
    category: Mapped[str] = mapped_column(String(128))
    description: Mapped[str] = mapped_column(Text)
    account: Mapped[str] = mapped_column(Text)
    card: Mapped[str] = mapped_column(Text)
    payment: Mapped[str] = mapped_column(String(16))
    kind: Mapped[str] = mapped_column(String(32))
    reason: Mapped[str | None] = mapped_column(String(64))
    merchant_key: Mapped[str] = mapped_column(Text)
    fingerprint: Mapped[str] = mapped_column(String(64))
    ordinal: Mapped[int] = mapped_column(Integer)
    raw_json: Mapped[str] = mapped_column(Text)
    decision: Mapped[str | None] = mapped_column(String(32))
    decision_category_id: Mapped[int | None] = mapped_column(ForeignKey("spending_categories.id"))
    duplicate_of_id: Mapped[int | None] = mapped_column(ForeignKey("spending_operations.id"))
    needs_review: Mapped[bool] = mapped_column(Boolean, default=False)
    pending_decision: Mapped[str | None] = mapped_column(
        String(8), CheckConstraint("pending_decision IN ('accept','exclude')")
    )


class SpendingUpload(Base):
    __tablename__ = "spending_uploads"
    __table_args__ = (
        CheckConstraint("source IN ('alfa_csv','manual_md','sber_pdf')"),
        CheckConstraint("date_to >= date_from"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source: Mapped[str] = mapped_column(String(32))
    month: Mapped[str] = mapped_column(String(7))
    account: Mapped[str] = mapped_column(Text)
    filename: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(String(64))
    date_from: Mapped[date] = mapped_column(Date)
    date_to: Mapped[date] = mapped_column(Date)
    period_from: Mapped[date | None] = mapped_column(Date)
    period_to: Mapped[date | None] = mapped_column(Date)
    account_name: Mapped[str] = mapped_column(Text, default="", server_default="")
    uploaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    closing_delta_kopecks: Mapped[int | None] = mapped_column(BigInteger)


class SpendingPartialStatement(Base):
    """Private evidence only for an explicitly accepted closing discrepancy."""

    __tablename__ = "spending_partial_statements"
    upload_id: Mapped[int] = mapped_column(ForeignKey("spending_uploads.id"), primary_key=True)
    bank_kopecks: Mapped[int] = mapped_column(BigInteger)
    original_pdf: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)


class SpendingExpenseLink(Base):
    __tablename__ = "spending_expense_links"
    __table_args__ = {"sqlite_autoincrement": True}
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    expense_entry_id: Mapped[int] = mapped_column(
        ForeignKey("expense_entries.id", ondelete="CASCADE"), unique=True
    )
    remember_recurring: Mapped[bool] = mapped_column(Boolean, default=False)
    # An empty remembered rule is NOT a confirmed link in another month.
    merchant_keys_json: Mapped[str] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class SpendingLinkOperation(Base):
    __tablename__ = "spending_link_operations"
    link_id: Mapped[int] = mapped_column(
        ForeignKey("spending_expense_links.id", ondelete="CASCADE"), primary_key=True
    )
    operation_id: Mapped[int] = mapped_column(
        ForeignKey("spending_operations.id"), primary_key=True, unique=True
    )


class SpendingReview(Base):
    """Unmatched decisions survive replacement as explicit unresolved exceptions."""

    __tablename__ = "spending_reviews"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    month: Mapped[str] = mapped_column(String(7), index=True)
    reason: Mapped[str] = mapped_column(String(64))
    previous_json: Mapped[str] = mapped_column(Text)
    resolved: Mapped[bool] = mapped_column(Boolean, default=False)


class SourceIntakeOriginal(Base):
    """Immutable, private source descriptor; never an accepted S1 or raw-file cache."""

    __tablename__ = "source_intake_originals"
    __table_args__ = (
        UniqueConstraint("document_sha256", name="uq_source_intake_original"),
        CheckConstraint(
            "length(document_sha256) = 64 AND byte_length > 0", name="ck_intake_original"
        ),
        CheckConstraint("covered_to >= covered_from", name="ck_intake_period"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    document_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    byte_length: Mapped[int] = mapped_column(Integer, nullable=False)
    filename_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    filename: Mapped[str | None] = mapped_column(Text, nullable=True)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    covered_from: Mapped[date] = mapped_column(Date, nullable=False)
    covered_to: Mapped[date] = mapped_column(Date, nullable=False)
    native_accounts_json: Mapped[str] = mapped_column(Text, nullable=False)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SourceIntakeObservation(Base):
    """Document-local lineage, including opaque inventory; no financial authority."""

    __tablename__ = "source_intake_observations"
    __table_args__ = (
        UniqueConstraint(
            "original_id", "generation", "section", "ordinal", name="uq_intake_occurrence"
        ),
        CheckConstraint("generation > 0 AND ordinal >= 0", name="ck_intake_ordinal"),
        CheckConstraint("length(row_fingerprint) = 64", name="ck_intake_fingerprint"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    original_id: Mapped[int] = mapped_column(
        ForeignKey("source_intake_originals.id", ondelete="RESTRICT")
    )
    generation: Mapped[int] = mapped_column(Integer, nullable=False)
    section: Mapped[str] = mapped_column(String(32), nullable=False)
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    locator: Mapped[str] = mapped_column(Text, nullable=False)
    row_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    row_class: Mapped[str] = mapped_column(String(32), nullable=False)
    facts_json: Mapped[str] = mapped_column(Text, nullable=False)


class SecurityRegIsinMapping(Base):
    """Owner-maintained offline crosswalk; no provider or financial authority."""

    __tablename__ = "security_reg_isin_mappings"
    __table_args__ = (
        UniqueConstraint("reg_number", name="uq_security_reg_isin_reg_number"),
        CheckConstraint(
            "length(reg_number) BETWEEN 1 AND 32 AND reg_number = upper(trim(reg_number)) "
            "AND reg_number NOT GLOB '*[^A-Z0-9-]*'",
            name="ck_security_reg_isin_reg_number",
        ),
        CheckConstraint(
            "length(isin) = 12 AND substr(isin,1,2) GLOB '[A-Z][A-Z]' "
            "AND substr(isin,3,9) NOT GLOB '*[^A-Z0-9]*' "
            "AND substr(isin,12,1) GLOB '[0-9]'",
            name="ck_security_reg_isin_isin",
        ),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    reg_number: Mapped[str] = mapped_column(String(32), nullable=False)
    isin: Mapped[str] = mapped_column(String(12), nullable=False)
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SourceMoneyClassification(Base):
    """Upload-time money interpretation; provisional and separate from financial facts."""

    __tablename__ = "source_intake_money_classifications"
    __table_args__ = (
        Index("ix_source_money_instrument_id", "instrument_id"),
        UniqueConstraint("intake_id", "source_reference", name="uq_source_money_reference"),
        UniqueConstraint("observation_id", name="uq_source_money_observation"),
        CheckConstraint(
            "classification IN ('external_deposit','external_withdrawal','coupon','dividend',"
            "'fee','tax','trade_settlement','internal_transfer','unknown')",
            name="ck_source_money_classification",
        ),
        CheckConstraint("origin IN ('default_rule','user_choice')", name="ck_source_money_origin"),
        CheckConstraint("status IN ('assumed','confirmed')", name="ck_source_money_status"),
        CheckConstraint(
            "(origin = 'default_rule' AND status = 'assumed') OR "
            "(origin = 'user_choice' AND status = 'confirmed')",
            name="ck_source_money_choice_status",
        ),
        CheckConstraint(
            "security_issuer IS NULL OR length(trim(security_issuer)) > 0",
            name="ck_source_money_security_issuer",
        ),
        CheckConstraint(
            "instrument_link_status IS NULL OR instrument_link_status IN "
            "('linked','unresolved_no_match','unresolved_ambiguous','not_parsed','kind_mismatch','not_applicable')",
            name="ck_source_money_instrument_link_status",
        ),
        CheckConstraint(
            "(instrument_link_status IS NOT NULL AND instrument_link_status = 'linked' AND instrument_id IS NOT NULL "
            "AND security_reg_number IS NOT NULL AND security_issuer IS NOT NULL) OR "
            "(COALESCE(instrument_link_status, '') != 'linked' AND instrument_id IS NULL)",
            name="ck_source_money_instrument_link",
        ),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    intake_id: Mapped[int] = mapped_column(
        ForeignKey("source_intake_originals.id", ondelete="RESTRICT"), nullable=False
    )
    observation_id: Mapped[int] = mapped_column(
        ForeignKey("source_intake_observations.id", ondelete="RESTRICT"), nullable=False
    )
    source_reference: Mapped[str] = mapped_column(String(128), nullable=False)
    date: Mapped[date] = mapped_column(Date, nullable=False)
    # NULL preserves nonrepresentable source amounts; never convert them to zero.
    amount_kopecks: Mapped[int | None] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(16), nullable=False)
    operation: Mapped[str] = mapped_column(Text, nullable=False)
    narrative: Mapped[str] = mapped_column(Text, nullable=False)
    security_reg_number: Mapped[str | None] = mapped_column(String(32))
    security_issuer: Mapped[str | None] = mapped_column(Text)
    instrument_id: Mapped[int | None] = mapped_column(
        ForeignKey("instruments.id", name="fk_source_money_instrument", ondelete="RESTRICT")
    )
    instrument_link_status: Mapped[str | None] = mapped_column(String(32))
    classification: Mapped[str] = mapped_column(String(32), nullable=False)
    origin: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SourceIntakeRevision(Base):
    """Append-only review/policy/link commands, never an economic receipt."""

    __tablename__ = "source_intake_revisions"
    __table_args__ = (
        CheckConstraint("contract_version = 'source_intake_v1'", name="ck_intake_contract"),
        CheckConstraint(
            "operation IN ('manifest','decision','policy','finance_link','dependency')",
            name="ck_intake_operation",
        ),
        CheckConstraint("length(confirmation_digest) = 64", name="ck_intake_confirmation"),
        {"sqlite_autoincrement": True},
    )
    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    request_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    contract_version: Mapped[str] = mapped_column(String(32), nullable=False)
    operation: Mapped[str] = mapped_column(String(32), nullable=False)
    original_id: Mapped[int | None] = mapped_column(
        ForeignKey("source_intake_originals.id", ondelete="RESTRICT")
    )
    reporting_month_id: Mapped[int | None] = mapped_column(
        ForeignKey("reporting_months.id", ondelete="RESTRICT")
    )
    account_id: Mapped[int | None] = mapped_column(ForeignKey("accounts.id", ondelete="RESTRICT"))
    expected_predecessor_seq: Mapped[int | None] = mapped_column(
        ForeignKey("source_intake_revisions.seq", ondelete="RESTRICT")
    )
    confirmation_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    reviewer: Mapped[str] = mapped_column(String(32), nullable=False)
    accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SourceReturnProof(Base):
    """Append-only non-economic custody-month evidence; no XML or calculated rate."""

    __tablename__ = "source_return_proofs"
    __table_args__ = (
        CheckConstraint(
            "proof_version IN ('source_return_custody_v1','source_return_investment_v1')",
            name="ck_source_return_proof_version",
        ),
        CheckConstraint("length(dependency_digest) = 64", name="ck_source_return_proof_dependency"),
        {"sqlite_autoincrement": True},
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source_account: Mapped[str] = mapped_column(String(256), nullable=False)
    native_account: Mapped[str] = mapped_column(String(256), nullable=False)
    request_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    proof_version: Mapped[str] = mapped_column(String(32), nullable=False)
    dependency_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    # A safe display basename only. The original PDF stays with the Owner.
    display_filename: Mapped[str | None] = mapped_column(Text, nullable=True)
    evidence_json: Mapped[str] = mapped_column(Text, nullable=False)
    confirmed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SourceReturnProofDependency(Base):
    """Monotonic source-proof retirement only; not a financial/source event ledger."""

    __tablename__ = "source_return_proof_dependencies"
    __table_args__ = ({"sqlite_autoincrement": True},)
    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    token: Mapped[str] = mapped_column(String(64), nullable=False)


class MyBrokerImport(Base):
    """Append-only normalized S1 evidence, separate from financial facts.

    No raw XML, filenames, security names or arbitrary provider comments.
    A document's confirmed interval cannot be silently revised on reimport.
    """

    __tablename__ = "mybroker_imports"
    __table_args__ = (
        UniqueConstraint("document_sha256", name="uq_mybroker_import_document"),
        CheckConstraint("length(document_sha256) = 64", name="ck_mybroker_import_hash"),
        CheckConstraint("covered_to >= covered_from", name="ck_mybroker_import_range"),
        CheckConstraint("length(confirmation_digest) = 64", name="ck_mybroker_confirmation"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    document_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    covered_from: Mapped[date] = mapped_column(Date, nullable=False)
    covered_to: Mapped[date] = mapped_column(Date, nullable=False)
    parser_version: Mapped[str] = mapped_column(String(32), nullable=False)
    confirmation_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    normalized_json: Mapped[str] = mapped_column(Text, nullable=False)
    mappings_json: Mapped[str] = mapped_column(Text, nullable=False)
    accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class BrokerMonthApply(Base):
    """Append-only source/month ownership receipt, not a second economic ledger."""

    __tablename__ = "broker_month_applies"
    request_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    confirmation_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    reporting_month_id: Mapped[int] = mapped_column(
        ForeignKey("reporting_months.id", ondelete="RESTRICT"), nullable=False
    )
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"), nullable=False)
    import_id: Mapped[int] = mapped_column(ForeignKey("mybroker_imports.id"), nullable=False)
    projection_json: Mapped[str] = mapped_column(Text, nullable=False)
    accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class BrokerMoneyOccurrenceOwner(Base):
    """Permanent exclusive observation link; no duplicated financial amounts."""

    __tablename__ = "broker_money_occurrence_owners"
    __table_args__ = (
        Index(
            "uq_broker_money_occurrence_active",
            "import_id",
            "section",
            "ordinal",
            unique=True,
            sqlite_where=text("retired_at IS NULL"),
        ),
        CheckConstraint("section = 'money' AND ordinal >= 0", name="ck_broker_money_occurrence"),
        CheckConstraint("length(row_fingerprint) = 64", name="ck_broker_money_fingerprint"),
        CheckConstraint(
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
            name="ck_broker_money_target",
        ),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    import_id: Mapped[int] = mapped_column(ForeignKey("mybroker_imports.id", ondelete="RESTRICT"))
    section: Mapped[str] = mapped_column(String(16), nullable=False)
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    row_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    investment_cash_flow_id: Mapped[int | None] = mapped_column(
        ForeignKey("investment_cash_flows.id", ondelete="RESTRICT"), nullable=True
    )
    historical_owner_flow_id: Mapped[str | None] = mapped_column(
        ForeignKey("historical_owner_flows.id", ondelete="RESTRICT"), nullable=True
    )
    accepted_request_id: Mapped[str] = mapped_column(
        ForeignKey("broker_month_applies.request_id", ondelete="RESTRICT"), nullable=False
    )
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    retirement_request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    retired_investment_cash_flow_id: Mapped[int | None] = mapped_column(Integer, nullable=True)


class MyBrokerDispositionSet(Base):
    """Immutable initial skip manifest; absent on legacy fully mapped S1."""

    __tablename__ = "mybroker_disposition_sets"
    import_id: Mapped[int] = mapped_column(ForeignKey("mybroker_imports.id"), primary_key=True)
    skipped_isins_json: Mapped[str] = mapped_column(Text, nullable=False)
    source_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)


class MyBrokerDispositionRevision(Base):
    __tablename__ = "mybroker_disposition_revisions"
    __table_args__ = (
        UniqueConstraint("import_id", "isin", "revision", name="uq_mybroker_disposition_revision"),
        CheckConstraint("revision > 0", name="ck_mybroker_disposition_revision"),
        CheckConstraint("state IN ('accepted','retired','revoked')", name="ck_mybroker_skip_state"),
        CheckConstraint(
            "operation IN ('accept','retire','revoke','reaffirm')",
            name="ck_mybroker_skip_operation",
        ),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    import_id: Mapped[int] = mapped_column(
        ForeignKey("mybroker_disposition_sets.import_id"), nullable=False
    )
    isin: Mapped[str] = mapped_column(String(128), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    previous_revision_id: Mapped[int | None] = mapped_column(
        ForeignKey("mybroker_disposition_revisions.id")
    )
    operation: Mapped[str] = mapped_column(String(16), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    evidence_json: Mapped[str] = mapped_column(Text, nullable=False)
    confirmation_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class MyBrokerDispositionApply(Base):
    __tablename__ = "mybroker_disposition_applies"
    request_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    import_id: Mapped[int] = mapped_column(ForeignKey("mybroker_imports.id"), nullable=False)
    intent_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    confirmation_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    revision_ids_json: Mapped[str] = mapped_column(Text, nullable=False)


class MyBrokerDispositionChange(Base):
    """Monotonic dependency loss, with only structural Hermes keys."""

    __tablename__ = "mybroker_disposition_changes"
    __table_args__ = {"sqlite_autoincrement": True}
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    import_id: Mapped[int] = mapped_column(
        ForeignKey("mybroker_disposition_sets.import_id"), nullable=False
    )


class MyBrokerCorrectionApply(Base):
    """Immutable whole-batch receipt, separate from original source acceptance."""

    __tablename__ = "mybroker_correction_applies"
    request_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    intent_json: Mapped[str] = mapped_column(Text, nullable=False)
    confirmation_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    evidence_json: Mapped[str] = mapped_column(Text, nullable=False)
    revision_ids_json: Mapped[str] = mapped_column(Text, nullable=False)


class MyBrokerCorrectionRevision(Base):
    __tablename__ = "mybroker_correction_revisions"
    __table_args__ = (
        UniqueConstraint("import_id", "isin", "revision", name="uq_mybroker_correction_revision"),
        CheckConstraint("revision > 0", name="ck_mybroker_correction_revision"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    import_id: Mapped[int] = mapped_column(ForeignKey("mybroker_imports.id"), nullable=False)
    isin: Mapped[str] = mapped_column(String(128), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    previous_revision_id: Mapped[int | None] = mapped_column(
        ForeignKey("mybroker_correction_revisions.id")
    )
    predecessor_revision_id: Mapped[int] = mapped_column(
        ForeignKey("mybroker_disposition_revisions.id"), nullable=False
    )
    request_id: Mapped[str] = mapped_column(
        ForeignKey("mybroker_correction_applies.request_id"), nullable=False
    )
    binding_json: Mapped[str] = mapped_column(Text, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class MyBrokerCorrectionChange(Base):
    """Monotonic source/registry/catalogue changes, including SQL A-to-B-to-A."""

    __tablename__ = "mybroker_correction_changes"
    __table_args__ = {"sqlite_autoincrement": True}
    id: Mapped[int] = mapped_column(Integer, primary_key=True)


class BrokerProofMark(Base):
    """Scoped SQL change sequence and one-time historical digest equivalences."""

    __tablename__ = "broker_proof_marks"
    __table_args__ = (
        Index("ix_broker_proof_subject", "subject", "id"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    subject: Mapped[str] = mapped_column(String(128), nullable=False)
    current_digest: Mapped[str | None] = mapped_column(String(64))
    legacy_digest: Mapped[str | None] = mapped_column(String(64))


class HistoricalOwnerFlow(Base):
    """Immutable account-boundary core. Its tuple is not an economic identity."""

    __tablename__ = "historical_owner_flows"
    __table_args__ = (
        CheckConstraint("currency = 'RUB'", name="ck_owner_flow_currency"),
        CheckConstraint("boundary_amount_kopecks > 0", name="ck_owner_flow_amount"),
        CheckConstraint(
            "direction IN ('contribution', 'withdrawal')", name="ck_owner_flow_direction"
        ),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"), nullable=False)
    event_date: Mapped[date] = mapped_column(Date, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    signed_source_amount: Mapped[str] = mapped_column(Text, nullable=False)
    direction: Mapped[str] = mapped_column(String(16), nullable=False)
    boundary_amount_kopecks: Mapped[int] = mapped_column(BigInteger, nullable=False)


class HistoricalOwnerFlowOccurrence(Base):
    """Permanent source ownership, including after retirement/revocation."""

    __tablename__ = "historical_owner_flow_occurrences"
    __table_args__ = (
        UniqueConstraint("import_id", "section", "ordinal", name="uq_owner_flow_occurrence"),
        CheckConstraint("section = 'money' AND ordinal >= 0", name="ck_owner_flow_occurrence"),
        CheckConstraint("length(row_fingerprint) = 64", name="ck_owner_flow_row_fingerprint"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    flow_id: Mapped[str] = mapped_column(ForeignKey("historical_owner_flows.id"), nullable=False)
    import_id: Mapped[int] = mapped_column(ForeignKey("mybroker_imports.id"), nullable=False)
    section: Mapped[str] = mapped_column(String(16), nullable=False)
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    row_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)


class HistoricalOwnerFlowRevision(Base):
    __tablename__ = "historical_owner_flow_revisions"
    __table_args__ = (
        UniqueConstraint("flow_id", "revision", name="uq_owner_flow_revision"),
        CheckConstraint("revision > 0", name="ck_owner_flow_revision"),
        CheckConstraint(
            "(operation IN ('accept', 'corroborate', 'reaffirm') AND acceptance_state = 'accepted' "
            "AND reason_code IS NULL) OR (operation = 'retire' AND acceptance_state = 'retired' "
            "AND reason_code IS NOT NULL) OR (operation = 'revoke' AND acceptance_state = 'revoked' "
            "AND reason_code IS NOT NULL)",
            name="ck_owner_flow_revision_state",
        ),
        CheckConstraint("length(material_signature) = 64", name="ck_owner_flow_material"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    flow_id: Mapped[str] = mapped_column(ForeignKey("historical_owner_flows.id"), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    previous_revision_id: Mapped[int | None] = mapped_column(
        ForeignKey("historical_owner_flow_revisions.id"), nullable=True
    )
    operation: Mapped[str] = mapped_column(String(16), nullable=False)
    acceptance_state: Mapped[str] = mapped_column(String(16), nullable=False)
    evidence_json: Mapped[str] = mapped_column(Text, nullable=False)
    material_signature: Mapped[str] = mapped_column(String(64), nullable=False)
    reason_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class HistoricalOwnerFlowApply(Base):
    __tablename__ = "historical_owner_flow_applies"
    __table_args__ = (
        UniqueConstraint("request_id", name="uq_owner_flow_request"),
        CheckConstraint(
            "result_action IN ('created', 'corroborated', 'reaffirmed', 'revoked', 'noop')",
            name="ck_owner_flow_apply_result",
        ),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    request_id: Mapped[str] = mapped_column(String(64), nullable=False)
    intent_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    confirmation_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    flow_id: Mapped[str] = mapped_column(ForeignKey("historical_owner_flows.id"), nullable=False)
    revision_id: Mapped[int] = mapped_column(
        ForeignKey("historical_owner_flow_revisions.id"), nullable=False
    )
    result_action: Mapped[str] = mapped_column(String(16), nullable=False)
    committed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class HistoricalPortfolioDependencyChange(Base):
    """Monotonic SQL-writer evidence. Only structural keys/date ranges."""

    __tablename__ = "historical_portfolio_dependency_changes"
    __table_args__ = {"sqlite_autoincrement": True}
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    table_name: Mapped[str] = mapped_column(String(64), nullable=False)
    row_id: Mapped[int] = mapped_column(Integer, nullable=False)
    account_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    flow_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    mapping_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    covered_from: Mapped[date | None] = mapped_column(Date, nullable=True)
    covered_to: Mapped[date | None] = mapped_column(Date, nullable=True)


class HistoricalPortfolioFlowRevision(Base):
    __tablename__ = "historical_portfolio_flow_revisions"
    __table_args__ = (
        UniqueConstraint("flow_id", "revision", name="uq_portfolio_flow_revision"),
        CheckConstraint("revision > 0", name="ck_portfolio_flow_revision"),
        CheckConstraint(
            "(operation IN ('accept', 'reaffirm') AND acceptance_state = 'accepted' "
            "AND reason_code IS NULL) OR (operation = 'retire' AND acceptance_state = 'retired' "
            "AND reason_code IS NOT NULL) OR (operation = 'revoke' AND acceptance_state = 'revoked' "
            "AND reason_code IS NOT NULL)",
            name="ck_portfolio_flow_revision_state",
        ),
        CheckConstraint("length(material_signature) = 64", name="ck_portfolio_flow_material"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    flow_id: Mapped[str] = mapped_column(ForeignKey("historical_owner_flows.id"), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    previous_revision_id: Mapped[int | None] = mapped_column(
        ForeignKey("historical_portfolio_flow_revisions.id"), nullable=True
    )
    operation: Mapped[str] = mapped_column(String(16), nullable=False)
    acceptance_state: Mapped[str] = mapped_column(String(16), nullable=False)
    evidence_json: Mapped[str] = mapped_column(Text, nullable=False)
    material_signature: Mapped[str] = mapped_column(String(64), nullable=False)
    reason_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class HistoricalPortfolioFlowApply(Base):
    __tablename__ = "historical_portfolio_flow_applies"
    __table_args__ = (
        UniqueConstraint("request_id", name="uq_portfolio_flow_request"),
        CheckConstraint(
            "result_action IN ('accepted', 'reaffirmed', 'revoked', 'noop')",
            name="ck_portfolio_flow_apply_result",
        ),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    request_id: Mapped[str] = mapped_column(String(64), nullable=False)
    intent_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    confirmation_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    flow_id: Mapped[str] = mapped_column(ForeignKey("historical_owner_flows.id"), nullable=False)
    revision_id: Mapped[int] = mapped_column(
        ForeignKey("historical_portfolio_flow_revisions.id"), nullable=False
    )
    result_action: Mapped[str] = mapped_column(String(16), nullable=False)
    committed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class HistoricalEndpointRevision(Base):
    """Append-only acceptance of S1 evidence; never a month-owned snapshot."""

    __tablename__ = "historical_endpoint_revisions"
    __table_args__ = (
        UniqueConstraint("endpoint_key", "revision", name="uq_historical_endpoint_revision"),
        CheckConstraint("revision > 0", name="ck_historical_endpoint_revision"),
        CheckConstraint("basis = 'eod' AND currency = 'RUB'", name="ck_historical_endpoint_basis"),
        CheckConstraint(
            "operation IN ('accept', 'reaffirm', 'retire', 'revoke')",
            name="ck_historical_endpoint_operation",
        ),
        CheckConstraint(
            "(operation IN ('accept', 'reaffirm') AND acceptance_state = 'accepted' "
            "AND reason_code IS NULL) OR (operation = 'retire' AND acceptance_state = 'retired' "
            "AND reason_code IS NOT NULL) OR (operation = 'revoke' AND acceptance_state = 'revoked' "
            "AND reason_code IS NOT NULL)",
            name="ck_historical_endpoint_state",
        ),
        CheckConstraint("length(material_signature) = 64", name="ck_historical_endpoint_material"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    endpoint_key: Mapped[str] = mapped_column(String(64), nullable=False)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"), nullable=False)
    valuation_date: Mapped[date] = mapped_column(Date, nullable=False)
    basis: Mapped[str] = mapped_column(String(8), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    previous_revision_id: Mapped[int | None] = mapped_column(
        ForeignKey("historical_endpoint_revisions.id"), nullable=True
    )
    operation: Mapped[str] = mapped_column(String(16), nullable=False)
    acceptance_state: Mapped[str] = mapped_column(String(16), nullable=False)
    evidence_json: Mapped[str] = mapped_column(Text, nullable=False)
    material_signature: Mapped[str] = mapped_column(String(64), nullable=False)
    reason_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class HistoricalEndpointApply(Base):
    """Receipt also for a successful fresh-key no-op; no raw request payload."""

    __tablename__ = "historical_endpoint_applies"
    __table_args__ = (
        UniqueConstraint("request_id", name="uq_historical_endpoint_request"),
        CheckConstraint(
            "result_action IN ('created', 'reaffirmed', 'revoked', 'noop')",
            name="ck_historical_endpoint_result",
        ),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    request_id: Mapped[str] = mapped_column(String(64), nullable=False)
    intent_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    confirmation_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    endpoint_key: Mapped[str] = mapped_column(String(64), nullable=False)
    revision_id: Mapped[int] = mapped_column(ForeignKey("historical_endpoint_revisions.id"))
    result_action: Mapped[str] = mapped_column(String(16), nullable=False)
    committed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ExecutedTrade(Base):
    """Frozen S2-A economic core and accepted source alias/bindings.

    Decimal source quantities/prices are losslessly stored as canonical strings
    in core_json; monetary authority is integer minor units in revision evidence.
    No lifecycle update rewrites this economic identity.
    """

    __tablename__ = "executed_trades"
    __table_args__ = (
        UniqueConstraint(
            "provider",
            "source_account",
            "primary_id",
            "secondary_id",
            name="uq_executed_trade_alias",
        ),
        UniqueConstraint("source_identity", name="uq_executed_trade_source_identity"),
        CheckConstraint("length(source_identity) = 64", name="ck_executed_trade_identity"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    source_account: Mapped[str] = mapped_column(String(128), nullable=False)
    primary_id: Mapped[str] = mapped_column(String(128), nullable=False)
    secondary_id: Mapped[str] = mapped_column(String(128), nullable=False)
    source_identity: Mapped[str] = mapped_column(String(64), nullable=False)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"), nullable=False)
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id"), nullable=False)
    core_json: Mapped[str] = mapped_column(Text, nullable=False)
    bindings_json: Mapped[str] = mapped_column(Text, nullable=False)
    accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ExecutedTradeOccurrence(Base):
    """Source document/section/ordinal is lineage, never another execution."""

    __tablename__ = "executed_trade_occurrences"
    __table_args__ = (
        UniqueConstraint("import_id", "section", "ordinal", name="uq_trade_occurrence"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    trade_id: Mapped[int] = mapped_column(ForeignKey("executed_trades.id"), nullable=False)
    import_id: Mapped[int] = mapped_column(ForeignKey("mybroker_imports.id"), nullable=False)
    section: Mapped[str] = mapped_column(String(16), nullable=False)
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    source_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)


class ExecutedTradeRevision(Base):
    """Append-only lifecycle, readiness, cash-leg and event-C1 evidence."""

    __tablename__ = "executed_trade_revisions"
    __table_args__ = (
        UniqueConstraint("trade_id", "revision", name="uq_trade_revision"),
        CheckConstraint("revision > 0", name="ck_trade_revision_positive"),
        CheckConstraint("lifecycle IN ('pending', 'settled')", name="ck_trade_lifecycle"),
        CheckConstraint(
            "fee_basis IN ('zero', 'separate', 'embedded', 'unknown')", name="ck_trade_fee_basis"
        ),
        CheckConstraint(
            "acceptance_state IN ('active', 'superseded', 'retracted')", name="ck_trade_acceptance"
        ),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    trade_id: Mapped[int] = mapped_column(ForeignKey("executed_trades.id"), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    lifecycle: Mapped[str] = mapped_column(String(16), nullable=False)
    acceptance_state: Mapped[str] = mapped_column(String(16), nullable=False)
    fee_basis: Mapped[str] = mapped_column(String(16), nullable=False)
    event_c1_json: Mapped[str | None] = mapped_column(Text)
    evidence_json: Mapped[str] = mapped_column(Text, nullable=False)
    material_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    confirmation_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ExecutedTradeApply(Base):
    """Idempotent acceptance receipt for an entire selected set."""

    __tablename__ = "executed_trade_applies"
    __table_args__ = (UniqueConstraint("request_id", name="uq_trade_apply_request"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    request_id: Mapped[str] = mapped_column(String(64), nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    trade_ids_json: Mapped[str] = mapped_column(Text, nullable=False)
    accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AppSettings(Base):
    __tablename__ = "app_settings"
    __table_args__ = (
        CheckConstraint(
            f"id = {APP_SETTINGS_ID}",
            name="ck_app_settings_singleton_id",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=APP_SETTINGS_ID)
    base_currency: Mapped[str] = mapped_column(
        String(3), nullable=False, default=DEFAULT_BASE_CURRENCY, server_default=text("'RUB'")
    )
    locale: Mapped[str] = mapped_column(
        String(32), nullable=False, default=DEFAULT_LOCALE, server_default=text("'ru-RU'")
    )
    timezone: Mapped[str] = mapped_column(
        String(64), nullable=False, default=DEFAULT_TIMEZONE, server_default=text("'Europe/Moscow'")
    )
    passive_income_goal_kopecks: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        default=DEFAULT_PASSIVE_INCOME_GOAL_KOPECKS,
        server_default=text(str(DEFAULT_PASSIVE_INCOME_GOAL_KOPECKS)),
    )
    formula_version: Mapped[str] = mapped_column(
        String(32), nullable=False, default=DEFAULT_FORMULA_VERSION, server_default=text("'v1'")
    )
    passive_income_history_start_month: Mapped[str | None] = mapped_column(
        String(7), nullable=True, default=DEFAULT_PASSIVE_INCOME_HISTORY_START_MONTH
    )


class ReportingMonth(Base):
    __tablename__ = "reporting_months"
    __table_args__ = (
        UniqueConstraint("year", "month", name="uq_reporting_months_year_month"),
        CheckConstraint("month BETWEEN 1 AND 12", name="ck_reporting_months_month_range"),
        CheckConstraint(
            "status IN ('draft', 'closed')",
            name="ck_reporting_months_status",
        ),
        CheckConstraint(
            "source IN ('manual', 'excel_migration', 'alfa_pdf')",
            name="ck_reporting_months_source",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    year: Mapped[int] = mapped_column(Integer, nullable=False)
    month: Mapped[int] = mapped_column(Integer, nullable=False)
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    snapshot_date: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="draft", server_default=text("'draft'")
    )
    source: Mapped[str] = mapped_column(
        String(32), nullable=False, default="manual", server_default=text("'manual'")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class IntentionalEmptyCloseReceipt(Base):
    """Successful command audit, retained across Reopen and draft deletion.

    Deliberately no month FK: historical identity is immutable, never inherited
    by a recreated month or clone. This table contains no economic facts.
    """

    __tablename__ = "intentional_empty_close_receipts"
    __table_args__ = (
        CheckConstraint("length(trim(reason)) BETWEEN 1 AND 2000", name="ck_empty_close_reason"),
        CheckConstraint(
            "length(expected_identity) = 64 AND length(intent_digest) = 64",
            name="ck_empty_close_digests",
        ),
        CheckConstraint(
            "policy_version = 'intentional_empty_manual_month_v1'", name="ck_empty_close_policy"
        ),
        CheckConstraint(
            "month_id > 0 AND year BETWEEN 1 AND 9999 AND month BETWEEN 1 AND 12",
            name="ck_empty_close_period",
        ),
        Index("ix_empty_close_month", "month_id", "id"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    request_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    intent_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    month_id: Mapped[int] = mapped_column(Integer, nullable=False)
    year: Mapped[int] = mapped_column(Integer, nullable=False)
    month: Mapped[int] = mapped_column(Integer, nullable=False)
    snapshot_date: Mapped[date] = mapped_column(Date, nullable=False)
    expected_identity: Mapped[str] = mapped_column(String(64), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    policy_version: Mapped[str] = mapped_column(String(64), nullable=False)
    closed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


for _operation in ("UPDATE", "DELETE"):
    event.listen(
        IntentionalEmptyCloseReceipt.__table__,
        "after_create",
        DDL(
            f"CREATE TRIGGER empty_close_receipt_no_{_operation.lower()} "
            f"BEFORE {_operation} ON intentional_empty_close_receipts "
            "BEGIN SELECT RAISE(ABORT, 'intentional empty Close audit is immutable'); END"
        ).execute_if(dialect="sqlite"),
    )


class SalaryTaxYearContext(Base):
    __tablename__ = "salary_tax_year_contexts"
    __table_args__ = (
        CheckConstraint(
            "tax_year BETWEEN 1 AND 9999",
            name="ck_salary_tax_year_contexts_tax_year_range",
        ),
        CheckConstraint(
            "effective_from_month BETWEEN 1 AND 12",
            name="ck_salary_tax_year_contexts_effective_month_range",
        ),
        CheckConstraint(
            "opening_taxable_gross_kopecks >= 0",
            name="ck_salary_tax_year_contexts_opening_gross_nonnegative",
        ),
        CheckConstraint(
            "effective_from_month != 1 OR opening_taxable_gross_kopecks = 0",
            name="ck_salary_tax_year_contexts_january_zero_opening",
        ),
    )

    tax_year: Mapped[int] = mapped_column(Integer, primary_key=True)
    effective_from_month: Mapped[int] = mapped_column(Integer, nullable=False)
    opening_taxable_gross_kopecks: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class Account(Base):
    __tablename__ = "accounts"
    __table_args__ = (
        UniqueConstraint("external_code", name="uq_accounts_external_code"),
        CheckConstraint(
            "account_type IN ('brokerage', 'iis', 'deposit', 'savings', 'cash', 'other')",
            name="ck_accounts_account_type",
        ),
        CheckConstraint(
            "status IN ('active', 'frozen', 'closed', 'hidden')",
            name="ck_accounts_status",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    account_type: Mapped[str] = mapped_column(String(16), nullable=False)
    external_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="active", server_default=text("'active'")
    )
    include_in_capital: Mapped[bool] = mapped_column(
        nullable=False, default=True, server_default=text("1")
    )
    include_in_returns: Mapped[bool] = mapped_column(
        nullable=False, default=True, server_default=text("1")
    )
    notes: Mapped[str | None] = mapped_column(String(2000), nullable=True)


class SavingContract(Base):
    """Independent, effective-dated owner instructions, never cloned with a snapshot."""

    __tablename__ = "saving_contracts"
    __table_args__ = (UniqueConstraint("account_id", "effective_on", "revision"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=False
    )
    effective_on: Mapped[date] = mapped_column(Date, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    terms_json: Mapped[str] = mapped_column(Text, nullable=False)


class SavingRenewal(Base):
    """Append-only owner links and their evidence, independent of month balances."""

    __tablename__ = "saving_renewals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    previous_account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"))
    previous_terms_id: Mapped[int | None] = mapped_column(ForeignKey("saving_contracts.id"))
    terms_id: Mapped[int] = mapped_column(ForeignKey("saving_contracts.id"), unique=True)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("saving_renewals.id"))
    revises_id: Mapped[int | None] = mapped_column(ForeignKey("saving_renewals.id"), unique=True)
    receipt: Mapped[str] = mapped_column(String(64), unique=True)
    evidence_json: Mapped[str] = mapped_column(Text)


class BondFact(Base):
    """One confirmed field observation, with publication and check dates."""

    __tablename__ = "bond_facts"
    __table_args__ = (Index("ix_bond_facts_lookup", "isin", "field"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    isin: Mapped[str] = mapped_column(String(12), nullable=False)
    field: Mapped[str] = mapped_column(String(128), nullable=False)
    value_json: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(String(512), nullable=False)
    published_on: Mapped[date | None] = mapped_column(Date)
    checked_on: Mapped[date] = mapped_column(Date, nullable=False)


class PayoutAccountScope(Base):
    """Settings before the first later edit, not evidence of historic return membership."""

    __tablename__ = "payout_account_scopes"

    reporting_month_id: Mapped[int] = mapped_column(
        ForeignKey("reporting_months.id", ondelete="CASCADE"), primary_key=True
    )
    account_id: Mapped[int] = mapped_column(
        ForeignKey("accounts.id", ondelete="CASCADE"), primary_key=True
    )
    include_in_capital: Mapped[bool] = mapped_column(nullable=False)
    include_in_returns: Mapped[bool] = mapped_column(nullable=False)


class AccountPerformanceScopeMembership(Base):
    """Effective-dated historical performance-scope membership evidence."""

    __tablename__ = "account_performance_scope_memberships"
    __table_args__ = (
        UniqueConstraint(
            "account_id",
            "effective_from",
            name="uq_account_scope_memberships_account_effective_from",
        ),
        CheckConstraint(
            "effective_to IS NULL OR effective_to >= effective_from",
            name="ck_account_scope_memberships_effective_range",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=False
    )
    effective_from: Mapped[date] = mapped_column(Date, nullable=False)
    effective_to: Mapped[date | None] = mapped_column(Date, nullable=True)
    include_in_returns: Mapped[bool] = mapped_column(nullable=False)


class ClassNoCrossingCoverage(Base):
    """Whole-portfolio C2 assertion, bound to explicit historical material."""

    __tablename__ = "class_no_crossing_coverages"
    __table_args__ = (
        CheckConstraint("asset_class IN ('stock', 'bond', 'gold')", name="ck_class_coverage_class"),
        CheckConstraint("covered_to > covered_from", name="ck_class_coverage_interval"),
        CheckConstraint(
            "coverage_state IN ('complete', 'unknown', 'revoked')", name="ck_class_coverage_state"
        ),
        CheckConstraint(
            "provenance_kind = 'owner_attestation'", name="ck_class_coverage_provenance"
        ),
        CheckConstraint("revision > 0", name="ck_class_coverage_revision"),
        CheckConstraint(
            "coverage_state <> 'complete' OR "
            "(material_signature IS NOT NULL AND length(material_signature) = 64)",
            name="ck_class_coverage_material",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    asset_class: Mapped[str] = mapped_column(String(16), nullable=False)
    covered_from: Mapped[date] = mapped_column(Date, nullable=False)
    covered_to: Mapped[date] = mapped_column(Date, nullable=False)
    coverage_state: Mapped[str] = mapped_column(String(16), nullable=False)
    provenance_kind: Mapped[str] = mapped_column(String(64), nullable=False)
    provenance_reference: Mapped[str | None] = mapped_column(String(128), nullable=True)
    material_signature: Mapped[str | None] = mapped_column(String(64), nullable=True)
    opening_inventory_complete: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    closing_inventory_complete: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class CashBoundaryCoverage(Base):
    """Affirmative completeness evidence for one account/date interval.

    This is evidence about whether all owner cash crossings are represented;
    it deliberately stores no amount and is not a cash-flow ledger.
    """

    __tablename__ = "cash_boundary_coverages"
    __table_args__ = (
        UniqueConstraint(
            "account_id",
            "covered_from",
            "covered_to",
            name="uq_cash_boundary_coverages_account_interval",
        ),
        CheckConstraint(
            "covered_to >= covered_from",
            name="ck_cash_boundary_coverages_interval",
        ),
        CheckConstraint(
            "coverage_state IN ('complete', 'unknown')",
            name="ck_cash_boundary_coverages_state",
        ),
        CheckConstraint(
            "length(trim(provenance_kind)) > 0",
            name="ck_cash_boundary_coverages_provenance_kind",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=False
    )
    covered_from: Mapped[date] = mapped_column(Date, nullable=False)
    covered_to: Mapped[date] = mapped_column(Date, nullable=False)
    coverage_state: Mapped[str] = mapped_column(String(16), nullable=False)
    provenance_kind: Mapped[str] = mapped_column(String(64), nullable=False)
    provenance_reference: Mapped[str | None] = mapped_column(String(128), nullable=True)
    notes: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )

    @property
    def state(self) -> str:
        """Compatibility spelling for callers using the domain vocabulary."""

        return self.coverage_state


class SourceCashCoverageRevision(Base):
    """Append-only acceptance attached to the existing account/day identity."""

    __tablename__ = "source_cash_coverage_revisions"
    __table_args__ = (
        UniqueConstraint("coverage_id", "revision", name="uq_source_cash_revision"),
        CheckConstraint("revision > 0", name="ck_source_cash_revision"),
        CheckConstraint("length(material_signature) = 64", name="ck_source_cash_material"),
        CheckConstraint(
            "(operation IN ('accept', 'reaffirm') AND acceptance_state = 'accepted' "
            "AND reason_code IS NULL) OR (operation = 'retire' AND acceptance_state = 'retired' "
            "AND reason_code IS NOT NULL) OR (operation = 'revoke' AND acceptance_state = 'revoked' "
            "AND reason_code IS NOT NULL)",
            name="ck_source_cash_revision_state",
        ),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    coverage_id: Mapped[int] = mapped_column(
        ForeignKey("cash_boundary_coverages.id"), nullable=False
    )
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    previous_revision_id: Mapped[int | None] = mapped_column(
        ForeignKey("source_cash_coverage_revisions.id"), nullable=True
    )
    operation: Mapped[str] = mapped_column(String(16), nullable=False)
    acceptance_state: Mapped[str] = mapped_column(String(16), nullable=False)
    evidence_json: Mapped[str] = mapped_column(Text, nullable=False)
    material_signature: Mapped[str] = mapped_column(String(64), nullable=False)
    previous_projection_json: Mapped[str] = mapped_column(Text, nullable=False)
    reason_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SourceCashCoverageApply(Base):
    __tablename__ = "source_cash_coverage_applies"
    __table_args__ = (
        UniqueConstraint("request_id", name="uq_source_cash_request"),
        CheckConstraint(
            "result_action IN ('created', 'reaffirmed', 'revoked', 'noop')",
            name="ck_source_cash_apply_result",
        ),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    request_id: Mapped[str] = mapped_column(String(64), nullable=False)
    intent_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    confirmation_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    coverage_id: Mapped[int] = mapped_column(
        ForeignKey("cash_boundary_coverages.id"), nullable=False
    )
    revision_id: Mapped[int] = mapped_column(
        ForeignKey("source_cash_coverage_revisions.id"), nullable=False
    )
    result_action: Mapped[str] = mapped_column(String(16), nullable=False)
    committed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class InKindBoundaryCoverage(Base):
    """Affirmative completeness evidence for one account/date interval.

    This is boundary evidence only. It stores no amount and is never inferred
    from position history.
    """

    __tablename__ = "in_kind_boundary_coverages"
    __table_args__ = (
        UniqueConstraint(
            "account_id",
            "covered_from",
            "covered_to",
            name="uq_in_kind_boundary_coverages_account_interval",
        ),
        CheckConstraint(
            "covered_to >= covered_from",
            name="ck_in_kind_boundary_coverages_interval",
        ),
        CheckConstraint(
            "coverage_state IN ('complete', 'unknown')",
            name="ck_in_kind_boundary_coverages_state",
        ),
        CheckConstraint(
            "length(trim(provenance_kind)) > 0",
            name="ck_in_kind_boundary_coverages_provenance_kind",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=False
    )
    covered_from: Mapped[date] = mapped_column(Date, nullable=False)
    covered_to: Mapped[date] = mapped_column(Date, nullable=False)
    coverage_state: Mapped[str] = mapped_column(String(16), nullable=False)
    provenance_kind: Mapped[str] = mapped_column(String(64), nullable=False)
    provenance_reference: Mapped[str | None] = mapped_column(String(128), nullable=True)
    notes: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )

    @property
    def state(self) -> str:
        return self.coverage_state


class InKindMovement(Base):
    """Explicit known non-cash movement marker without a monetary valuation."""

    __tablename__ = "in_kind_movements"
    __table_args__ = (
        CheckConstraint(
            "movement_kind IN ('external_in', 'external_out', 'internal_transfer')",
            name="ck_in_kind_movements_kind",
        ),
        CheckConstraint(
            "(movement_kind = 'external_in' AND source_account_id IS NULL "
            "AND destination_account_id IS NOT NULL) OR "
            "(movement_kind = 'external_out' AND source_account_id IS NOT NULL "
            "AND destination_account_id IS NULL) OR "
            "(movement_kind = 'internal_transfer' AND source_account_id IS NOT NULL "
            "AND destination_account_id IS NOT NULL "
            "AND source_account_id <> destination_account_id)",
            name="ck_in_kind_movements_account_directions",
        ),
        CheckConstraint(
            "quantity IS NULL OR quantity > 0",
            name="ck_in_kind_movements_quantity_positive",
        ),
        CheckConstraint(
            "length(trim(provenance_kind)) > 0",
            name="ck_in_kind_movements_provenance_kind",
        ),
        Index("ix_in_kind_movements_event_date", "event_date"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    reporting_month_id: Mapped[int] = mapped_column(
        ForeignKey("reporting_months.id", ondelete="RESTRICT"), nullable=False
    )
    event_date: Mapped[date] = mapped_column(Date, nullable=False)
    source_account_id: Mapped[int | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=True
    )
    destination_account_id: Mapped[int | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=True
    )
    movement_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    instrument_id: Mapped[int | None] = mapped_column(
        ForeignKey("instruments.id", ondelete="RESTRICT"), nullable=True
    )
    quantity: Mapped[Decimal | None] = mapped_column(Numeric(18, 6), nullable=True)
    provenance_kind: Mapped[str] = mapped_column(String(64), nullable=False)
    provenance_reference: Mapped[str | None] = mapped_column(String(128), nullable=True)
    notes: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class IisProfile(Base):
    __tablename__ = "iis_profiles"
    __table_args__ = (UniqueConstraint("account_id", name="uq_iis_profiles_account_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=False
    )
    iis_type: Mapped[str] = mapped_column(String(32), nullable=False)
    opened_at: Mapped[date] = mapped_column(Date, nullable=False)
    eligible_close_at: Mapped[date | None] = mapped_column(Date, nullable=True)
    notes: Mapped[str | None] = mapped_column(String(2000), nullable=True)


class IisContribution(Base):
    __tablename__ = "iis_contributions"
    __table_args__ = (
        UniqueConstraint("account_id", "tax_year", name="uq_iis_contributions_account_year"),
        CheckConstraint("tax_year BETWEEN 1900 AND 9999", name="ck_iis_contributions_tax_year"),
        CheckConstraint("amount_kopecks >= 0", name="ck_iis_contributions_amount_nonnegative"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=False
    )
    tax_year: Mapped[int] = mapped_column(Integer, nullable=False)
    amount_kopecks: Mapped[int] = mapped_column(BigInteger, nullable=False)
    is_target_reached: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    notes: Mapped[str | None] = mapped_column(String(2000), nullable=True)


class AnnualTaxFact(Base):
    """Immutable line versions. Only the latest version can supply evidence."""

    __tablename__ = "annual_tax_facts"
    __table_args__ = (
        CheckConstraint("tax_year BETWEEN 1900 AND 9999", name="ck_annual_tax_year"),
        Index(
            "uq_annual_tax_line",
            "account_id",
            "tax_year",
            "line_key",
            unique=True,
            sqlite_where=text("previous_id IS NULL"),
        ),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id", ondelete="RESTRICT"))
    tax_year: Mapped[int] = mapped_column(Integer)
    line_key: Mapped[str] = mapped_column(String(64))
    previous_id: Mapped[int | None] = mapped_column(
        ForeignKey("annual_tax_facts.id", ondelete="RESTRICT"), unique=True
    )
    document_json: Mapped[str] = mapped_column(Text)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )


class TaxBenefit(Base):
    __tablename__ = "tax_benefits"
    __table_args__ = (
        UniqueConstraint(
            "account_id",
            "tax_year",
            "benefit_type",
            name="uq_tax_benefits_account_year_type",
        ),
        CheckConstraint("tax_year BETWEEN 1900 AND 9999", name="ck_tax_benefits_tax_year"),
        CheckConstraint("amount_kopecks >= 0", name="ck_tax_benefits_amount_nonnegative"),
        CheckConstraint(
            "status IN ('planned', 'submitted', 'received', 'rejected')",
            name="ck_tax_benefits_status",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=False
    )
    tax_year: Mapped[int] = mapped_column(Integer, nullable=False)
    benefit_type: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    amount_kopecks: Mapped[int] = mapped_column(BigInteger, nullable=False)
    received_at: Mapped[date | None] = mapped_column(Date, nullable=True)
    notes: Mapped[str | None] = mapped_column(String(2000), nullable=True)

    @property
    def counts_as_received(self) -> bool:
        return TaxBenefitStatus(self.status).counts_as_received


class Instrument(Base):
    __tablename__ = "instruments"
    __table_args__ = (
        UniqueConstraint("isin", name="uq_instruments_isin"),
        CheckConstraint(
            "instrument_type IN ('stock', 'bond', 'fund', 'currency', 'gold', 'other')",
            name="ck_instruments_instrument_type",
        ),
        CheckConstraint(
            "nominal_value_kopecks IS NULL OR nominal_value_kopecks >= 0",
            name="ck_instruments_nominal_value_nonnegative",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    instrument_type: Mapped[str] = mapped_column(String(16), nullable=False)
    isin: Mapped[str | None] = mapped_column(String(12), nullable=True)
    ticker: Mapped[str | None] = mapped_column(String(32), nullable=True)
    moex_secid: Mapped[str | None] = mapped_column(String(32), nullable=True)
    currency: Mapped[str] = mapped_column(
        String(3), nullable=False, default=DEFAULT_BASE_CURRENCY, server_default=text("'RUB'")
    )
    nominal_value_kopecks: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    is_active: Mapped[bool] = mapped_column(nullable=False, default=True, server_default=text("1"))
    manual_price_allowed: Mapped[bool] = mapped_column(
        nullable=False, default=True, server_default=text("1")
    )
    notes: Mapped[str | None] = mapped_column(String(2000), nullable=True)


class InstrumentMarketMapping(Base):
    """Accepted market-data mapping for one instrument.

    No row means unmapped. A complete identity with excluded=false is mapped.
    excluded=true always wins for refresh eligibility. provider and
    provider_instrument_id are all-or-nothing; provider_venue_id may be null
    for providers that do not need venue context.
    """

    __tablename__ = "instrument_market_mappings"
    __table_args__ = (
        CheckConstraint(
            "("
            "(provider IS NULL AND provider_instrument_id IS NULL "
            "AND provider_venue_id IS NULL) "
            "OR "
            "(provider IS NOT NULL AND provider_instrument_id IS NOT NULL)"
            ")",
            name="ck_instrument_market_mappings_identity_atomic",
        ),
        CheckConstraint(
            "excluded = 1 OR (provider IS NOT NULL AND provider_instrument_id IS NOT NULL)",
            name="ck_instrument_market_mappings_mapped_complete",
        ),
        CheckConstraint(
            "excluded IN (0, 1)",
            name="ck_instrument_market_mappings_excluded_bool",
        ),
    )

    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instruments.id", ondelete="CASCADE"),
        primary_key=True,
    )
    provider: Mapped[str | None] = mapped_column(String(32), nullable=True)
    provider_instrument_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    provider_venue_id: Mapped[str | None] = mapped_column(String(96), nullable=True)
    excluded: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class InstrumentReferenceData(Base):
    """Saved provider reference facts, separate from quotes and cash evidence."""

    __tablename__ = "instrument_reference_data"

    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instruments.id", ondelete="CASCADE"), primary_key=True
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    provider_uid: Mapped[str] = mapped_column(String(128), nullable=False)
    generation: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="unavailable")
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    source_as_of: Mapped[str | None] = mapped_column(String(64))
    data_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    previous_data_json: Mapped[str | None] = mapped_column(Text)
    groups_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    field_freshness_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    coverage_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    reason_codes_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    last_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class InstrumentReferenceEvent(Base):
    """Provider event identity is scoped by instrument and event kind."""

    __tablename__ = "instrument_reference_events"
    __table_args__ = (
        CheckConstraint(
            "event_kind IN ('CPN', 'CALL', 'MTY', 'CONV')",
            name="ck_instrument_reference_events_kind",
        ),
        Index("ix_instrument_reference_events_confirmed", "instrument_id", "last_confirmed_at"),
    )

    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instruments.id", ondelete="CASCADE"), primary_key=True
    )
    provider: Mapped[str] = mapped_column(String(32), primary_key=True)
    event_kind: Mapped[str] = mapped_column(String(8), primary_key=True)
    event_key: Mapped[str] = mapped_column(String(160), primary_key=True)
    data_json: Mapped[str] = mapped_column(Text, nullable=False)
    field_freshness_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    previous_data_json: Mapped[str | None] = mapped_column(Text)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_confirmed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class BrokerIdentityMapping(Base):
    """Owner-confirmed broker account/instrument identity mapping (ADR 0016).

    Separate from market-data mappings and statement-import mappings.
    Append-only lifecycle: confirm, revoke, remap. No silent backfill.
    """

    __tablename__ = "broker_identity_mappings"
    __table_args__ = (
        Index("ix_broker_identity_mappings_provider_status", "provider", "status"),
        Index(
            "uq_broker_identity_mappings_effective_forward",
            "provider",
            "subject_kind",
            "provider_identity",
            unique=True,
            sqlite_where=text("status = 'effective'"),
        ),
        Index(
            "uq_broker_identity_mappings_effective_instrument_reverse",
            "provider",
            "hermes_instrument_id",
            unique=True,
            sqlite_where=text("status = 'effective' AND subject_kind = 'instrument'"),
        ),
        CheckConstraint(
            "subject_kind IN ('account', 'instrument')",
            name="ck_broker_identity_mappings_subject_kind",
        ),
        CheckConstraint(
            "status IN ('effective', 'revoked', 'superseded')",
            name="ck_broker_identity_mappings_status",
        ),
        CheckConstraint(
            "length(trim(provider)) > 0",
            name="ck_broker_identity_mappings_provider_present",
        ),
        CheckConstraint(
            "length(trim(provider_identity)) > 0",
            name="ck_broker_identity_mappings_identity_present",
        ),
        CheckConstraint(
            "("
            "subject_kind = 'account' "
            "AND hermes_account_id IS NOT NULL "
            "AND hermes_instrument_id IS NULL"
            ") OR ("
            "subject_kind = 'instrument' "
            "AND hermes_instrument_id IS NOT NULL "
            "AND hermes_account_id IS NULL"
            ")",
            name="ck_broker_identity_mappings_target_shape",
        ),
        CheckConstraint(
            "subject_kind = 'instrument' OR observed_isin IS NULL",
            name="ck_broker_identity_mappings_isin_instruments_only",
        ),
        CheckConstraint(
            "("
            "status = 'revoked' AND revoked_at IS NOT NULL"
            ") OR ("
            "status != 'revoked' AND revoked_at IS NULL AND revoke_reason IS NULL"
            ")",
            name="ck_broker_identity_mappings_revoke_clock",
        ),
        CheckConstraint(
            "("
            "status = 'superseded' AND successor_mapping_id IS NOT NULL"
            ") OR ("
            "status != 'superseded'"
            ")",
            name="ck_broker_identity_mappings_superseded_successor",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    subject_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    provider_identity: Mapped[str] = mapped_column(String(128), nullable=False)
    hermes_account_id: Mapped[int | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=True
    )
    hermes_instrument_id: Mapped[int | None] = mapped_column(
        ForeignKey("instruments.id", ondelete="RESTRICT"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    observed_isin: Mapped[str | None] = mapped_column(String(12), nullable=True)
    confirmed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    source_as_of: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    captured_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    predecessor_mapping_id: Mapped[int | None] = mapped_column(
        ForeignKey("broker_identity_mappings.id", ondelete="RESTRICT"), nullable=True
    )
    successor_mapping_id: Mapped[int | None] = mapped_column(
        ForeignKey("broker_identity_mappings.id", ondelete="RESTRICT"), nullable=True
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoke_reason: Mapped[str | None] = mapped_column(String(256), nullable=True)

    @property
    def hermes_target_id(self) -> int:
        if self.subject_kind == "account":
            assert self.hermes_account_id is not None
            return self.hermes_account_id
        assert self.hermes_instrument_id is not None
        return self.hermes_instrument_id


class BrokerBaselineApply(Base):
    """Month-scoped owner-approved current-state baseline provenance (ADR 0016 §8).

    Append-only evidence of a committed baseline apply. Does not store provider
    prices, NKD, P&L, cash, tickers, names, or raw snapshots.
    """

    __tablename__ = "broker_baseline_applies"
    __table_args__ = (
        Index(
            "ix_broker_baseline_applies_month_confirmed",
            "reporting_month_id",
            "confirmed_at",
        ),
        CheckConstraint(
            "length(trim(provider)) > 0",
            name="ck_broker_baseline_applies_provider_present",
        ),
        CheckConstraint(
            "length(trim(apply_fingerprint)) > 0",
            name="ck_broker_baseline_applies_fingerprint_present",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    reporting_month_id: Mapped[int] = mapped_column(
        ForeignKey("reporting_months.id", ondelete="RESTRICT"), nullable=False
    )
    baseline_date: Mapped[date] = mapped_column(Date, nullable=False)
    source_as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    confirmed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    compatibility_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    apply_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)


class BrokerBaselineApplyItem(Base):
    """Selected-row evidence for one committed baseline apply (ADR 0016 §8).

    ``position_snapshot_id`` is the applied snapshot id at commit time. It is
    not a live FK: provenance must not block ordinary draft PositionSnapshot
    delete/replace.
    """

    __tablename__ = "broker_baseline_apply_items"
    __table_args__ = (
        Index("ix_broker_baseline_apply_items_apply_id", "baseline_apply_id"),
        CheckConstraint(
            "action IN ('created', 'updated', 'unchanged')",
            name="ck_broker_baseline_apply_items_action",
        ),
        CheckConstraint(
            "quantity > 0",
            name="ck_broker_baseline_apply_items_quantity_positive",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    reporting_month_id: Mapped[int] = mapped_column(
        ForeignKey("reporting_months.id", ondelete="RESTRICT"), nullable=False
    )
    baseline_apply_id: Mapped[int] = mapped_column(
        ForeignKey("broker_baseline_applies.id", ondelete="CASCADE"), nullable=False
    )
    position_snapshot_id: Mapped[int] = mapped_column(Integer, nullable=False)
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)


class PositionSnapshot(Base):
    __tablename__ = "position_snapshots"
    __table_args__ = (
        CheckConstraint(
            "historical_instrument_type IS NULL OR "
            "historical_instrument_type IN ('stock', 'bond', 'fund', 'currency', 'gold')",
            name="ck_position_snapshots_historical_instrument_type",
        ),
        CheckConstraint(
            "(reporting_month_id IS NULL AND archived_from_period IS NOT NULL) OR "
            "(reporting_month_id IS NOT NULL AND archived_from_period IS NULL)",
            name="ck_position_snapshots_archive_scope",
        ),
        UniqueConstraint(
            "reporting_month_id",
            "account_id",
            "instrument_id",
            name="uq_position_snapshots_month_account_instrument",
        ),
        CheckConstraint("quantity >= 0", name="ck_position_snapshots_quantity_nonnegative"),
        CheckConstraint(
            "average_cost_per_unit_kopecks >= 0",
            name="ck_position_snapshots_average_cost_nonnegative",
        ),
        CheckConstraint(
            "market_price_per_unit_kopecks >= 0",
            name="ck_position_snapshots_market_price_nonnegative",
        ),
        CheckConstraint(
            "accrued_interest_kopecks IS NULL OR accrued_interest_kopecks >= 0",
            name="ck_position_snapshots_accrued_interest_nonnegative",
        ),
        CheckConstraint(
            "market_value_kopecks >= 0",
            name="ck_position_snapshots_market_value_nonnegative",
        ),
        CheckConstraint(
            "cost_basis_kopecks >= 0", name="ck_position_snapshots_cost_basis_nonnegative"
        ),
        CheckConstraint(
            "price_source IN ('manual', 'moex', 'alfa_pdf', 't_invest', 'broker_statement_native')",
            name="ck_position_snapshots_price_source",
        ),
        CheckConstraint(
            "(price_source != 'broker_statement_native' AND "
            "average_cost_per_unit_kopecks IS NOT NULL AND "
            "market_price_per_unit_kopecks IS NOT NULL AND cost_basis_kopecks IS NOT NULL AND "
            "unrealized_result_kopecks IS NOT NULL AND source_import_id IS NULL AND "
            "source_row_key IS NULL AND native_contract_version IS NULL) OR "
            "(price_source = 'broker_statement_native' AND native_contract_version = 1 AND "
            "native_contract_version IS NOT NULL AND source_import_id IS NOT NULL AND "
            "typeof(market_value_kopecks) = 'integer' AND "
            "source_row_key IS NOT NULL AND length(source_row_key) = 64 AND "
            "historical_instrument_type IS NOT NULL AND "
            "historical_instrument_type IN ('stock', 'bond') AND manual_adjustment = 0 AND "
            "((historical_instrument_type = 'stock' AND bond_nkd_basis = 'not_applicable') OR "
            "(historical_instrument_type = 'bond' AND bond_nkd_basis != 'not_applicable')))",
            name="ck_position_snapshots_native_contract",
        ),
        CheckConstraint(
            "bond_nkd_basis IN ('unknown', 'included', 'excluded', 'not_applicable')",
            name="ck_position_snapshots_nkd_basis",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    reporting_month_id: Mapped[int | None] = mapped_column(
        ForeignKey("reporting_months.id", ondelete="RESTRICT"), nullable=True
    )
    archived_from_period: Mapped[str | None] = mapped_column(String(7), nullable=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=False
    )
    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instruments.id", ondelete="RESTRICT"), nullable=False
    )
    quantity: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    # Snapshot-scoped C1 evidence. No default or catalogue fallback for legacy rows.
    historical_instrument_type: Mapped[str | None] = mapped_column(String(16), nullable=True)
    average_cost_per_unit_kopecks: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    market_price_per_unit_kopecks: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    accrued_interest_kopecks: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    market_value_kopecks: Mapped[int] = mapped_column(BigInteger, nullable=False)
    cost_basis_kopecks: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    unrealized_result_kopecks: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    source_import_id: Mapped[int | None] = mapped_column(
        ForeignKey("mybroker_imports.id", ondelete="RESTRICT"), nullable=True
    )
    source_row_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    native_contract_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    bond_nkd_basis: Mapped[str] = mapped_column(
        String(16), nullable=False, default="unknown", server_default=text("'unknown'")
    )
    price_date: Mapped[date] = mapped_column(Date, nullable=False)
    price_carry_reason: Mapped[str | None] = mapped_column(String(16), nullable=True)
    price_source: Mapped[str] = mapped_column(
        String(32), nullable=False, default="manual", server_default=text("'manual'")
    )
    manual_adjustment: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    notes: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class PositionQuoteProvenance(Base):
    """Immutable snapshot-scoped quote provenance written only by apply."""

    __tablename__ = "position_quote_provenance"
    __table_args__ = (
        Index("ix_position_quote_provenance_snapshot_id", "position_snapshot_id"),
        CheckConstraint(
            "normalized_price_kopecks >= 0",
            name="ck_position_quote_provenance_price_nonnegative",
        ),
        CheckConstraint(
            "freshness IN ('ok', 'stale')",
            name="ck_position_quote_provenance_freshness",
        ),
        CheckConstraint(
            "quote_kind IN ('last', 'history')",
            name="ck_position_quote_provenance_quote_kind",
        ),
        CheckConstraint(
            "raw_price_basis IN ('R', 'F')",
            name="ck_position_quote_provenance_basis",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    position_snapshot_id: Mapped[int] = mapped_column(
        ForeignKey("position_snapshots.id", ondelete="CASCADE"),
        nullable=False,
    )
    reporting_month_id: Mapped[int] = mapped_column(
        ForeignKey("reporting_months.id", ondelete="RESTRICT"),
        nullable=False,
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    provider_instrument_id: Mapped[str] = mapped_column(String(128), nullable=False)
    provider_venue_id: Mapped[str | None] = mapped_column(String(96), nullable=True)
    quote_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    raw_price: Mapped[str] = mapped_column(String(32), nullable=False)
    raw_price_basis: Mapped[str] = mapped_column(String(8), nullable=False)
    normalized_price_kopecks: Mapped[int] = mapped_column(BigInteger, nullable=False)
    price_date: Mapped[date] = mapped_column(Date, nullable=False)
    fetched_at_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    target_date: Mapped[date] = mapped_column(Date, nullable=False)
    freshness: Mapped[str] = mapped_column(String(16), nullable=False)
    applied_at_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AlfaSavingsLink(Base):
    __tablename__ = "alfa_savings_links"
    __table_args__ = (UniqueConstraint("account_id", name="uq_alfa_savings_link_account"),)

    source_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False
    )


class DepositSnapshot(Base):
    __tablename__ = "deposit_snapshots"
    __table_args__ = (
        CheckConstraint(
            "deposit_type IN ('deposit', 'savings')",
            name="ck_deposit_snapshots_deposit_type",
        ),
        CheckConstraint("balance_kopecks >= 0", name="ck_deposit_snapshots_balance_nonnegative"),
        CheckConstraint(
            "annual_rate_basis_points >= 0",
            name="ck_deposit_snapshots_annual_rate_nonnegative",
        ),
        CheckConstraint(
            "expected_monthly_interest_kopecks >= 0",
            name="ck_deposit_snapshots_expected_interest_nonnegative",
        ),
        CheckConstraint(
            "actual_interest_received_kopecks >= 0",
            name="ck_deposit_snapshots_actual_interest_nonnegative",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    reporting_month_id: Mapped[int] = mapped_column(
        ForeignKey("reporting_months.id", ondelete="RESTRICT"), nullable=False
    )
    account_id: Mapped[int] = mapped_column(
        ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    deposit_type: Mapped[str] = mapped_column(String(16), nullable=False)
    balance_kopecks: Mapped[int] = mapped_column(BigInteger, nullable=False)
    annual_rate_basis_points: Mapped[int] = mapped_column(Integer, nullable=False)
    expected_monthly_interest_kopecks: Mapped[int] = mapped_column(BigInteger, nullable=False)
    actual_interest_received_kopecks: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    notes: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class DepositReturnEvidence(Base):
    __tablename__ = "deposit_return_evidence"
    snapshot_id: Mapped[int] = mapped_column(
        ForeignKey("deposit_snapshots.id", ondelete="CASCADE"), primary_key=True
    )
    schedule_json: Mapped[str] = mapped_column(Text, nullable=False)


class CashBalance(Base):
    __tablename__ = "cash_balances"
    __table_args__ = (
        CheckConstraint("amount_kopecks >= 0", name="ck_cash_balances_amount_nonnegative"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    reporting_month_id: Mapped[int] = mapped_column(
        ForeignKey("reporting_months.id", ondelete="RESTRICT"), nullable=False
    )
    account_id: Mapped[int | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=True
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    amount_kopecks: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(
        String(3), nullable=False, default=DEFAULT_BASE_CURRENCY, server_default=text("'RUB'")
    )
    include_in_capital: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("1")
    )
    notes: Mapped[str | None] = mapped_column(String(2000), nullable=True)


class IncomeEntry(Base):
    __tablename__ = "income_entries"
    __table_args__ = (
        CheckConstraint(
            "income_type IN ('salary', 'bonus', 'side_income', 'cashback', 'other')",
            name="ck_income_entries_income_type",
        ),
        CheckConstraint("gross_amount_kopecks >= 0", name="ck_income_entries_gross_nonnegative"),
        CheckConstraint("tax_amount_kopecks >= 0", name="ck_income_entries_tax_nonnegative"),
        CheckConstraint("net_amount_kopecks >= 0", name="ck_income_entries_net_nonnegative"),
        CheckConstraint(
            "(gross_amount_kopecks IS NOT NULL AND tax_amount_kopecks IS NOT NULL) OR "
            "(income_type IN ('salary', 'bonus') AND gross_amount_kopecks IS NULL AND "
            "tax_amount_kopecks IS NULL AND net_amount_kopecks > 0)",
            name="ck_income_entries_components",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    actual_fact_origin: Mapped[str | None] = mapped_column(
        String(32), nullable=True, default="saved_actual_v1"
    )
    reporting_month_id: Mapped[int] = mapped_column(
        ForeignKey("reporting_months.id", ondelete="RESTRICT"), nullable=False
    )
    income_type: Mapped[str] = mapped_column(String(16), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    gross_amount_kopecks: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    tax_amount_kopecks: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    net_amount_kopecks: Mapped[int] = mapped_column(BigInteger, nullable=False)
    received_at: Mapped[date | None] = mapped_column(Date, nullable=True)
    is_recurring: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    include_in_cash_flow: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("1")
    )
    include_in_passive_income: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    notes: Mapped[str | None] = mapped_column(String(2000), nullable=True)


class InvestmentCashFlow(Base):
    __tablename__ = "investment_cash_flows"
    __table_args__ = (
        UniqueConstraint(
            "account_id", "source_row_key", name="uq_investment_cash_flows_source_cash"
        ),
        CheckConstraint(
            "(amount_basis = 'gross_components' AND gross_amount_kopecks IS NOT NULL AND "
            "tax_amount_kopecks IS NOT NULL AND commission_amount_kopecks IS NOT NULL AND "
            "source_import_id IS NULL AND source_row_key IS NULL) OR "
            "(amount_basis = 'broker_statement_net_v1' AND gross_amount_kopecks IS NULL AND "
            "tax_amount_kopecks IS NULL AND commission_amount_kopecks IS NULL AND "
            "source_import_id IS NOT NULL AND source_row_key IS NOT NULL AND "
            "length(source_row_key) = 64 AND currency = 'RUB' AND "
            "typeof(net_amount_kopecks) = 'integer' AND "
            "flow_type IN ('coupon', 'dividend', 'interest', 'redemption') AND net_amount_kopecks >= 0)",
            name="ck_investment_cash_flows_amount_basis",
        ),
        CheckConstraint(
            "flow_type IN ('interest', 'coupon', 'dividend', 'redemption', 'deposit', "
            "'withdrawal', 'commission', 'tax', 'realized_profit', 'realized_loss', 'other')",
            name="ck_investment_cash_flows_flow_type",
        ),
        CheckConstraint(
            "gross_amount_kopecks >= 0", name="ck_investment_cash_flows_gross_nonnegative"
        ),
        CheckConstraint("tax_amount_kopecks >= 0", name="ck_investment_cash_flows_tax_nonnegative"),
        CheckConstraint(
            "commission_amount_kopecks >= 0",
            name="ck_investment_cash_flows_commission_nonnegative",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    reporting_month_id: Mapped[int] = mapped_column(
        ForeignKey("reporting_months.id", ondelete="RESTRICT"), nullable=False
    )
    account_id: Mapped[int] = mapped_column(
        ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=False
    )
    instrument_id: Mapped[int | None] = mapped_column(
        ForeignKey("instruments.id", ondelete="RESTRICT"), nullable=True
    )
    flow_type: Mapped[str] = mapped_column(String(16), nullable=False)
    event_date: Mapped[date] = mapped_column(Date, nullable=False)
    gross_amount_kopecks: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    tax_amount_kopecks: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    commission_amount_kopecks: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    amount_basis: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="gross_components",
        server_default=text("'gross_components'"),
    )
    source_import_id: Mapped[int | None] = mapped_column(
        ForeignKey("mybroker_imports.id", ondelete="RESTRICT"), nullable=True
    )
    source_row_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    net_amount_kopecks: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(
        String(3), nullable=False, default=DEFAULT_BASE_CURRENCY, server_default=text("'RUB'")
    )
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    notes: Mapped[str | None] = mapped_column(String(2000), nullable=True)


class ExternalTransferLink(Base):
    """Owner-created identity for the two legs of one account transfer.

    A link is intentionally independent of amount/date matching.  It may be
    created before either leg is entered, while ``status`` records whether the
    owner has supplied a complete opposite-direction pair.
    """

    __tablename__ = "external_transfer_links"
    __table_args__ = (
        UniqueConstraint("transfer_key", name="uq_external_transfer_links_key"),
        CheckConstraint(
            "status IN ('unresolved', 'resolved')",
            name="ck_external_transfer_links_status",
        ),
        CheckConstraint(
            "length(trim(transfer_key)) > 0",
            name="ck_external_transfer_links_key_nonempty",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    transfer_key: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="unresolved", server_default=text("'unresolved'")
    )
    notes: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )

    @property
    def is_resolved(self) -> bool:
        return self.status == "resolved"


class ExternalFlow(Base):
    """Explicit owner-managed cash movement across a tracked-account boundary.

    ``boundary_amount_kopecks`` is the actual non-negative amount crossing the
    boundary.  ``kind`` and ``direction`` deliberately store both the
    high-level semantic and its sign-free account direction; the table check
    constraint prevents them from disagreeing.
    """

    __tablename__ = "external_flows"
    __table_args__ = (
        Index("ix_external_flows_month", "reporting_month_id"),
        Index("ix_external_flows_account", "account_id"),
        Index("ix_external_flows_transfer_link", "transfer_link_id"),
        CheckConstraint(
            "kind IN ('external_contribution', 'external_withdrawal')",
            name="ck_external_flows_kind",
        ),
        CheckConstraint(
            "direction IN ('contribution', 'withdrawal')",
            name="ck_external_flows_direction",
        ),
        CheckConstraint(
            "(kind = 'external_contribution' AND direction = 'contribution') OR "
            "(kind = 'external_withdrawal' AND direction = 'withdrawal')",
            name="ck_external_flows_kind_direction",
        ),
        CheckConstraint(
            "boundary_amount_kopecks >= 0",
            name="ck_external_flows_boundary_amount_nonnegative",
        ),
        CheckConstraint(
            "length(trim(currency)) = 3",
            name="ck_external_flows_currency_length",
        ),
        CheckConstraint(
            "scope_membership IN ('unknown', 'stable_in_scope', 'stable_out_of_scope')",
            name="ck_external_flows_scope_membership",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    reporting_month_id: Mapped[int] = mapped_column(
        ForeignKey("reporting_months.id", ondelete="RESTRICT"), nullable=False
    )
    account_id: Mapped[int] = mapped_column(
        ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=False
    )
    event_date: Mapped[date] = mapped_column(Date, nullable=False)
    boundary_amount_kopecks: Mapped[int] = mapped_column(BigInteger, nullable=False)
    direction: Mapped[str] = mapped_column(String(16), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    currency: Mapped[str] = mapped_column(
        String(3), nullable=False, default=DEFAULT_BASE_CURRENCY, server_default=text("'RUB'")
    )
    scope_membership: Mapped[str] = mapped_column(
        String(24), nullable=False, default="unknown", server_default=text("'unknown'")
    )
    transfer_link_id: Mapped[int | None] = mapped_column(
        ForeignKey("external_transfer_links.id", ondelete="RESTRICT"), nullable=True
    )
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    notes: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )

    @property
    def amount_kopecks(self) -> int:
        """Compatibility spelling for callers that use generic amount wording."""

        return self.boundary_amount_kopecks

    @property
    def flow_kind(self) -> str:
        """Compatibility spelling for the explicit persisted ``kind``."""

        return self.kind

    @property
    def transfer_group_id(self) -> int | None:
        """Compatibility spelling for the durable transfer-link identity."""

        return self.transfer_link_id


class ExternalTransferReconciliationEvidence(Base):
    """One canonical, transfer-specific explanation of a leg amount difference."""

    __tablename__ = "external_transfer_reconciliation_evidence"
    __table_args__ = (
        Index(
            "ix_external_transfer_reconciliation_evidence_transfer",
            "transfer_link_id",
        ),
        CheckConstraint(
            "kind IN ('internal_fee', 'internal_commission', 'internal_tax', "
            "'fx_conversion_spread')",
            name="ck_external_transfer_reconciliation_evidence_kind",
        ),
        CheckConstraint(
            "amount_kopecks >= 0",
            name="ck_external_transfer_reconciliation_evidence_amount_nonnegative",
        ),
        CheckConstraint(
            "length(trim(currency)) = 3",
            name="ck_external_transfer_reconciliation_evidence_currency_length",
        ),
        CheckConstraint(
            "length(trim(source)) > 0",
            name="ck_external_transfer_reconciliation_evidence_source_nonempty",
        ),
        CheckConstraint(
            "length(trim(evidence_reference)) > 0",
            name="ck_external_transfer_reconciliation_evidence_reference_nonempty",
        ),
        UniqueConstraint(
            "evidence_reference",
            name="uq_external_transfer_reconciliation_evidence_reference",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    transfer_link_id: Mapped[int] = mapped_column(
        ForeignKey("external_transfer_links.id", ondelete="RESTRICT"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    amount_kopecks: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    evidence_reference: Mapped[str] = mapped_column(String(128), nullable=False)
    notes: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class ExternalFlowBoundaryGroup(Base):
    """Explicit same-date external-flow group used by observed boundaries."""

    __tablename__ = "external_flow_boundary_groups"
    __table_args__ = (
        Index(
            "ix_external_flow_boundary_groups_month_date",
            "reporting_month_id",
            "boundary_date",
        ),
        CheckConstraint(
            "scope IN ('portfolio', 'account')",
            name="ck_external_flow_boundary_groups_scope",
        ),
        CheckConstraint(
            "(scope = 'portfolio' AND account_id IS NULL) OR "
            "(scope = 'account' AND account_id IS NOT NULL)",
            name="ck_external_flow_boundary_groups_scope_account",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    reporting_month_id: Mapped[int] = mapped_column(
        ForeignKey("reporting_months.id", ondelete="RESTRICT"), nullable=False
    )
    scope: Mapped[str] = mapped_column(String(16), nullable=False)
    account_id: Mapped[int | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=True
    )
    boundary_date: Mapped[date] = mapped_column(Date, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )


class ExternalFlowBoundaryGroupMember(Base):
    """Explicit membership of an external flow in a same-date boundary group."""

    __tablename__ = "external_flow_boundary_group_members"
    __table_args__ = (
        Index(
            "ix_external_flow_boundary_group_members_flow",
            "external_flow_id",
        ),
    )

    boundary_group_id: Mapped[int] = mapped_column(
        ForeignKey("external_flow_boundary_groups.id", ondelete="CASCADE"), primary_key=True
    )
    external_flow_id: Mapped[int] = mapped_column(
        ForeignKey("external_flows.id", ondelete="RESTRICT"), primary_key=True
    )


class ObservedValuationPoint(Base):
    """Owner/provider-captured valuation observation adjacent to an external flow."""

    __tablename__ = "observed_valuation_points"
    __table_args__ = (
        Index(
            "ix_observed_valuation_points_scope_date",
            "scope",
            "account_id",
            "observed_date",
        ),
        Index(
            "ix_observed_valuation_points_flow",
            "external_flow_id",
        ),
        Index(
            "ix_observed_valuation_points_boundary_group",
            "boundary_group_id",
        ),
        CheckConstraint(
            "scope IN ('portfolio', 'account')",
            name="ck_observed_valuation_points_scope",
        ),
        CheckConstraint(
            "(scope = 'portfolio' AND account_id IS NULL) OR "
            "(scope = 'account' AND account_id IS NOT NULL)",
            name="ck_observed_valuation_points_scope_account",
        ),
        CheckConstraint(
            "total_value_kopecks >= 0",
            name="ck_observed_valuation_points_value_nonnegative",
        ),
        CheckConstraint(
            "length(trim(performance_currency)) = 3",
            name="ck_observed_valuation_points_currency_length",
        ),
        CheckConstraint(
            "coverage_status IN ('complete', 'unavailable', 'unknown')",
            name="ck_observed_valuation_points_coverage",
        ),
        CheckConstraint(
            "quality IN ('exact', 'unavailable', 'unknown')",
            name="ck_observed_valuation_points_quality",
        ),
        CheckConstraint(
            "length(trim(provenance_kind)) > 0",
            name="ck_observed_valuation_points_provenance_kind",
        ),
        CheckConstraint(
            "relation IN ('pre_external_flow', 'post_external_flow')",
            name="ck_observed_valuation_points_relation",
        ),
        CheckConstraint(
            "(external_flow_id IS NOT NULL AND boundary_group_id IS NULL) OR "
            "(external_flow_id IS NULL AND boundary_group_id IS NOT NULL)",
            name="ck_observed_valuation_points_single_boundary_target",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    reporting_month_id: Mapped[int] = mapped_column(
        ForeignKey("reporting_months.id", ondelete="RESTRICT"), nullable=False
    )
    scope: Mapped[str] = mapped_column(String(16), nullable=False)
    account_id: Mapped[int | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=True
    )
    observed_date: Mapped[date] = mapped_column(Date, nullable=False)
    total_value_kopecks: Mapped[int] = mapped_column(BigInteger, nullable=False)
    performance_currency: Mapped[str] = mapped_column(String(3), nullable=False)
    coverage_status: Mapped[str] = mapped_column(String(16), nullable=False)
    quality: Mapped[str] = mapped_column(String(16), nullable=False)
    provenance_kind: Mapped[str] = mapped_column(String(64), nullable=False)
    provenance_reference: Mapped[str | None] = mapped_column(String(128), nullable=True)
    relation: Mapped[str] = mapped_column(String(24), nullable=False)
    external_flow_id: Mapped[int | None] = mapped_column(
        ForeignKey("external_flows.id", ondelete="RESTRICT"), nullable=True
    )
    boundary_group_id: Mapped[int | None] = mapped_column(
        ForeignKey("external_flow_boundary_groups.id", ondelete="RESTRICT"), nullable=True
    )
    material_signature: Mapped[str | None] = mapped_column(String(64), nullable=True)
    notes: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )

    @property
    def value_kopecks(self) -> int:
        """Compatibility spelling for callers using generic valuation wording."""

        return self.total_value_kopecks


# Public vocabulary aliases keep the implementation discoverable for the
# observed-point and boundary-group terminology used by downstream tasks.
ValuationBoundaryGroup = ExternalFlowBoundaryGroup
ValuationBoundaryGroupMember = ExternalFlowBoundaryGroupMember
ObservedValuationBoundary = ObservedValuationPoint


# Public vocabulary aliases for callers that use the contract's
# ``boundary-flow`` / ``transfer-link`` terminology.
ExternalBoundaryFlow = ExternalFlow
TransferLink = ExternalTransferLink


class ExpectedCashFlow(Base):
    __tablename__ = "expected_cash_flows"
    __table_args__ = (
        CheckConstraint(
            "(reporting_month_id IS NULL AND archived_from_period IS NOT NULL) OR "
            "(reporting_month_id IS NOT NULL AND archived_from_period IS NULL)",
            name="ck_expected_cash_flows_archive_scope",
        ),
        UniqueConstraint(
            "reporting_month_id",
            "account_id",
            "instrument_id",
            "flow_type",
            "expected_date",
            "forecast_version",
            name="uq_expected_cash_flows_snapshot_event",
        ),
        CheckConstraint(
            "flow_type IN ('coupon', 'dividend', 'interest', 'redemption', 'other')",
            name="ck_expected_cash_flows_flow_type",
        ),
        CheckConstraint(
            "gross_amount_kopecks >= 0", name="ck_expected_cash_flows_gross_nonnegative"
        ),
        CheckConstraint(
            "expected_tax_amount_kopecks IS NULL OR expected_tax_amount_kopecks >= 0",
            name="ck_expected_cash_flows_tax_nonnegative",
        ),
        CheckConstraint(
            "expected_net_amount_kopecks >= 0", name="ck_expected_cash_flows_net_nonnegative"
        ),
        CheckConstraint(
            "typeof(payout_link_revision) = 'integer' AND payout_link_revision >= 0",
            name="ck_expected_cash_flows_payout_link_revision",
        ),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    payout_link_revision: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    reporting_month_id: Mapped[int | None] = mapped_column(
        ForeignKey("reporting_months.id", ondelete="RESTRICT"), nullable=True
    )
    archived_from_period: Mapped[str | None] = mapped_column(String(7), nullable=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=False
    )
    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instruments.id", ondelete="RESTRICT"), nullable=False
    )
    flow_type: Mapped[str] = mapped_column(String(16), nullable=False)
    expected_date: Mapped[date] = mapped_column(Date, nullable=False)
    gross_amount_kopecks: Mapped[int] = mapped_column(BigInteger, nullable=False)
    expected_tax_amount_kopecks: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    expected_net_amount_kopecks: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(
        String(3), nullable=False, default=DEFAULT_BASE_CURRENCY, server_default=text("'RUB'")
    )
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    source_as_of_date: Mapped[date] = mapped_column(Date, nullable=False)
    forecast_version: Mapped[str] = mapped_column(String(32), nullable=False)
    is_confirmed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    is_approximate: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    notes: Mapped[str | None] = mapped_column(String(2000), nullable=True)


class CurrentPayoutForecast(Base):
    """Last verified reference schedule for one saved position and forecast version."""

    __tablename__ = "current_payout_forecasts"

    position_id: Mapped[int] = mapped_column(
        ForeignKey("position_snapshots.id", ondelete="CASCADE"), primary_key=True
    )
    forecast_version: Mapped[str] = mapped_column(String(32), primary_key=True)
    provider_uid: Mapped[str] = mapped_column(String(128), nullable=False)
    position_quantity: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    events_json: Mapped[str] = mapped_column(Text, nullable=False)


class AppliedProviderPayout(Base):
    """Current owner-accepted provider payout for one month/account/instrument identity."""

    __tablename__ = "applied_provider_payouts"
    __table_args__ = (
        CheckConstraint(
            "(reporting_month_id IS NULL AND archived_from_period IS NOT NULL) OR "
            "(reporting_month_id IS NOT NULL AND archived_from_period IS NULL)",
            name="ck_applied_provider_payouts_archive_scope",
        ),
        UniqueConstraint(
            "reporting_month_id",
            "account_id",
            "instrument_id",
            "provider",
            "provider_instrument_uid",
            "event_kind",
            "identity_key",
            name="uq_applied_provider_payouts_identity",
        ),
        Index("ix_applied_provider_payouts_month", "reporting_month_id"),
        CheckConstraint(
            "event_kind IN ('coupon', 'dividend', 'redemption')",
            name="ck_applied_provider_payouts_event_kind",
        ),
        CheckConstraint(
            "lifecycle IN ('active', 'cancelled', 'dismissed')",
            name="ck_applied_provider_payouts_lifecycle",
        ),
        CheckConstraint("currency = 'RUB'", name="ck_applied_provider_payouts_currency_rub"),
        CheckConstraint(
            "amount_basis IN ('provider_announced')",
            name="ck_applied_provider_payouts_amount_basis",
        ),
        CheckConstraint("quantity >= 0", name="ck_applied_provider_payouts_quantity_nonnegative"),
        CheckConstraint(
            "total_amount_kopecks >= 0",
            name="ck_applied_provider_payouts_total_nonnegative",
        ),
        CheckConstraint(
            "length(per_unit_amount) > 0",
            name="ck_applied_provider_payouts_per_unit_present",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    reporting_month_id: Mapped[int | None] = mapped_column(
        ForeignKey("reporting_months.id", ondelete="RESTRICT"), nullable=True
    )
    archived_from_period: Mapped[str | None] = mapped_column(String(7), nullable=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=False
    )
    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instruments.id", ondelete="RESTRICT"), nullable=False
    )
    source_position_snapshot_id: Mapped[int] = mapped_column(
        ForeignKey("position_snapshots.id", ondelete="RESTRICT"), nullable=False
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    provider_instrument_uid: Mapped[str] = mapped_column(String(128), nullable=False)
    event_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    identity_key: Mapped[str] = mapped_column(String(128), nullable=False)
    lifecycle: Mapped[str] = mapped_column(
        String(16), nullable=False, default="active", server_default=text("'active'")
    )
    payment_date: Mapped[date] = mapped_column(Date, nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    per_unit_amount: Mapped[str] = mapped_column(String(64), nullable=False)
    total_amount_kopecks: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(
        String(3), nullable=False, default=DEFAULT_BASE_CURRENCY, server_default=text("'RUB'")
    )
    amount_basis: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="provider_announced",
        server_default=text("'provider_announced'"),
    )
    is_approximate: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("1")
    )
    provider_status: Mapped[str | None] = mapped_column(String(64), nullable=True)
    first_applied_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AppliedPayoutRevision(Base):
    """Append-only audit of one successful apply/revise/cancel/dismiss."""

    __tablename__ = "applied_payout_revisions"
    __table_args__ = (
        Index("ix_applied_payout_revisions_payout_id", "applied_payout_id"),
        CheckConstraint(
            "revision_kind IN ('apply', 'revise', 'cancel', 'dismiss')",
            name="ck_applied_payout_revisions_kind",
        ),
        CheckConstraint(
            "event_kind IN ('coupon', 'dividend', 'redemption')",
            name="ck_applied_payout_revisions_event_kind",
        ),
        CheckConstraint(
            "lifecycle IN ('active', 'cancelled', 'dismissed')",
            name="ck_applied_payout_revisions_lifecycle",
        ),
        CheckConstraint("currency = 'RUB'", name="ck_applied_payout_revisions_currency_rub"),
        CheckConstraint(
            "amount_basis IN ('provider_announced')",
            name="ck_applied_payout_revisions_amount_basis",
        ),
        CheckConstraint("quantity >= 0", name="ck_applied_payout_revisions_quantity_nonnegative"),
        CheckConstraint(
            "total_amount_kopecks >= 0",
            name="ck_applied_payout_revisions_total_nonnegative",
        ),
        CheckConstraint(
            "length(per_unit_amount) > 0",
            name="ck_applied_payout_revisions_per_unit_present",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    applied_payout_id: Mapped[int] = mapped_column(
        ForeignKey("applied_provider_payouts.id", ondelete="RESTRICT"), nullable=False
    )
    revision_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    source_position_snapshot_id: Mapped[int] = mapped_column(
        ForeignKey("position_snapshots.id", ondelete="RESTRICT"), nullable=False
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    provider_instrument_uid: Mapped[str] = mapped_column(String(128), nullable=False)
    event_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    identity_key: Mapped[str] = mapped_column(String(128), nullable=False)
    lifecycle: Mapped[str] = mapped_column(String(16), nullable=False)
    payment_date: Mapped[date] = mapped_column(Date, nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    per_unit_amount: Mapped[str] = mapped_column(String(64), nullable=False)
    total_amount_kopecks: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    amount_basis: Mapped[str] = mapped_column(String(32), nullable=False)
    is_approximate: Mapped[bool] = mapped_column(Boolean, nullable=False)
    provider_status: Mapped[str | None] = mapped_column(String(64), nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    applied_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AppliedPayoutReconciliation(Base):
    """Forecast decisions or immutable actual provenance; never another money row."""

    __tablename__ = "applied_payout_reconciliations"
    __table_args__ = (
        Index(
            "uq_applied_payout_reconciliations_payout",
            "applied_payout_id",
            unique=True,
            sqlite_where=text(f"{LIVE} AND applied_payout_id IS NOT NULL"),
        ),
        Index(
            "uq_applied_payout_reconciliations_active_manual_flow",
            "expected_cash_flow_id",
            unique=True,
            sqlite_where=text(f"{LIVE} AND expected_cash_flow_id IS NOT NULL"),
        ),
        Index(
            "uq_applied_payout_reconciliations_active_actual_flow",
            "investment_cash_flow_id",
            unique=True,
            sqlite_where=text(f"{LIVE} AND investment_cash_flow_id IS NOT NULL"),
        ),
        Index(
            "uq_applied_payout_reconciliations_active_provider_event",
            "provider_event_key",
            unique=True,
            sqlite_where=text(f"{LIVE} AND provider_event_key IS NOT NULL"),
        ),
        Index(
            "uq_applied_payout_reconciliations_successor",
            "supersedes_id",
            unique=True,
            sqlite_where=text("supersedes_id IS NOT NULL"),
        ),
        Index(
            "uq_applied_payout_reconciliations_legacy_payout",
            "applied_payout_id",
            unique=True,
            sqlite_where=text("investment_cash_flow_id IS NULL AND retired_request_id IS NULL"),
        ),
        Index(
            "uq_applied_payout_reconciliations_receipt_actual",
            "accepted_request_id",
            "investment_cash_flow_id",
            unique=True,
            sqlite_where=text("accepted_request_id IS NOT NULL"),
        ),
        CheckConstraint(
            LINK_CHECK,
            name="ck_applied_payout_reconciliations_decision",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    applied_payout_id: Mapped[int | None] = mapped_column(
        ForeignKey("applied_provider_payouts.id", ondelete="RESTRICT", onupdate="NO ACTION"),
        nullable=True,
    )
    expected_cash_flow_id: Mapped[int | None] = mapped_column(
        ForeignKey("expected_cash_flows.id", ondelete="RESTRICT", onupdate="NO ACTION"),
        nullable=True,
    )
    investment_cash_flow_id: Mapped[int | None] = mapped_column(
        ForeignKey("investment_cash_flows.id", ondelete="RESTRICT", onupdate="NO ACTION")
    )
    applied_payout_revision_id: Mapped[int | None] = mapped_column(
        ForeignKey("applied_payout_revisions.id", ondelete="RESTRICT", onupdate="NO ACTION"),
        index=True,
    )
    money_proof_request_id: Mapped[str | None] = mapped_column(
        ForeignKey("broker_month_applies.request_id", ondelete="RESTRICT", onupdate="NO ACTION"),
        index=True,
    )
    accepted_request_id: Mapped[str | None] = mapped_column(
        ForeignKey("broker_month_applies.request_id", ondelete="RESTRICT", onupdate="NO ACTION"),
        index=True,
    )
    retired_request_id: Mapped[str | None] = mapped_column(
        ForeignKey("broker_month_applies.request_id", ondelete="RESTRICT", onupdate="NO ACTION"),
        index=True,
    )
    supersedes_id: Mapped[int | None] = mapped_column(
        ForeignKey("applied_payout_reconciliations.id", ondelete="RESTRICT", onupdate="NO ACTION")
    )
    provider_event_key: Mapped[str | None] = mapped_column(String(64))
    counting_decision: Mapped[str] = mapped_column(String(16), nullable=False)
    archived_from_period: Mapped[str | None] = mapped_column(String(7), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class AppliedStatementEvent(Base):
    """Current owner-accepted Alfa depository income-report event.

    At most one *active* row per provider + canonical R06-07 natural identity.
    Retracted rows remain as frozen audit and do not participate in matching.
    Raw PDF bytes, extracted text, provider account refs and beneficiary
    data are never stored here.
    """

    __tablename__ = "applied_statement_events"
    __table_args__ = (
        UniqueConstraint(
            "investment_cash_flow_id",
            name="uq_applied_statement_events_cash_flow",
        ),
        Index("ix_applied_statement_events_account", "account_id"),
        Index(
            "uq_applied_statement_events_active_identity",
            "provider",
            "natural_identity",
            unique=True,
            sqlite_where=text("status = 'active'"),
        ),
        CheckConstraint(
            "provider IN ('alfa_depository_income_report')",
            name="ck_applied_statement_events_provider",
        ),
        CheckConstraint(
            "event_kind IN ('dividend', 'coupon', 'redemption')",
            name="ck_applied_statement_events_event_kind",
        ),
        CheckConstraint(
            "link_mode IN ('statement_created', 'linked_existing')",
            name="ck_applied_statement_events_link_mode",
        ),
        CheckConstraint(
            "status IN ('active', 'retracted')",
            name="ck_applied_statement_events_status",
        ),
        CheckConstraint(
            "(status = 'active' AND investment_cash_flow_id IS NOT NULL "
            "AND retracted_at IS NULL) OR "
            "(status = 'retracted' AND investment_cash_flow_id IS NULL "
            "AND retracted_at IS NOT NULL)",
            name="ck_applied_statement_events_retract_state",
        ),
        CheckConstraint(
            "length(natural_identity) > 0",
            name="ck_applied_statement_events_identity_present",
        ),
        CheckConstraint(
            "length(material_fingerprint) = 64",
            name="ck_applied_statement_events_fingerprint_sha256",
        ),
        CheckConstraint(
            "length(document_sha256) = 64",
            name="ck_applied_statement_events_document_sha256",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=False
    )
    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instruments.id", ondelete="RESTRICT"), nullable=False
    )
    event_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    isin: Mapped[str] = mapped_column(String(12), nullable=False)
    record_date: Mapped[date] = mapped_column(Date, nullable=False)
    natural_identity: Mapped[str] = mapped_column(String(256), nullable=False)
    material_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    investment_cash_flow_id: Mapped[int | None] = mapped_column(
        ForeignKey("investment_cash_flows.id", ondelete="RESTRICT"), nullable=True
    )
    document_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    link_mode: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="active", server_default=text("'active'")
    )
    retracted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AppliedStatementEventRevision(Base):
    """Append-only audit of one successful apply, revise, link_existing, or retract."""

    __tablename__ = "applied_statement_event_revisions"
    __table_args__ = (
        Index(
            "ix_applied_statement_event_revisions_event_id",
            "applied_statement_event_id",
        ),
        CheckConstraint(
            "revision_kind IN ('apply', 'revise', 'link_existing', 'retract')",
            name="ck_applied_statement_event_revisions_kind",
        ),
        CheckConstraint(
            "event_kind IN ('dividend', 'coupon', 'redemption')",
            name="ck_applied_statement_event_revisions_event_kind",
        ),
        CheckConstraint(
            "gross_currency = 'RUB'",
            name="ck_applied_statement_event_revisions_gross_currency_rub",
        ),
        CheckConstraint(
            "net_currency = 'RUB'",
            name="ck_applied_statement_event_revisions_net_currency_rub",
        ),
        CheckConstraint(
            "gross_amount_kopecks >= 0",
            name="ck_applied_statement_event_revisions_gross_nonnegative",
        ),
        CheckConstraint(
            "net_amount_kopecks >= 0",
            name="ck_applied_statement_event_revisions_net_nonnegative",
        ),
        CheckConstraint(
            "length(quantity) > 0",
            name="ck_applied_statement_event_revisions_quantity_present",
        ),
        CheckConstraint(
            "length(per_unit) > 0",
            name="ck_applied_statement_event_revisions_per_unit_present",
        ),
        CheckConstraint(
            "(tax_available = 0 AND tax_amount_kopecks IS NULL) OR "
            "(tax_available = 1 AND tax_amount_kopecks IS NOT NULL "
            "AND tax_amount_kopecks >= 0)",
            name="ck_applied_statement_event_revisions_tax_evidence",
        ),
        CheckConstraint(
            "length(natural_identity) > 0",
            name="ck_applied_statement_event_revisions_identity_present",
        ),
        CheckConstraint(
            "length(material_fingerprint) = 64",
            name="ck_applied_statement_event_revisions_fingerprint_sha256",
        ),
        CheckConstraint(
            "length(document_sha256) = 64",
            name="ck_applied_statement_event_revisions_document_sha256",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    applied_statement_event_id: Mapped[int] = mapped_column(
        ForeignKey("applied_statement_events.id", ondelete="RESTRICT"), nullable=False
    )
    revision_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    document_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    natural_identity: Mapped[str] = mapped_column(String(256), nullable=False)
    material_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=False
    )
    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instruments.id", ondelete="RESTRICT"), nullable=False
    )
    event_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    isin: Mapped[str] = mapped_column(String(12), nullable=False)
    record_date: Mapped[date] = mapped_column(Date, nullable=False)
    event_date: Mapped[date] = mapped_column(Date, nullable=False)
    quantity: Mapped[str] = mapped_column(String(64), nullable=False)
    per_unit: Mapped[str] = mapped_column(String(64), nullable=False)
    gross_amount_kopecks: Mapped[int] = mapped_column(BigInteger, nullable=False)
    gross_currency: Mapped[str] = mapped_column(String(3), nullable=False)
    tax_available: Mapped[bool] = mapped_column(Boolean, nullable=False)
    tax_amount_kopecks: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    tax_rate: Mapped[str | None] = mapped_column(String(64), nullable=True)
    net_amount_kopecks: Mapped[int] = mapped_column(BigInteger, nullable=False)
    net_currency: Mapped[str] = mapped_column(String(3), nullable=False)
    applied_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class LegacyDiaryEntry(Base):
    """Rows previously counted by the diary of an already closed manual month."""

    __tablename__ = "legacy_diary_entries"

    expense_entry_id: Mapped[int] = mapped_column(
        ForeignKey("expense_entries.id", ondelete="CASCADE"), primary_key=True
    )


class MonthDiaryExpense(Base):
    """Frozen approved contributions, independent of mutable diary operations."""

    __tablename__ = "month_diary_expenses"

    reporting_month_id: Mapped[int] = mapped_column(
        ForeignKey("reporting_months.id", ondelete="CASCADE"), primary_key=True
    )
    receipt_json: Mapped[str] = mapped_column(Text, nullable=False)


class ExpenseEntry(Base):
    __tablename__ = "expense_entries"
    __table_args__ = (
        CheckConstraint(
            "expense_type IN ('mandatory', 'comfortable', 'other')",
            name="ck_expense_entries_expense_type",
        ),
        CheckConstraint("amount_kopecks >= 0", name="ck_expense_entries_amount_nonnegative"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    actual_fact_origin: Mapped[str | None] = mapped_column(
        String(32), nullable=True, default="saved_actual_v1"
    )
    reporting_month_id: Mapped[int] = mapped_column(
        ForeignKey("reporting_months.id", ondelete="RESTRICT"), nullable=False
    )
    category: Mapped[str] = mapped_column(String(128), nullable=False)
    amount_kopecks: Mapped[int] = mapped_column(BigInteger, nullable=False)
    expense_type: Mapped[str] = mapped_column(String(16), nullable=False)
    is_recurring: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    notes: Mapped[str | None] = mapped_column(String(2000), nullable=True)


class SavingAllocation(Base):
    __tablename__ = "saving_allocations"
    __table_args__ = (
        CheckConstraint("amount_kopecks >= 0", name="ck_saving_allocations_amount_nonnegative"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    actual_fact_origin: Mapped[str | None] = mapped_column(
        String(32), nullable=True, default="saved_actual_v1"
    )
    reporting_month_id: Mapped[int] = mapped_column(
        ForeignKey("reporting_months.id", ondelete="RESTRICT"), nullable=False
    )
    destination: Mapped[str] = mapped_column(String(128), nullable=False)
    amount_kopecks: Mapped[int] = mapped_column(BigInteger, nullable=False)
    notes: Mapped[str | None] = mapped_column(String(2000), nullable=True)


class Debt(Base):
    __tablename__ = "debts"
    __table_args__ = (
        CheckConstraint(
            "debt_type IN ('credit_card', 'other')",
            name="ck_debts_debt_type",
        ),
        CheckConstraint(
            "current_balance_kopecks >= 0", name="ck_debts_current_balance_nonnegative"
        ),
        CheckConstraint(
            "annual_rate_basis_points IS NULL OR annual_rate_basis_points >= 0",
            name="ck_debts_annual_rate_nonnegative",
        ),
        CheckConstraint(
            "linked_account_id IS NULL OR "
            "(debt_type = 'credit_card' AND include_in_liquid_capital)",
            name="ck_debts_linked_account_eligibility",
        ),
        UniqueConstraint(
            "reporting_month_id",
            "linked_account_id",
            name="uq_debts_reporting_month_linked_account",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    reporting_month_id: Mapped[int] = mapped_column(
        ForeignKey("reporting_months.id", ondelete="RESTRICT"), nullable=False
    )
    debt_type: Mapped[str] = mapped_column(String(16), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    current_balance_kopecks: Mapped[int] = mapped_column(BigInteger, nullable=False)
    include_in_liquid_capital: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("1")
    )
    annual_rate_basis_points: Mapped[int | None] = mapped_column(Integer, nullable=True)
    next_due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    contract_end_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    notes: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    linked_account_id: Mapped[int | None] = mapped_column(
        ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=True
    )


class PlannedBudgetLine(Base):
    __tablename__ = "planned_budget_lines"
    __table_args__ = (
        Index("ix_planned_budget_lines_month", "reporting_month_id"),
        CheckConstraint(
            "expense_type IN ('mandatory', 'comfortable', 'other')",
            name="ck_planned_budget_lines_expense_type",
        ),
        CheckConstraint(
            "planned_amount_kopecks >= 0",
            name="ck_planned_budget_lines_amount_nonnegative",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    reporting_month_id: Mapped[int] = mapped_column(
        ForeignKey("reporting_months.id", ondelete="RESTRICT"), nullable=False
    )
    category: Mapped[str] = mapped_column(String(128), nullable=False)
    planned_amount_kopecks: Mapped[int] = mapped_column(BigInteger, nullable=False)
    expense_type: Mapped[str] = mapped_column(String(16), nullable=False)
    notes: Mapped[str | None] = mapped_column(String(2000), nullable=True)


class PropertySnapshot(Base):
    __tablename__ = "property_snapshots"
    __table_args__ = (
        CheckConstraint(
            "estimated_value_kopecks >= 0", name="ck_property_snapshots_value_nonnegative"
        ),
        CheckConstraint(
            "mortgage_balance_kopecks >= 0", name="ck_property_snapshots_mortgage_nonnegative"
        ),
        CheckConstraint(
            "monthly_payment_kopecks >= 0", name="ck_property_snapshots_payment_nonnegative"
        ),
        CheckConstraint(
            "mortgage_annual_rate_basis_points IS NULL OR mortgage_annual_rate_basis_points >= 0",
            name="ck_property_snapshots_mortgage_rate_nonnegative",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    reporting_month_id: Mapped[int] = mapped_column(
        ForeignKey("reporting_months.id", ondelete="RESTRICT"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    estimated_value_kopecks: Mapped[int] = mapped_column(BigInteger, nullable=False)
    mortgage_balance_kopecks: Mapped[int] = mapped_column(BigInteger, nullable=False)
    monthly_payment_kopecks: Mapped[int] = mapped_column(BigInteger, nullable=False)
    mortgage_annual_rate_basis_points: Mapped[int | None] = mapped_column(Integer, nullable=True)
    notes: Mapped[str | None] = mapped_column(String(2000), nullable=True)


class Goal(Base):
    __tablename__ = "goals"
    __table_args__ = (
        Index(
            "uq_goals_single_main",
            "is_main",
            unique=True,
            sqlite_where=text("is_main = 1"),
        ),
        CheckConstraint(
            "goal_type IN ('passive_income', 'capital', 'expense_coverage', "
            "'mortgage_coverage', 'other')",
            name="ck_goals_goal_type",
        ),
        CheckConstraint("target_value_kopecks >= 0", name="ck_goals_target_value_nonnegative"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    goal_type: Mapped[str] = mapped_column(String(32), nullable=False)
    target_value_kopecks: Mapped[int] = mapped_column(BigInteger, nullable=False)
    target_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("1")
    )
    is_main: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("0")
    )
    calculation_mode: Mapped[str] = mapped_column(String(64), nullable=False)
    notes: Mapped[str | None] = mapped_column(String(2000), nullable=True)


class MonthlyComment(Base):
    __tablename__ = "monthly_comments"
    __table_args__ = (
        UniqueConstraint(
            "reporting_month_id", "position", name="uq_monthly_comments_month_position"
        ),
        CheckConstraint("position >= 1", name="ck_monthly_comments_position_positive"),
        CheckConstraint("length(text) > 0", name="ck_monthly_comments_text_nonempty"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    reporting_month_id: Mapped[int] = mapped_column(
        ForeignKey("reporting_months.id", ondelete="RESTRICT"), nullable=False
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(String(2000), nullable=False)


class LegacyMigrationRun(Base):
    __tablename__ = "legacy_migration_runs"
    __table_args__ = (
        UniqueConstraint("source_sha256", name="uq_legacy_migration_runs_source_sha256"),
        CheckConstraint("month_count > 0", name="ck_legacy_migration_runs_month_count_positive"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    source_file: Mapped[str] = mapped_column(String(255), nullable=False)
    policy: Mapped[str] = mapped_column(String(32), nullable=False)
    backup_id: Mapped[str] = mapped_column(String(128), nullable=False)
    month_count: Mapped[int] = mapped_column(Integer, nullable=False)
    summary_json: Mapped[str] = mapped_column(Text, nullable=False)
    applied_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class TaxBracket(Base):
    __tablename__ = "tax_brackets"
    __table_args__ = (
        UniqueConstraint("year", "threshold_from_kopecks", name="uq_tax_brackets_year_from"),
        CheckConstraint("threshold_from_kopecks >= 0", name="ck_tax_brackets_from_nonnegative"),
        CheckConstraint(
            "threshold_to_kopecks IS NULL OR threshold_to_kopecks > threshold_from_kopecks",
            name="ck_tax_brackets_to_after_from",
        ),
        CheckConstraint("rate_bps >= 0", name="ck_tax_brackets_rate_nonnegative"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    year: Mapped[int] = mapped_column(Integer, nullable=False)
    threshold_from_kopecks: Mapped[int] = mapped_column(BigInteger, nullable=False)
    threshold_to_kopecks: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    rate_bps: Mapped[int] = mapped_column(Integer, nullable=False)


class OwnerManualGoldHistory(Base):
    """Stable, source-only Owner history identity; never a financial snapshot."""

    __tablename__ = "owner_manual_gold_histories"
    __table_args__ = (UniqueConstraint("account_id", "instrument_id", name="uq_owner_gold_scope"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"), nullable=False)
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class OwnerManualGoldHistoryRevision(Base):
    """Append-only full declarations, retaining superseded event facts."""

    __tablename__ = "owner_manual_gold_history_revisions"
    __table_args__ = (
        UniqueConstraint("history_id", "revision", name="uq_owner_gold_revision"),
        CheckConstraint("revision > 0", name="ck_owner_gold_revision_positive"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    history_id: Mapped[int] = mapped_column(
        ForeignKey("owner_manual_gold_histories.id"), nullable=False
    )
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    contract_version: Mapped[str] = mapped_column(String(64), nullable=False)
    declaration_json: Mapped[str] = mapped_column(Text, nullable=False)
    bindings_json: Mapped[str] = mapped_column(Text, nullable=False)
    material_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    confirmation_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class OwnerManualGoldHistoryApply(Base):
    """Immutable request receipt identifying the originally accepted revision."""

    __tablename__ = "owner_manual_gold_history_applies"
    __table_args__ = (UniqueConstraint("request_id", name="uq_owner_gold_request"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    request_id: Mapped[str] = mapped_column(String(64), nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    revision_id: Mapped[int] = mapped_column(
        ForeignKey("owner_manual_gold_history_revisions.id"), nullable=False
    )
    accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


# Register optional decision tables with this same Base.
from hermes_finance import persistence_flows as _flows  # noqa: E402, F401
