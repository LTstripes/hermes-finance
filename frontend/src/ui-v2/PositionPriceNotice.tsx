import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";
import { listPositions } from "../api/positions";
import { formatDate, formatMoney } from "../lib/format";
import { PRICE_CARRY_LABELS, PRICE_SOURCE_LABELS } from "../lib/labels";
import styles from "./UiV2MonthWorkspace.module.css";

export function PositionPriceNotice({
  monthId,
  snapshot,
  path,
}: {
  monthId: number;
  snapshot: string;
  path: string;
}) {
  const prices = useQuery({
    queryKey: ["position-price-notice", monthId, snapshot],
    queryFn: async ({ signal }) => {
      const rows = await listPositions(monthId, undefined, signal);
      if (rows.some((row) => row.reporting_month_id !== monthId)) throw new Error("month");
      return rows.filter(
        (row) =>
          row.previous_price_same_date || row.price_date !== snapshot || row.price_carry_reason,
      );
    },
    retry: false,
    gcTime: 0,
  });
  if (prices.isError) {
    return (
      <p>
        Даты цен не удалось сверить. <Link to={path}>Открыть позиции</Link>
      </p>
    );
  }
  if (!prices.data?.length) return null;
  const changed = prices.data.filter((row) => row.previous_price_same_date);
  const carried = prices.data.filter((row) => !row.previous_price_same_date);
  const lines = (rows: typeof changed) =>
    rows.map((row) => (
      <p key={row.id}>
        <Link to={`${path}#position-${row.id}`}>{row.short_name || "Открыть позицию"}</Link>
        {" · "}
        {PRICE_SOURCE_LABELS[row.price_source] ?? "Источник не указан"} · цена от{" "}
        {formatDate(row.price_date)}
        {row.previous_price_same_date && (
          <>
            {" "}
            · в прошлом отчёте {formatMoney(row.previous_price_same_date.amount)}, сейчас{" "}
            {formatMoney(row.market_price_per_unit?.amount)}
          </>
        )}
        {row.price_carry_reason && ` · ${PRICE_CARRY_LABELS[row.price_carry_reason]}`}
      </p>
    ));
  return (
    <section className={styles.expenseCheck} aria-label="Даты цен позиций">
      {changed.length > 0 && (
        <>
          <strong>Цена изменилась за ту же дату. Снимок на {formatDate(snapshot)}</strong>
          {lines(changed)}
        </>
      )}
      {carried.length > 0 && (
        <details>
          <summary>
            Даты и переносы цен на {formatDate(snapshot)} · {carried.length}
          </summary>
          {lines(carried)}
        </details>
      )}
    </section>
  );
}
