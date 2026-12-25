import { useEffect, useState } from "react";
import { subscribeApiWrites } from "../api/client";
import { getMonthPayoutReview, type MonthPayoutReview, type MonthPayoutRow } from "../api/payouts";
import type { ReportingMonth } from "../api/types";
import { Button } from "../components/ui";
import { formatDate, formatMoney, formatQuantity } from "../lib/format";
import styles from "./MonthPayoutCheck.module.css";

const groups: Record<MonthPayoutRow["status"], string> = {
  review: "Стоит проверить",
  waiting: "Ждём зачисления",
  unknown: "Неполные данные",
  credit_matched: "Сумма зачисления совпала",
  adjusted: "Сошлось после пересчёта",
  matched: "Сошлось по плану",
};
const kinds = { coupon: "Купон", dividend: "Дивиденды", redemption: "Возврат номинала" };
const bases = { gross: "до налога", net: "после налога", announced: "объявленная сумма" };

function PayoutRow({ row }: { row: MonthPayoutRow }) {
  const creditOnly = row.status === "credit_matched";
  const separateNet =
    !creditOnly && row.net_received?.amount !== row.actual?.amount ? row.net_received : null;
  return (
    <li className={styles.row}>
      <div>
        <strong>{row.instrument_name}</strong> · {row.account_name}
        <div className={styles.meta}>
          {kinds[row.kind]}
          {row.expected_date && ` · ${formatDate(row.expected_date)}`}
          {row.isin && ` · ${row.isin}`}
        </div>
      </div>
      <dl>
        <div>
          <dt>План</dt>
          <dd>{formatMoney(row.planned?.amount)}</dd>
        </div>
        <div>
          <dt>Ожидаем</dt>
          <dd>{formatMoney(row.expected?.amount)}</dd>
        </div>
        <div>
          <dt>{creditOnly ? "Зачислено" : "Факт"}</dt>
          <dd>{formatMoney(creditOnly ? row.net_received?.amount : row.actual?.amount)}</dd>
        </div>
      </dl>
      <div className={styles.info}>
        <span>
          {creditOnly && row.basis === "gross" ? "План и расчёт до налога" : bases[row.basis]}
        </span>
        {row.planned_quantity != null && (
          <span>в плане {formatQuantity(row.planned_quantity)} шт.</span>
        )}
        {row.record_date && (
          <span>
            право на {formatDate(row.record_date)} ·{" "}
            {formatQuantity(row.eligible_quantity, { empty: "количество неизвестно" })}
            {row.eligible_quantity != null && " шт."}
          </span>
        )}
      </div>
      {separateNet && (
        <div>
          Зачислено после налога {formatMoney(separateNet.amount)}.
          {!row.actual && " Суммы напрямую не сравниваем."}
        </div>
      )}
      {row.explanation && <div>{row.explanation}</div>}
      {row.action && <strong>{row.action}</strong>}
    </li>
  );
}

function Results({ data }: { data: MonthPayoutReview }) {
  return (
    <>
      {data.forecast_as_of && (
        <div className={styles.meta}>Исходный прогноз на {formatDate(data.forecast_as_of)}</div>
      )}
      {data.note && <div>{data.note}</div>}
      {!data.note && !data.rows.length && <div>За этот месяц пока нечего сверять.</div>}
      {Object.entries(groups).map(([status, title]) => {
        const rows = data.rows.filter((row) => row.status === status);
        if (!rows.length) return null;
        return (
          <details className={styles.group} key={status} open={status === "review"}>
            <summary>
              {title} · {rows.length}
            </summary>
            <ul>
              {rows.map((row) => (
                <PayoutRow key={row.row_id} row={row} />
              ))}
            </ul>
          </details>
        );
      })}
    </>
  );
}

export function MonthPayoutCheck({ month }: { month: ReportingMonth }) {
  const [request, setRequest] = useState<Pick<ReportingMonth, "id" | "snapshot_date"> | null>(null);
  const [result, setResult] = useState<MonthPayoutReview | "error" | null>(null);

  function refresh() {
    setResult(null);
    setRequest({ id: month.id, snapshot_date: month.snapshot_date });
  }

  useEffect(() => {
    if (!request) return;
    const controller = new AbortController();
    const { signal } = controller;
    const unsubscribe = subscribeApiWrites(() => {
      controller.abort();
      setResult(null);
      setRequest((current) => current && { ...current });
    });
    getMonthPayoutReview(request.id, signal).then(
      (data) => {
        if (signal.aborted) return;
        const valid =
          data?.month_id === request.id &&
          data.snapshot_date === request.snapshot_date &&
          Array.isArray(data.rows) &&
          data.rows.every((row) => row && Object.hasOwn(groups, row.status));
        setResult(valid ? data : "error");
      },
      () => {
        if (!signal.aborted) setResult("error");
      },
    );
    return () => {
      unsubscribe();
      controller.abort();
    };
  }, [request]);

  return (
    <details
      className={styles.check}
      onToggle={(event) => {
        if (event.target !== event.currentTarget) return;
        if (event.currentTarget.open) refresh();
        else setRequest(null);
      }}
    >
      <summary>Сверить ожидаемые выплаты</summary>
      {request &&
        (!result ? (
          <div role="status">Сверяем выплаты…</div>
        ) : result === "error" ? (
          <div role="status">
            Не удалось сверить выплаты.{" "}
            <Button size="sm" onClick={refresh}>
              Повторить
            </Button>
          </div>
        ) : (
          <Results data={result} />
        ))}
    </details>
  );
}
