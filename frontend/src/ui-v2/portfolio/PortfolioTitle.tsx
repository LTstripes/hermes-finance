import { useLocation, useNavigate } from "react-router";
import type { ReportingMonth } from "../../api/types";
import { formatDate, formatMonth } from "../../lib/format";
import sheet from "../ReportSheet.module.css";
import styles from "./Portfolio.module.css";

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
    <div className={sheet.titleRow}>
      <h1>Портфель</h1>
      {month && (
        <label className={styles.month} data-testid="v2-report-context">
          <span className={sheet.visuallyHidden}>Закрытый отчёт</span>
          <select
            aria-label="Отчётный месяц"
            value={month.id}
            onChange={(event) => {
              const next = new URLSearchParams(location.search);
              if (location.pathname === "/v2/returns") next.set("view", "results");
              next.set("month", event.target.value);
              for (const name of [
                "instrument",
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
            {months
              .filter((m) => m.status === "closed")
              .map((m) => (
                <option key={m.id} value={m.id}>
                  {formatMonth(m.year, m.month)}
                </option>
              ))}
          </select>
          <span title={`Снимок ${formatDate(month.snapshot_date)}`}>Закрыт</span>
        </label>
      )}
    </div>
  );
}
