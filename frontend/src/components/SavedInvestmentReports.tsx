import { reasonCopy } from "../lib/reasonCopy";
import { useQuery } from "@tanstack/react-query";
import { formatApiError } from "../api/client";
import { getInvestmentReports } from "../api/sourceReportPreview";
import { SourceReportResults } from "./SourceReportResults";

export function SavedInvestmentReports({
  account,
  period,
  monthAccounts,
}: {
  account?: string;
  period?: string;
  monthAccounts?: ReadonlyMap<string, string>;
}) {
  const query = useQuery({
    queryKey: ["source-returns", "investment-reports", account],
    queryFn: ({ signal }) => getInvestmentReports(account, signal),
  });
  if (query.isPending || query.isFetching) return <p>Проверяем сохранённые сверки…</p>;
  if (query.isError) return <p aria-live="polite">{formatApiError(query.error)}</p>;
  if (monthAccounts) {
    const reports = query.data.reports.filter(
      (report) =>
        period && report.covered_from.startsWith(period) && report.covered_to.startsWith(period),
    );
    const accounts = new Map(monthAccounts);
    for (const report of reports) {
      if (!accounts.has(report.source_account))
        accounts.set(report.source_account, report.source_account);
    }
    if (!accounts.size) return null;
    return (
      <>
        <ul>
          {[...accounts].map(([key, name]) => {
            const report =
              reports.find((item) => item.source_account === key && item.status === "current") ??
              reports.find((item) => item.source_account === key);
            return (
              <li key={key}>
                {name} ·{" "}
                {report?.status === "current" && report.interval?.period_kind === "monthly"
                  ? "Сверка сохранена"
                  : report?.status === "stale"
                    ? "Нужно сверить заново"
                    : "Сверка не загружена"}
              </li>
            );
          })}
        </ul>
        {!!reports.length && (
          <details>
            <summary>Подробности сохранённых сверок</summary>
            {reports.map((report) => (
              <div key={report.proof_id}>
                {report.status === "current" && report.interval ? (
                  <SourceReportResults
                    result={{
                      source_accounts: [report.source_account],
                      pdf_period: report.pdf_period,
                      pdf_payout_rows: report.pdf_payout_rows,
                      comparison: [],
                      intervals: [report.interval],
                    }}
                  />
                ) : (
                  <p>
                    {accounts.get(report.source_account)} ·{" "}
                    {report.reason_codes.map((code) => reasonCopy(code).message).join(". ")}
                  </p>
                )}
              </div>
            ))}
          </details>
        )}
      </>
    );
  }
  return (
    <>
      {query.data.reports
        .filter(
          (p) =>
            !period || (p.interval?.period_kind === "monthly" && p.covered_to.startsWith(period)),
        )
        .map((proof) => (
          <details key={proof.proof_id}>
            <summary>
              Сохранённая сверка XML и PDF: {proof.source_account}, {proof.covered_from} —{" "}
              {proof.covered_to}
            </summary>
            {proof.status !== "current" || !proof.interval ? (
              <p>
                Свидетельство устарело:{" "}
                {proof.reason_codes.map((code) => reasonCopy(code).message).join("; ")}. Числа
                скрыты; нужна новая проверка оригиналов.
              </p>
            ) : (
              <SourceReportResults
                result={{
                  source_accounts: [proof.source_account],
                  pdf_period: proof.pdf_period,
                  pdf_payout_rows: proof.pdf_payout_rows,
                  comparison: [],
                  intervals: [proof.interval],
                }}
              />
            )}
            {!!proof.reason_codes.length && (
              <details>
                <summary>Подробности</summary>
                <code>{proof.reason_codes.join(", ")}</code>
              </details>
            )}
            <p>Предварительный расчёт по источникам, без финансового Apply и изменения CLOSED.</p>
          </details>
        ))}
    </>
  );
}
