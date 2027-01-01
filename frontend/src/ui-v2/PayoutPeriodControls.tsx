import { useLocation, useNavigate, useSearchParams } from "react-router";
import type { CashFlowLadder } from "../api/types";
import { formatDate } from "../lib/format";
import { moneyText } from "./valueFormat";
import { wholeMoneyText } from "./wholeMoney";
import { eventLabel } from "./uiV2Copy";
import { type PayoutSelection, lastDay, periodInfo, yearEvents } from "./payoutPeriod";
import { Segmented } from "./SelectionIndicator";
import { ForecastCoverage } from "./ForecastCoverage";
import styles from "./UiV2Income.module.css";

export function PayoutPeriodControls({
  selection,
  income = false,
  disabled,
}: {
  selection: PayoutSelection;
  income?: boolean;
  disabled?: boolean;
}) {
  const [params] = useSearchParams();
  const location = useLocation();
  const navigate = useNavigate();
  function change(key: string, value: string) {
    const query = new URLSearchParams(params);
    query.set(key, value);
    navigate(
      { search: query.toString(), hash: location.hash },
      { replace: true, preventScrollReset: true },
    );
  }
  return (
    <div className={styles.periodControls}>
      <Segmented aria-label="Начало прогноза" disabled={disabled}>
        <button
          type="button"
          aria-pressed={!selection.report}
          onClick={() => change("payoutStart", "today")}
        >
          От сегодня
        </button>
        <button
          type="button"
          aria-pressed={selection.report}
          onClick={() => change("payoutStart", "report")}
        >
          От даты отчёта
        </button>
      </Segmented>
      <Segmented
        aria-label={income ? "Окно ожидаемых выплат" : "Горизонт выплат"}
        aria-controls={income ? "income-ladder-content" : undefined}
        disabled={disabled}
      >
        {[14, 30, 12].map((value) => (
          <button
            aria-pressed={selection.range === value}
            key={value}
            onClick={() => change("payoutRange", String(value))}
            type="button"
          >
            {value === 12 ? "12 месяцев" : `${value} дней`}
          </button>
        ))}
      </Segmented>
    </div>
  );
}

export function PayoutDates({
  selection,
  ladder,
}: {
  selection: PayoutSelection;
  ladder: CashFlowLadder;
}) {
  const { from, last, outside, unresolved } = periodInfo(ladder, selection.range);
  const period = ladder.period;
  return (
    <div className={styles.dates}>
      {last && (
        <strong>
          {formatDate(from)} — {formatDate(last)} включительно
        </strong>
      )}
      <span>
        {selection.historical ? "План из отчёта" : "Снимок"} на {formatDate(ladder.as_of_date)}
        {selection.version !== "v1" && ` · версия «${selection.version}»`}
        {!selection.historical &&
          period &&
          (period.last_checked_at
            ? ` · Последняя проверка Т-Инвест ${formatDate(period.last_checked_at)}`
            : " · Дата проверки Т-Инвест неизвестна")}
      </span>
      {selection.report && !selection.historical && (
        <span>В текущий прогноз входят события после даты закрытия.</span>
      )}
      {outside && period && (
        <span>
          {from >= period.source_to_date
            ? `Срок прогноза по снимку истёк ${formatDate(lastDay(period.source_to_date))}. Актуальные выплаты неизвестны.`
            : `Горизонт источника до ${formatDate(lastDay(period.source_to_date))} включительно. Дальше видны только сохранённые выплаты.`}
        </span>
      )}
      {unresolved && <span>Часть выплат требует сверки с поступлениями.</span>}
      {selection.range === 12 && ladder.forecast && <ForecastCoverage data={ladder.forecast} />}
    </div>
  );
}

export function EarlierPayments({ ladder, today }: { ladder: CashFlowLadder; today: string }) {
  if (!ladder.period) return null;
  const earlier = [...ladder.period.earlier_items, ...yearEvents(ladder)].filter(
    (item) => item.expected_date < today,
  );
  const unresolved = [
    ...(ladder.period.earlier_unresolved_dates ?? []),
    ...(ladder.period.unresolved_dates ?? []),
  ].filter((day) => day < today);
  if (!earlier.length && !unresolved.length) return null;
  return (
    <>
      {!!unresolved.length && (
        <p className={styles.earlier}>
          Прошлые выплаты требуют сверки с поступлениями за{" "}
          {unresolved.map((day) => formatDate(day)).join(", ")}. Спорные суммы в прогноз не входят.
        </p>
      )}
      {!!earlier.length && (
        <details className={styles.earlier}>
          <summary>Дата прошла, поступление не подтверждено · {earlier.length}</summary>
          <p>Даты и суммы из прогноза. Фактические зачисления проверяются по выпискам.</p>
          <ul className={styles.timeline}>
            {earlier.map((item) => (
              <li className={styles.line} key={`${item.source_kind}-${item.source_id}`}>
                <div>
                  {formatDate(item.expected_date)} ·{" "}
                  {item.short_name ?? item.instrument_name ?? item.account_name}
                  <small>
                    {eventLabel(item.component)} · {item.account_name}
                  </small>
                </div>
                <span title={moneyText(item.expected_net_amount)}>
                  {item.is_approximate && "≈ "}
                  {wholeMoneyText(item.expected_net_amount)}
                </span>
              </li>
            ))}
          </ul>
        </details>
      )}
    </>
  );
}
