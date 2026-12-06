"""Coverage metadata for the known liquid-capital subtotal."""

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True, slots=True)
class PortfolioSourceCoverage:
    status: Literal["complete", "partial", "unavailable"]
    reason_codes: tuple[str, ...] = ()
    missing_account_ids: tuple[int, ...] = ()
    # Separate from the historical account-presence claim above.
    source_account_financial_coverage: dict | None = None

    @property
    def capital_status(self) -> Literal["complete", "partial", "unavailable"]:
        """Usability of a dated capital value, distinct from account presence."""
        if self.status == "unavailable" or "future_dated_valuation" in self.reason_codes:
            return "unavailable"
        if (
            self.source_account_financial_coverage
            and self.source_account_financial_coverage["status"] != "complete"
        ):
            return "partial"
        return self.status

    @property
    def capital_reason_codes(self) -> tuple[str, ...]:
        source_reasons = (self.source_account_financial_coverage or {}).get("reason_codes", ())
        return tuple(sorted(set(self.reason_codes) | set(source_reasons)))

    @property
    def capital_warning(self) -> str | None:
        if "future_dated_valuation" in self.reason_codes:
            return "Часть позиций оценена после даты снимка. Капитал на эту дату неизвестен."
        if self.status == "unavailable":
            return "За этот месяц нет снимков капитала."
        if self.capital_status == "partial":
            return "Известна только часть капитала за этот месяц."
        return None
