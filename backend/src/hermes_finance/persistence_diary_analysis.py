"""Optional local annotations. No backfill of historical facts."""

from datetime import date

from sqlalchemy import BigInteger, CheckConstraint, Date, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from hermes_finance.persistence import Base


class PropertyBalanceSource(Base):
    __tablename__ = "property_balance_sources"
    property_id: Mapped[int] = mapped_column(
        ForeignKey("property_snapshots.id", ondelete="CASCADE"), primary_key=True
    )
    origin: Mapped[str] = mapped_column(String(12))
    observed_on: Mapped[date | None] = mapped_column(Date)
    balance_kopecks: Mapped[int] = mapped_column(BigInteger)
    __table_args__ = (
        CheckConstraint("origin IN ('confirmed','carried') AND balance_kopecks >= 0"),
    )


class DiaryMark(Base):
    __tablename__ = "diary_analysis_marks"
    receipt: Mapped[str] = mapped_column(String(64), primary_key=True)
    operation_id: Mapped[int | None] = mapped_column(
        ForeignKey("spending_operations.id", ondelete="CASCADE")
    )
    entry_id: Mapped[int | None] = mapped_column(
        ForeignKey("expense_entries.id", ondelete="CASCADE")
    )
    cadence: Mapped[str | None] = mapped_column(String(20))
    category: Mapped[str | None] = mapped_column(String(128))
    expense_type: Mapped[str | None] = mapped_column(String(16))
    payment_part: Mapped[bool | None] = mapped_column()
    payment_receipt: Mapped[str | None] = mapped_column(String(64))
    mortgage: Mapped[str | None] = mapped_column(String(20))
    event: Mapped[str | None] = mapped_column(String(80))
    group_name: Mapped[str | None] = mapped_column(String(64))
    refund_of: Mapped[str | None] = mapped_column(String(64))
    __table_args__ = (CheckConstraint("(operation_id IS NULL) <> (entry_id IS NULL)"),)


class DiaryExportLabel(Base):
    __tablename__ = "diary_export_labels"
    alias: Mapped[str] = mapped_column(String(64), primary_key=True)
    label: Mapped[str] = mapped_column(String(64))


class DiaryGroup(Base):
    __tablename__ = "diary_analysis_groups"
    alias: Mapped[str] = mapped_column(String(64), primary_key=True)
    group_name: Mapped[str] = mapped_column(String(64))


class DiaryPreferences(Base):
    __tablename__ = "diary_analysis_preferences"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    threshold_kopecks: Mapped[int] = mapped_column(BigInteger)
    __table_args__ = (CheckConstraint("id = 1 AND threshold_kopecks > 0"),)
