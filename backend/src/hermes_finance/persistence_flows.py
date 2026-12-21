"""Owner decisions only. No extra cash, holdings, payments or edits to original evidence."""

from datetime import date

from sqlalchemy import BigInteger, CheckConstraint, Date, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from hermes_finance.persistence import Base


class ReviewedFunding(Base):
    __tablename__ = "reviewed_funding"
    __table_args__ = (
        CheckConstraint("role IN ('outside','unresolved')"),
        {"sqlite_autoincrement": True},
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    flow_id: Mapped[str] = mapped_column(ForeignKey("historical_owner_flows.id"), index=True)
    # A reference, not ownership of a diary row. Removal invalidates this link.
    bank_id: Mapped[int | None] = mapped_column(Integer)
    role: Mapped[str] = mapped_column(String(16))
    binding: Mapped[str] = mapped_column(String(64))


class FundingObservation(Base):
    __tablename__ = "funding_observations"
    __table_args__ = (
        CheckConstraint("before_kopecks >= 0 AND after_kopecks >= 0"),
        {"sqlite_autoincrement": True},
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    binding: Mapped[str] = mapped_column(String(64), index=True)
    before_kopecks: Mapped[int] = mapped_column(BigInteger)
    after_kopecks: Mapped[int] = mapped_column(BigInteger)
    reference: Mapped[str] = mapped_column(String(128))


class RuleAccountBinding(Base):
    """Survives display-name changes, expires on deletion or account reclassification."""

    __tablename__ = "rule_account_bindings"
    __table_args__ = ({"sqlite_autoincrement": True},)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("accounts.id", ondelete="CASCADE"), unique=True
    )
    token: Mapped[str] = mapped_column(String(32))


class ReinvestmentRule(Base):
    __tablename__ = "reinvestment_rules"
    __table_args__ = ({"sqlite_autoincrement": True},)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    effective_from: Mapped[date] = mapped_column(Date, unique=True)
    accounts_json: Mapped[str] = mapped_column(Text)


class IncomeAllocation(Base):
    __tablename__ = "income_allocations"
    __table_args__ = ({"sqlite_autoincrement": True},)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    income_key: Mapped[str] = mapped_column(String(64), index=True)
    # SET NULL preserves the audit entry and prevents a reused integer id
    # from inheriting an unrelated payment's allocation.
    cash_flow_id: Mapped[int | None] = mapped_column(
        ForeignKey("investment_cash_flows.id", ondelete="SET NULL")
    )
    deposit_id: Mapped[int | None] = mapped_column(
        ForeignKey("deposit_snapshots.id", ondelete="SET NULL")
    )
    income_id: Mapped[int | None] = mapped_column(
        ForeignKey("income_entries.id", ondelete="SET NULL")
    )
    fact_signature: Mapped[str] = mapped_column(String(64))
    source_signature: Mapped[str] = mapped_column(String(64))
    allocations_json: Mapped[str] = mapped_column(Text)
