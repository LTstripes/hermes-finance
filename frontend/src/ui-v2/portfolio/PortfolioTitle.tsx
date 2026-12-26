import { useLocation, useNavigate } from "react-router";
import type { ReportingMonth } from "../../api/types";
import { formatDate } from "../../lib/format";
import { ReportHeader, ReportMonthOptions, ReportMonthSelect } from "../ReportMonthSelect";

/** An explicit report is never silently replaced with a newer one. */
export function selectedReport(months: ReportingMonth[], params: URLSearchParams) {
  const values = params.getAll("month");
  if (!values.length) return months.find((m) => m.status === "closed") ?? null;
  if (values.length !== 1) return null;
  return months.find((m) => m.status === "closed" && String(m.id) === values[0]) ?? null;
}

export function PortfolioTitle({
  month,
  months,
}: {
  month: ReportingMonth | null;
  months: ReportingMonth[];
}) {
  const location = useLocation();
  const navigate = useNavigate();
  return (
    <ReportHeader title="Портфель">
      {month && (
        <ReportMonthSelect
          data-testid="v2-report-context"
          title={`Снимок ${formatDate(month.snapshot_date)}`}
          value={month.id}
          onChange={(event) => {
            const next = new URLSearchParams(location.search);
            if (location.pathname === "/v2/returns") next.set("view", "results");
            next.set("month", event.target.value);
            for (const name of [
              "instrument",
              "page",
              "holding_kind",
              "holding_label",
              "holding_value",
              "open",
              "more",
            ])
              next.delete(name);
            navigate({ search: next.toString(), hash: location.hash });
          }}
        >
          <ReportMonthOptions months={months.filter((m) => m.status === "closed")} />
        </ReportMonthSelect>
      )}
    </ReportHeader>
  );
}
