import { formatQuantity } from "../../lib/format";
import { money } from "../SourceInstrumentDetail";
import {
  executionCheckNote,
  type HoldingReconciliation,
  type InstrumentCard,
  type IsinSummary,
} from "./cards";
import styles from "./InstrumentCard.module.css";
import { dateLabel, isPartialResult } from "./model";

const reason = (codes: string[]) => {
  if (codes.includes("instrument_currency_or_type_conflict"))
    return "валюта или тип бумаги расходятся с данными для расчёта";
  if (codes.includes("instrument_account_periods_differ")) return "периоды не совпадают";
  if (codes.includes("valuation_dates_differ")) return "нет оценки на общую дату";
  if (codes.includes("future_dated_price")) return "цена получена позже даты оценки";
  if (codes.includes("booked_income_incomplete")) return "выплаты сверены не полностью";
  if (codes.includes("accepted_execution_missing_from_source")) return "нет в выписке для расчёта";
  if (codes.includes("accepted_execution_conflict")) return "данные исполнения расходятся";
  if (codes.includes("source_execution_not_accepted"))
    return "в выписке есть неподтверждённые исполнения";
  if (codes.includes("execution_not_current")) return "изменилось подтверждение исполнения";
  if (codes.includes("position_closure_unconfirmed"))
    return "полное закрытие позиции не подтверждено";
  if (codes.includes("closing_position_snapshot_missing")) return "нет остатка на дату оценки";
  if (codes.includes("cross_boundary_settlement"))
    return "оплата и поставка попали в разные периоды";
  if (codes.includes("accepted_execution_pending_unconfirmed"))
    return "плановая дата прошла, подтверждения расчётов нет";
  if (codes.includes("settlement_date_unknown")) return "не подтверждена дата оплаты или поставки";
  if (codes.includes("execution_commission_basis_unknown"))
    return "не удалось установить, входит ли комиссия в сумму сделки";
  if (codes.includes("trade_nkd_basis_unknown"))
    return "не удалось установить, входит ли НКД в сумму сделки";
  if (codes.includes("settlement_outside_return_period")) return "расчёты вышли за пределы истории";
  if (codes.includes("snapshot_return_quantity_conflict"))
    return "разные остатки в снимке и выписке";
  if (codes.includes("in_kind_value_unverified"))
    return "есть перенос бумаг без подтверждённой стоимости";
  if (codes.includes("return_endpoint_unavailable")) return "нет выписки на дату снимка";
  if (codes.includes("source_trade_unavailable")) return "источник не подтверждает условия сделки";
  if (codes.includes("account_return_missing")) return "у счёта нет истории доходности";
  if (codes.includes("account_or_source_unavailable")) return "нет подтверждённой выписки счёта";
  if (codes.includes("instrument_mapping_unconfirmed")) return "бумага не сопоставлена";
  if (codes.includes("incomplete_source_coverage")) return "в истории выписок есть пропуски";
  if (codes.some((code) => code.includes("mapping"))) return "связь со счётом не подтверждена";
  if (codes.includes("clean_valuation_incomplete")) return "не хватает оценки";
  if (codes.includes("clean_trades_incomplete")) return "подтверждены не все сделки";
  return "не хватает подтверждений";
};

const payoutKeys = ["payouts", "coupons", "dividends"] as const;
type PayoutKey = (typeof payoutKeys)[number];

function figure(value: string | null, complete: boolean, estimated = false) {
  const suffix =
    value === null ? "" : !complete ? " · известная часть" : estimated ? " · оценка" : "";
  return { value, complete, text: `${money(value)}${suffix}` };
}

function knownAmount(part: IsinSummary["payouts"]) {
  return figure(part.value ?? part.known_kopecks, part.value !== null);
}

function payments(amount: (key: PayoutKey) => ReturnType<typeof figure>) {
  const total = amount("payouts");
  const parts = [
    { label: "Купоны", ...amount("coupons") },
    { label: "Дивиденды", ...amount("dividends") },
  ];
  if (total.value === null && parts.every((part) => part.value === null)) return total.text;
  // Omit only a repeated display amount, including its partial or estimate label.
  if (parts[0].value == null || parts[0].value === "0") parts.reverse();
  const lines = parts.map((part) => `${part.label} ${part.text}`);
  if (
    total.value === null ||
    total.text !== parts[0].text ||
    (parts[1].value != null && parts[1].value !== "0")
  )
    lines.unshift(total.text);
  return (
    <>
      {lines[0]}
      {lines.slice(1).map((line) => (
        <small key={line} className={styles.excluded}>
          {line}
        </small>
      ))}
    </>
  );
}

// The card totals come from statements. The ISIN summary may also cover snapshot-only accounts.
function statementFigures(card: InstrumentCard, summary: IsinSummary) {
  const refs = new Set(summary.account_refs);
  if (
    refs.size !== summary.account_refs.length ||
    refs.size !== card.accounts.length ||
    new Set(card.accounts.map((account) => account.ai_account_ref)).size !== refs.size ||
    !card.accounts.every(
      (account) =>
        account.included &&
        account.ai_account_ref &&
        refs.has(account.ai_account_ref) &&
        account.clean?.opening_date === summary.period_start &&
        account.clean?.closing_date === summary.period_end,
    )
  )
    return null;

  const statement = (key: PayoutKey | "pnl") => {
    const metric = card.summary[key];
    const rows = card.accounts.map((account) => account.clean?.[key]);
    // A missing valuation marks every card total with clean_partial_result.
    // Independently confirmed payments can still cover every selected account.
    const complete =
      metric.value !== null &&
      (key === "pnl"
        ? !isPartialResult(metric)
        : !metric.reason_codes.includes("selected_components_incomplete")) &&
      rows.every(
        (row) => row?.value != null && (row.status === "supported" || row.status === "provisional"),
      );
    return figure(
      metric.value,
      complete,
      rows.some((row) => row?.status === "provisional"),
    );
  };
  return {
    payouts: statement("payouts"),
    coupons: statement("coupons"),
    dividends: statement("dividends"),
    pnl: statement("pnl"),
  };
}

export function IsinOverview({ card }: { card: InstrumentCard }) {
  const summary = card.isin_summary;
  if (!summary || summary.account_refs.length < 2) return null;
  const title = (ref: string) => {
    const account = card.accounts.find((row) => row.ai_account_ref === ref);
    return account?.account_link?.label ?? account?.label ?? "Счёт без истории сделок";
  };
  const statements = statementFigures(card, summary);
  const included =
    statements?.pnl.complete &&
    statements.payouts.complete &&
    statements.pnl.value === summary.total_result.value &&
    !summary.total_result.exclusions.length;
  const samePayments =
    statements &&
    payoutKeys.every(
      (key) =>
        statements[key].complete &&
        statements[key].value === summary[key].value &&
        !summary[key].exclusions.length,
    );
  const gaps = (parts: IsinSummary["payouts"][]) =>
    [
      ...new Set(
        parts.flatMap((part) =>
          part.exclusions.map((gap) => `${title(gap.account_ref)} — ${reason(gap.reason_codes)}`),
        ),
      ),
    ].map((message) => (
      <small key={message} className={styles.excluded}>
        {message}
      </small>
    ));
  return (
    <details className={styles.details}>
      <summary>Итого по всем счетам</summary>
      <p>
        {card.isin} · {summary.account_refs.map(title).join(", ")}
      </p>
      <p>
        {summary.valuation_date
          ? `Оценка на ${dateLabel(summary.valuation_date)}`
          : "Нет общей даты оценки"}
        {" · "}
        {summary.period_start && summary.period_end
          ? `Период ${dateLabel(summary.period_start)} – ${dateLabel(summary.period_end)}`
          : "Периоды по счетам различаются"}
      </p>
      <dl className={styles.check}>
        <div>
          <dt>Стоимость</dt>
          <dd>
            {knownAmount(summary.current_value).text}
            {gaps([summary.current_value])}
          </dd>
        </div>
        <div>
          <dt>{included ? "Результат с выплатами" : "Результат"}</dt>
          <dd>
            {included ? statements.pnl.text : knownAmount(summary.total_result).text}
            {gaps([summary.total_result])}
          </dd>
        </div>
        {statements && (
          <div>
            <dt>Выплаты по выпискам</dt>
            <dd>{payments((key) => statements[key])}</dd>
          </div>
        )}
        {!samePayments && (
          <div>
            <dt>Подтверждено в журнале</dt>
            <dd>
              {payments((key) => knownAmount(summary[key]))}
              {gaps(payoutKeys.map((key) => summary[key]))}
            </dd>
          </div>
        )}
      </dl>
      <p>
        {included
          ? "Выплаты по выпискам уже входят в результат за весь период."
          : statements
            ? "Не удалось подтвердить, какие выплаты вошли в результат."
            : "Не удалось сопоставить выплаты по выпискам с результатом по счетам и датам."}{" "}
        {samePayments
          ? "Суммы в журнале совпадают."
          : "Для сверки показаны зачисления из журнала после удержаний."}
      </p>
    </details>
  );
}

function executionLabel(
  row: HoldingReconciliation["executions"][number],
  data: HoldingReconciliation,
) {
  if (row.reason_codes.includes("execution_retracted")) return "Подтверждение отозвано";
  if (row.reason_codes.includes("cross_boundary_settlement"))
    return "Оплата и поставка в разных периодах";
  if (row.return_status === "pending")
    return row.reason_codes.some((code) => code !== "awaiting_settlement")
      ? `Ожидает расчётов — ${reason(row.reason_codes)}`
      : "Ожидает расчётов, в остаток и результат не входит";
  if (row.return_status === "outside_period") return "Расчёты за пределами периода";
  if (row.return_status === "unavailable") return `Не учтено — ${reason(row.reason_codes)}`;
  if (row.delivery_date && row.delivery_date > data.snapshot_date) return "Поставка после снимка";
  if (row.delivery_date && row.delivery_date > data.period_end)
    return "Поставка в следующем периоде";
  if (row.side === "buy" && row.remaining_quantity === null)
    return "Учтено в сумме, остаток лота неизвестен";
  return "Учтено";
}

export function ExecutionCheck({ account }: { account: InstrumentCard["accounts"][number] }) {
  const data = account.reconciliation;
  if (!data) return null;
  const lateSnapshot = data.snapshot_date > data.period_end;
  const check = executionCheckNote(data.reason_codes);
  return (
    <section className={styles.accountCheck}>
      <h3>Сверка остатка · {account.account_link?.label ?? account.label}</h3>
      <p>
        {dateLabel(data.period_start)} –{" "}
        {dateLabel(lateSnapshot ? data.period_end : data.snapshot_date)}
        {data.history_start &&
          data.history_end &&
          ` · Выписки с ${dateLabel(data.history_start)} по ${dateLabel(data.history_end)}`}
        {data.last_purchase_date &&
          ` · Последняя учтённая покупка ${dateLabel(data.last_purchase_date)}`}
      </p>
      <dl className={styles.check}>
        {(
          [
            ["В начале", data.opening_quantity],
            ["Покупки", data.purchases_quantity],
            ["Продажи", data.sales_quantity],
            ["Прочие изменения", data.non_trade_change],
            ["По операциям", data.expected_quantity],
            [data.closing_basis === "snapshot" ? "По снимку" : "В конце", data.closing_quantity],
          ] as const
        ).map(([label, value]) => (
          <div key={label}>
            <dt>{label}</dt>
            <dd>{value == null ? "—" : `${formatQuantity(value)} шт.`}</dd>
          </div>
        ))}
      </dl>
      {(check || data.quantity_matches !== true) && (
        <p className={styles.caveat}>
          {check ??
            (data.quantity_matches === false
              ? "Остаток по принятым операциям расходится с оценкой на конец периода."
              : "Для сверки количества не хватает данных.")}
        </p>
      )}
      {!check &&
        data.reason_codes.some((code) =>
          [
            "incomplete_source_coverage",
            "snapshot_return_quantity_conflict",
            "in_kind_value_unverified",
            "return_endpoint_unavailable",
            "instrument_currency_or_type_conflict",
            "position_closure_unconfirmed",
          ].includes(code),
        ) && <p className={styles.caveat}>Ограничение расчёта — {reason(data.reason_codes)}.</p>}
      <p>
        Стоимость по снимку{lateSnapshot && ` на ${dateLabel(data.snapshot_date)}`} —{" "}
        {money(data.recorded_value_kopecks)}. Для расчёта доходности
        {data.return_value_date && ` на ${dateLabel(data.return_value_date)}`} —{" "}
        {money(data.return_value_kopecks)}.
        {data.closing_basis === "proved_closed" &&
          " На конец периода выписка подтверждает нулевой остаток."}
      </p>
      {data.executions.length > 0 && (
        <div className={styles.scroll}>
          <table className={styles.table} aria-label="Учёт исполнений в доходности">
            <thead>
              <tr>
                <th scope="col">Исполнение</th>
                <th scope="col">Количество</th>
                <th scope="col">Расчёты</th>
                <th scope="col">Поставка</th>
                <th scope="col">
                  Остаток покупки{data.history_end && ` на ${dateLabel(data.history_end)}`}
                </th>
                <th scope="col">В доходности</th>
              </tr>
            </thead>
            <tbody>
              {data.executions.map((row) => (
                <tr key={row.execution_ref}>
                  <th scope="row">
                    №{row.execution_ref.replace("execution-", "")} · {dateLabel(row.execution_date)}{" "}
                    · {row.side === "buy" ? "Покупка" : "Продажа"}
                  </th>
                  <td>{formatQuantity(row.quantity)}</td>
                  <td>{row.settlement_date ? dateLabel(row.settlement_date) : "—"}</td>
                  <td>{row.delivery_date ? dateLabel(row.delivery_date) : "—"}</td>
                  <td>
                    {row.remaining_quantity === null ? "—" : formatQuantity(row.remaining_quantity)}
                  </td>
                  <td>{executionLabel(row, data)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
