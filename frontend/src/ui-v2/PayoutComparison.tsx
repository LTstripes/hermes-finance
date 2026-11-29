import { useEffect, useState } from "react";
import { bookedPayoutComparison, type DividendComparison } from "../api/payouts";
import { formatDate, formatMoney, formatPercent, formatQuantity } from "../lib/format";
import { fromKopecks } from "../lib/money";

function basis(value?: string | null) {
  return value == null ? "" : ` (${formatMoney(fromKopecks(BigInt(value)))})`;
}

function Comparison({
  data,
  booked,
  kind,
}: {
  data: DividendComparison;
  booked?: boolean;
  kind: string;
}) {
  const bond = kind === "coupon";
  if (!data.quantity || !data.quantity_date)
    return <small>Нет сопоставимой позиции для этой выплаты.</small>;
  return (
    <div>
      <small>
        Расчётное количество по снимку на {formatDate(data.quantity_date)} ·{" "}
        {formatQuantity(data.quantity)} {bond ? "облигаций" : "акций"}.
      </small>
      <small>
        {booked
          ? "Полученная сумма к позиции на дату снимка. Количество на отсечку может отличаться."
          : "Ожидаемая объявленная выплата. Личный налог неизвестен."}
      </small>
      <small>
        К стоимости покупки ·{" "}
        {formatPercent(data.purchase_percent, { digits: 2, empty: "нет данных" })}
        {basis(data.purchase_basis_kopecks)}
      </small>
      <small>
        К рыночной оценке{data.market_date ? ` на ${formatDate(data.market_date)}` : ""} ·{" "}
        {formatPercent(data.market_percent, { digits: 2, empty: "нет данных" })}
        {basis(data.market_basis_kopecks)}
      </small>
      <small>Одна выплата. Стоимость покупки без отдельной комиссии.</small>
      {bond && data.purchase_percent != null && (
        <small>
          {data.purchase_nkd_basis === "included"
            ? "НКД учтён в стоимости покупки."
            : "Использована подтверждённая сумма сделки. Полный учёт НКД в стоимости покупки неизвестен."}
        </small>
      )}
      {bond && data.market_percent != null && (
        <small>
          {data.bond_nkd_basis === "included"
            ? "НКД включён в рыночную оценку."
            : data.bond_nkd_basis === "excluded"
              ? "Рыночная оценка без НКД."
              : "Учёт НКД в рыночной оценке неизвестен."}
        </small>
      )}
    </div>
  );
}

export function ComparisonDetails({ data, kind }: { data: DividendComparison; kind: string }) {
  return (
    <details>
      <summary>{kind === "coupon" ? "Доли купона" : "Доли дивиденда"}</summary>
      <Comparison data={data} kind={kind} />
    </details>
  );
}

export function BookedComparison({
  month,
  flow,
  kind,
}: {
  month: number;
  flow: number;
  kind: string;
}) {
  const [open, setOpen] = useState(false);
  const [data, setData] = useState<DividendComparison | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    setData(null);
    setFailed(false);
    bookedPayoutComparison(month, flow, controller.signal).then(
      (value) => {
        if (!controller.signal.aborted) setData(value);
      },
      () => {
        if (!controller.signal.aborted) setFailed(true);
      },
    );
    return () => controller.abort();
  }, [open, month, flow]);
  return (
    <details onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary>Доли выплаты</summary>
      {open &&
        (data ? (
          <Comparison data={data} kind={kind} booked />
        ) : (
          <small>{failed ? "Не удалось загрузить сравнение." : "Загрузка сравнения…"}</small>
        ))}
    </details>
  );
}
