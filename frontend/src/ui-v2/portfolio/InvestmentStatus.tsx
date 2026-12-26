import type { InvestmentAmount } from "../../api/investmentResults";
import { reasonCopy, UNAVAILABLE_REASON } from "../../lib/reasonCopy";
import { DataStatus } from "../DataStatus";

export function InvestmentStatus({ amounts }: { amounts: InvestmentAmount[] }) {
  const reasons = new Set(
    amounts
      .filter((a) => a.estimate || a.coverage === "partial" || a.coverage === "unavailable")
      .flatMap((a) => a.reason_codes)
      .map((code) => reasonCopy(code, { surface: "returns" }).message),
  );
  return (
    <DataStatus
      marked
      partial={amounts.some((a) => a.coverage === "partial")}
      estimate={amounts.some((a) => a.estimate)}
      unavailable={amounts.some((a) => a.coverage === "unavailable")}
    >
      {[...reasons].map((reason) => (
        <p key={reason}>
          {reason === UNAVAILABLE_REASON ? "Для части позиций не хватает подтверждений." : reason}
        </p>
      ))}
    </DataStatus>
  );
}
