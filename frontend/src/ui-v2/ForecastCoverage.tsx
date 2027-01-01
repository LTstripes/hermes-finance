import type { AnnualForecast, ForecastStatus } from "../api/types";
import { formatDate, formatMoney, formatPercent } from "../lib/format";
import styles from "./UiV2Income.module.css";

const statusText: Record<ForecastStatus, string> = {
  complete: "График покрывает весь период",
  confirmed_empty: "Подтверждено отсутствие выплат по бумагам",
  partial: "График неполный · показана известная часть",
  unknown_rate: "Будущая ставка купона неизвестна",
  unavailable: "Расписание выплат по бумагам недоступно",
};

export function ForecastCoverage({ data }: { data: AnnualForecast }) {
  const { deposits, positions, status, last_known_payment: last, totals } = data;
  const complete = positions.filter((row) =>
    ["complete", "confirmed_empty"].includes(row.status),
  ).length;
  return (
    <>
      <span>
        <strong>{statusText[status]}</strong>
        {!!positions.length && ` · полный график у ${complete} из ${positions.length} позиций`}
        {last && ` · последняя известная выплата ${formatDate(last)}`}
      </span>
      {totals.dated_income != null && status !== "confirmed_empty" && (
        <span>
          Подтверждено по плану · {formatMoney(totals.confirmed_income)} · оценка по датам ·{" "}
          {formatMoney(totals.estimated_income)}
        </span>
      )}
      {totals.deposit_estimate != null && totals.income != null && (
        <span>Прогноз дохода с процентами · ≈ {formatMoney(totals.income)}</span>
      )}
      {!!(positions.length || deposits.length) && (
        <details className={styles.earlier}>
          <summary>Что вошло в прогноз</summary>
          {positions.map((row) => (
            <p key={`${row.account_id}-${row.instrument_id}`}>
              {row.instrument_name} · {row.account_name} · {statusText[row.status]}
              {row.last_known_payment && ` · до ${formatDate(row.last_known_payment)}`}
            </p>
          ))}
          {deposits.map((row) => (
            <p key={row.deposit_id}>
              {row.kind === "deposit" ? "Вклад" : "Накопительный счёт"} · {row.name} ·{" "}
              {row.account_name} ·{" "}
              {row.included
                ? `≈ ${formatMoney(row.amount)} при ставке ${formatPercent(
                    String(row.rate_bps)
                      .padStart(3, "0")
                      .replace(/(\d{2})$/, ".$1"),
                    { digits: 2 },
                  )}`
                : row.state === "multiple"
                  ? "Не учтён · несколько остатков на одном счёте"
                  : ["redeemed", "check_rollover"].includes(row.state) ||
                      (row.end_date && row.end_date < data.from_date)
                    ? "Не учтён · договор завершён"
                    : data.from_date && totals.dated_income != null
                      ? "Проценты учтены по датам"
                      : "Оценка недоступна"}
              {row.end_date
                ? ` · условия до ${formatDate(row.end_date)} включительно`
                : " · срок не указан"}
            </p>
          ))}
          {deposits.some((row) => row.assumed_constant_rate) && (
            <p>
              Для оценки сохраняем ставку и остаток на дату снимка. Продление договора не
              предполагается.
            </p>
          )}
        </details>
      )}
    </>
  );
}
