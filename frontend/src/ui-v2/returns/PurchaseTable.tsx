import { useId, useState } from "react";
import { formatQuantity } from "../../lib/format";
import { formatSourceReturnRate } from "../../lib/sourceReturnFormat";
import { money } from "../SourceInstrumentDetail";
import type { InstrumentCard } from "./cards";
import styles from "./InstrumentCard.module.css";
import {
  compareDecimal,
  dateLabel,
  displayCompactRate,
  displayMetric,
  displayWhole,
  unavailable,
} from "./model";

type Purchase = NonNullable<InstrumentCard["accounts"][number]["purchases"]>[number];
const reasons = {
  rights: "Не удалось подтвердить право на выплату для этой покупки на дату фиксации.",
  commission: "Не удалось определить комиссию по сделке.",
  history: "Для расчёта не хватает подтверждённой истории операций.",
  valuation: "Для расчёта не хватает оценки оставшихся бумаг.",
};

/** Sign colour for an exact kopeck string; geometry and arithmetic stay elsewhere. */
const amountTone = (value: string | null) =>
  value === null || !/^-?\d+$/.test(value)
    ? undefined
    : compareDecimal(value, "0") > 0
      ? "positive"
      : compareDecimal(value, "0") < 0
        ? "negative"
        : undefined;

const purchaseMoney = (value: string | null, signed = false) =>
  displayWhole({ ...unavailable, value }, signed);

const hasParts = ({ total }: Purchase) =>
  total?.payout_kopecks != null ||
  total?.buy_fee_kopecks != null ||
  total?.sell_fee_kopecks != null;

const dayForms = new Intl.PluralRules("ru");

function holdingPeriod(days: Purchase["holding_days"]) {
  if (!days) return "Срок неизвестен";
  const { minimum, maximum } = days;
  const count = minimum === maximum ? minimum : `${minimum}–${maximum}`;
  const form = dayForms.select(maximum);
  return `за ${count} ${form === "one" ? "день" : form === "few" ? "дня" : "дней"}`;
}

function PurchaseRow({
  purchase,
  showTotal,
  sharedGap,
  name,
  kind,
}: {
  purchase: Purchase;
  showTotal: boolean;
  sharedGap: boolean;
  name: string;
  kind: InstrumentCard["kind"];
}) {
  const [open, setOpen] = useState(false);
  const detailsId = useId();
  const priceRate =
    purchase.return_fraction === null ? (
      <span>
        —{" "}
        <small>
          {purchase.cost_kopecks === "0" ? "Нулевая стоимость покупки" : "Недостаточно данных"}
        </small>
      </span>
    ) : (
      displayCompactRate({
        ...unavailable,
        value: purchase.return_fraction,
        unit: "fraction",
      })
    );
  const total = purchase.total;
  const result = total?.status === "supported" && total.result_kopecks !== null ? total : null;
  const reason = !result && !sharedGap ? reasons[total?.reason ?? "history"] : undefined;
  const showBreakdown = result || hasParts(purchase);
  const totalRate = result
    ? displayCompactRate({ ...unavailable, value: result.return_fraction, unit: "fraction" })
    : "—";
  const days = purchase.holding_days;
  const period = holdingPeriod(days);
  const duration = (
    <span
      className={styles.lotDays}
      title={
        days
          ? `С поставки ${dateLabel(days.start_date)} до выбытия каждой части или оценки остатка`
          : "Не хватает подтверждённых дат или истории покупки"
      }
    >
      {period}
    </span>
  );
  const priceComparison = result ? (
    priceRate
  ) : (
    <>
      <span>{priceRate}</span> {duration}
    </>
  );
  return (
    <>
      <tr>
        <td>{dateLabel(purchase.date)}</td>
        <td>
          {formatQuantity(purchase.quantity)} /{" "}
          {purchase.remaining_quantity === null ? "—" : formatQuantity(purchase.remaining_quantity)}
        </td>
        <td title={money(purchase.cost_kopecks)}>{purchaseMoney(purchase.cost_kopecks)}</td>
        <td>
          {purchase.sale_proceeds_kopecks !== "0" && (
            <span title={money(purchase.sale_proceeds_kopecks)}>
              {purchaseMoney(purchase.sale_proceeds_kopecks)}
              <small>{kind === "bond" ? "выбытие" : "продажи"}</small>
            </span>
          )}
          {purchase.value_kopecks !== "0" && (
            <span title={money(purchase.value_kopecks)}>
              {purchaseMoney(purchase.value_kopecks)}
              <small>остаток</small>
            </span>
          )}
          {purchase.sale_proceeds_kopecks === "0" && purchase.value_kopecks === "0"
            ? purchaseMoney("0")
            : null}
        </td>
        <td
          data-tone={amountTone(purchase.price_result_kopecks)}
          title={money(purchase.price_result_kopecks)}
        >
          {purchaseMoney(purchase.price_result_kopecks, true)}
          {showTotal && <span className={styles.lotRate}>{priceComparison}</span>}
          {purchase.status === "partial" &&
            purchase.reason_codes.join() !== "account_money_unattributed" && (
              <small>Данные неполные</small>
            )}
          {purchase.reason_codes.includes("source_nkd_conflict") && (
            <small>Расхождение по НКД</small>
          )}
        </td>

        {!showTotal ? (
          <td data-tone={amountTone(purchase.price_result_kopecks)}>{priceComparison}</td>
        ) : (
          <td data-tone={result ? amountTone(result.result_kopecks) : undefined}>
            {total && (showBreakdown || reason) ? (
              <button
                type="button"
                className={styles.lotToggle}
                aria-expanded={open}
                aria-controls={open ? detailsId : undefined}
                aria-label={
                  result
                    ? `Расчёт · ${name} · ${money(result.result_kopecks)} · ${totalRate} · ${period}`
                    : `${sharedGap ? "Детали покупки" : "Почему нет итога"} · ${name}`
                }
                title={result ? money(result.result_kopecks) : undefined}
                onClick={() => setOpen((shown) => !shown)}
              >
                <span>
                  {result ? purchaseMoney(result.result_kopecks, true) : "—"}
                  <span className={styles.lotRate}>
                    {result ? totalRate : sharedGap ? "Детали" : "Почему"} {result && duration}
                  </span>
                </span>
              </button>
            ) : (
              "—"
            )}
          </td>
        )}
      </tr>
      {open && total && (
        <tr>
          <td colSpan={6} id={detailsId} className={styles.lotFacts}>
            {reason && <span>{reason}</span>}
            {showBreakdown && (
              <dl>
                <div>
                  <dt>По цене</dt>
                  <dd>
                    {displayMetric({ ...unavailable, value: purchase.price_result_kopecks }, true)}
                  </dd>
                </div>
                <div>
                  <dt>{kind === "bond" ? "Купоны" : kind === "stock" ? "Дивиденды" : "Выплаты"}</dt>
                  <dd>{displayMetric({ ...unavailable, value: total.payout_kopecks })}</dd>
                </div>
                <div>
                  <dt>Комиссия покупки</dt>
                  <dd>{displayMetric({ ...unavailable, value: total.buy_fee_kopecks })}</dd>
                </div>
                <div>
                  <dt>Комиссия продажи</dt>
                  <dd>{displayMetric({ ...unavailable, value: total.sell_fee_kopecks })}</dd>
                </div>
                {result && (
                  <div>
                    <dt>Итог за срок</dt>
                    <dd>
                      {displayMetric({ ...unavailable, value: result.result_kopecks }, true)} ·{" "}
                      {result.return_fraction === null
                        ? "без процента"
                        : formatSourceReturnRate(result.return_fraction)}
                    </dd>
                  </div>
                )}
              </dl>
            )}
            {showBreakdown && (
              <p className={styles.lotFees}>
                Из итога за срок вычитаем только подтверждённые комиссии сделок. Общие и дневные
                комиссии счёта не делим между покупками, поэтому тариф с дневной комиссией может
                казаться выгоднее.
              </p>
            )}
          </td>
        </tr>
      )}
    </>
  );
}

export function PurchaseTable({
  purchases,
  account,
  kind,
}: {
  purchases: Purchase[];
  account: string;
  kind: InstrumentCard["kind"];
}) {
  const [expanded, setExpanded] = useState(false);
  const commonGap = purchases[0]?.total?.reason;
  const sameGap =
    commonGap &&
    purchases.every((p) => p.total?.status === "unavailable" && p.total.reason === commonGap);
  const showTotal = sameGap ? purchases.some(hasParts) : purchases.some((p) => p.total != null);
  return (
    <>
      {sameGap && (
        <p className={styles.caveat}>Итог за срок пока недоступен. {reasons[commonGap]}</p>
      )}
      <table aria-label="Покупки инструмента" className={`${styles.table} ${styles.lots}`}>
        <thead>
          <tr>
            <th scope="col">Дата покупки</th>
            <th scope="col">Куплено / осталось</th>
            <th scope="col">Вложено</th>
            <th scope="col">{kind === "bond" ? "Выбытие" : "Продажи"} / остаток</th>
            <th scope="col">{showTotal ? "По цене" : "Результат без выплат"}</th>
            <th scope="col">{showTotal ? "Итог за срок" : "К первоначальной стоимости"}</th>
          </tr>
        </thead>
        <tbody>
          {(expanded ? purchases : purchases.slice(0, 5)).map((purchase, i) => (
            <PurchaseRow
              key={purchase.id}
              purchase={purchase}
              name={`${account} · ${dateLabel(purchase.date)} · покупка ${i + 1}`}
              showTotal={showTotal}
              sharedGap={Boolean(sameGap)}
              kind={kind}
            />
          ))}
        </tbody>
      </table>
      {purchases.length > 5 && (
        <button
          className={styles.more}
          type="button"
          aria-expanded={expanded}
          onClick={() => setExpanded((value) => !value)}
        >
          {expanded ? "Свернуть покупки" : `Показать все ${purchases.length}`}
        </button>
      )}
    </>
  );
}
