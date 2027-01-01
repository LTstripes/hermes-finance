import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { ApiClientError, apiRequest } from "../../api/client";
import { dateLabel, displayMetric, periodLabel, unavailable } from "../returns/model";
import { useReturnsInvalidated } from "../returns/useReturnsInvalidated";
import styles from "./StatementCalendar.module.css";

type Period = { start: string; end: string };
type Difference = {
  previous_closing_delta_kopecks: string | null;
  previous_pnl_delta_kopecks: string | null;
  next_closing_delta_kopecks: string | null;
  next_pnl_delta_kopecks: string | null;
  closing_delta_kopecks: string;
  pnl_delta_kopecks: string;
  trades: {
    isin: string;
    quantity: string;
    trade_date: string;
    settlement_date: string;
    market_value_kopecks: string;
    trade_amount_kopecks: string;
    fee_kopecks: string;
  }[];
};
type Preview = Period & {
  token: string;
  rows: (Period & {
    label: string;
    account_id: number;
    documents: number;
    opening_kopecks: string | null;
    closing_kopecks: string | null;
    reason: string | null;
    confirmed: boolean;
    difference: Difference | null;
  })[];
  reason: string | null;
  can_confirm: boolean;
  can_revoke: boolean;
  needs_xml: boolean;
};
const path = "/api/returns/statement-periods/review";
function rub(value: string | null, signed = false) {
  return displayMetric({ ...unavailable, value, unit: "kopecks" }, signed);
}

const advice: Record<string, string> = {
  statement_month_missing: "Нужна выписка за полный месяц.",
  investment_proof_stale: "Повтори сверку актуальных документов за этот месяц.",
  statement_scope_ambiguous: "Проверь связь счёта с выпиской и историю участия на обе даты.",
  cash_movement:
    "Есть движение денег через границу счёта. Для точной TWRR нужны оценки до и после него.",
  in_kind_movement: "Есть перевод бумаг. Проверь обе стороны и стоимость на дату перевода.",
  unclassified_cash: "Уточни назначение денежной операции в выписке.",
  invalid_valuation: "Для расчёта нужна положительная начальная стоимость.",
  missing_cash: "Проверь денежный остаток на обе даты.",
  incomplete_holdings: "Проверь остатки и даты поставки бумаг.",
  incompatible_basis: "Проверь разницу оценок XML и PDF и совпадение остатков на стыке месяцев.",
};

function Delta({ d }: { d: Difference }) {
  return (
    <div>
      {d.trades.map((trade) => (
        <p key={JSON.stringify(trade)}>
          {trade.isin} · {trade.quantity} шт. · сделка {dateLabel(trade.trade_date)} на{" "}
          {rub(trade.trade_amount_kopecks)}, поставка {dateLabel(trade.settlement_date)}. Оценка на
          границе {rub(trade.market_value_kopecks)}, комиссия {rub(trade.fee_kopecks)}.
        </p>
      ))}
      <p>
        {d.trades.length > 0 && "В PDF бумаги учтены до поставки. "}
        Разница XML и PDF
        {d.previous_closing_delta_kopecks != null && (
          <>
            {" "}
            за предыдущий месяц по остатку {rub(d.previous_closing_delta_kopecks, true)}, по
            результату {rub(d.previous_pnl_delta_kopecks, true)}. За этот месяц
          </>
        )}{" "}
        по остатку {rub(d.closing_delta_kopecks, true)}, по результату{" "}
        {rub(d.pnl_delta_kopecks, true)}.
        {d.next_closing_delta_kopecks != null && (
          <>
            {" "}
            За следующий месяц по остатку {rub(d.next_closing_delta_kopecks, true)}, по результату{" "}
            {rub(d.next_pnl_delta_kopecks, true)}.
          </>
        )}
      </p>
    </div>
  );
}

type Decision = {
  action: "confirm" | "revoke";
  token: string;
  continuous_no_crossings: boolean;
  approve_xml: boolean;
};

function Decisions({ data, save }: { data: Preview; save: (choice: Decision) => void }) {
  const [confirmed, setConfirmed] = useState(false);
  const [xml, setXml] = useState(false);
  const [revoke, setRevoke] = useState(false);
  const decide = (action: Decision["action"]) =>
    save({
      action,
      token: data.token,
      continuous_no_crossings: action === "confirm" && confirmed,
      approve_xml: action === "confirm" && xml,
    });
  return (
    <>
      {data.rows.map((row) => (
        <article key={row.account_id + row.end}>
          <strong>{row.label}</strong> · {periodLabel(row)} · выписок за месяц {row.documents}
          {row.reason ? (
            <p>{advice[row.reason] ?? "Сверь деньги, бумаги и оценки на границах периода."}</p>
          ) : (
            <p>
              {rub(row.opening_kopecks)} → {rub(row.closing_kopecks)} ·{" "}
              {row.confirmed ? "Подтверждено" : "Требуется подтверждение"}
            </p>
          )}
          {row.difference && <Delta d={row.difference} />}
        </article>
      ))}
      {data.reason && data.reason !== "incomplete_accounts" && (
        <p>{advice[data.reason] ?? "Проверь совпадение границ и состав счетов за весь период."}</p>
      )}
      <fieldset>
        {data.can_confirm && !revoke && (
          <>
            <label>
              <input
                type="checkbox"
                checked={confirmed}
                onChange={(e) => setConfirmed(e.target.checked)}
              />
              Каждый выбранный счёт участвовал весь период. Пополнений, выводов, подарков и
              переводов денег или бумаг через границу каждого счёта не было.
            </label>
            {data.needs_xml && (
              <label>
                <input type="checkbox" checked={xml} onChange={(e) => setXml(e.target.checked)} />
                Разницу с PDF проверил. Для указанных расхождений выбираю оценки XML по фактической
                поставке.
              </label>
            )}
            <div className={styles.action}>
              <button
                type="button"
                disabled={!confirmed || (data.needs_xml && !xml)}
                onClick={() => decide("confirm")}
              >
                Подтвердить период
              </button>
            </div>
          </>
        )}
        {data.can_revoke && (
          <div className={styles.action}>
            {revoke ? (
              <>
                <small>Отзыв затронет выбранные счета за этот период и их общую точную TWRR.</small>
                <button type="button" onClick={() => decide("revoke")}>
                  Да, отозвать
                </button>
                <button type="button" onClick={() => setRevoke(false)}>
                  Отмена
                </button>
              </>
            ) : (
              <button type="button" onClick={() => setRevoke(true)}>
                Отозвать подтверждение
              </button>
            )}
          </div>
        )}
      </fieldset>
    </>
  );
}

function Check({
  accounts,
  start,
  end,
  calendarReady,
}: Period & { accounts: number[]; calendarReady: boolean }) {
  const cache = useQueryClient();
  const key = ["returns", "statement-review", accounts, start, end];
  const id = accounts.length === 1 ? accounts[0] : null;
  const params = new URLSearchParams({ start, end });
  if (id !== null) params.set("account_id", String(id));
  const query = useQuery({
    queryKey: key,
    queryFn: ({ signal }) => apiRequest<Preview>(`${path}?${params}`, { signal }),
    retry: false,
    refetchOnWindowFocus: false,
  });
  const stale = useReturnsInvalidated(key);
  // A conflict means another reader may already have changed the evidence.
  // A lost response can also mean the write succeeded. Only GETs may be retried.
  const refresh = () => cache.invalidateQueries({ queryKey: ["returns"] });
  const change = useMutation({
    mutationFn: (choice: Decision) =>
      apiRequest(path, {
        method: "POST",
        body: { ...choice, account_id: id, start, end },
      }),
    retry: false,
    onSettled: refresh,
  });
  if (change.isPending) return <small role="status">Повторно сверяем документы…</small>;
  if (change.isError) {
    return (
      <div className={styles.action} role="alert">
        {change.error instanceof ApiClientError && change.error.status === 409
          ? "Не удалось сохранить решение. Данные изменились, сверь подтверждения заново."
          : "Ответ о сохранении не получен. Проверь, сохранилось ли решение."}
        <button
          type="button"
          onClick={() => {
            change.reset();
            void refresh();
          }}
        >
          Проверить заново
        </button>
      </div>
    );
  }
  if (!calendarReady) return null;
  const data = query.data;
  if (query.isFetching)
    return <small role="status">Сверяем каждую выписку и соседние остатки…</small>;
  if (
    stale ||
    query.isError ||
    !data ||
    data.start !== start ||
    data.end !== end ||
    !data.rows?.length ||
    data.rows.some((r) => !accounts.includes(r.account_id)) ||
    accounts.some((id) => !data.rows.some((r) => r.account_id === id))
  ) {
    return (
      <div className={styles.action}>
        <small>Не удалось сверить период. Проверь состав счетов и файл подтверждений.</small>
        <button type="button" onClick={() => void query.refetch()}>
          Повторить сверку
        </button>
      </div>
    );
  }
  return (
    <Decisions key={`${data.token}:${query.dataUpdatedAt}`} data={data} save={change.mutate} />
  );
}

export function StatementReview({
  accounts,
  periods,
  calendarReady = true,
}: {
  accounts: number[];
  periods: (Period & { label: string })[];
  calendarReady?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [from, setFrom] = useState(periods.length - 1);
  const [to, setTo] = useState(periods.length - 1);
  if (!periods[from] || !periods[to]) return null;
  return (
    <details className={styles.review} onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary>Проверить точную TWRR по выпискам</summary>
      {open && (
        <>
          <p>
            Выбери непрерывный период без внешних движений. Проверяем остатки на конец дня перед
            началом периода и в последний день. Решение сохраняется на этом компьютере для выбранных
            счетов и исходных документов. Закрытые месяцы и состав всего капитала останутся
            прежними.
          </p>
          <div className={styles.action}>
            <label>
              С месяца
              <select value={from} onChange={(e) => setFrom(Number(e.target.value))}>
                {periods.map((p, i) => (
                  <option key={p.end} value={i} disabled={i > to}>
                    {p.label}
                  </option>
                ))}
              </select>
            </label>
            <label>
              По месяц
              <select value={to} onChange={(e) => setTo(Number(e.target.value))}>
                {periods.map((p, i) => (
                  <option key={p.end} value={i} disabled={i < from}>
                    {p.label}
                  </option>
                ))}
              </select>
            </label>
          </div>
          <Check
            key={periods[from].start + periods[to].end}
            accounts={accounts}
            start={periods[from].start}
            end={periods[to].end}
            calendarReady={calendarReady}
          />
        </>
      )}
    </details>
  );
}
