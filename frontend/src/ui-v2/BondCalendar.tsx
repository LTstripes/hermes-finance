import { type ReactNode, useState } from "react";
import { formatDate } from "../lib/format";
import { display, rub, type Schedule } from "./bondReferenceModel";
import styles from "./BondReference.module.css";

// A schedule can have 1,500 payments. Only build its rows when requested.
export function Disclosure({ title, children }: { title: string; children: () => ReactNode }) {
  const [open, setOpen] = useState(false);
  return (
    <details onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>{title}</summary>
      {open && children()}
    </details>
  );
}

export function BondCalendar({
  plan,
  offer,
  original = false,
}: {
  plan: Schedule;
  offer: boolean;
  original?: boolean;
}) {
  const title = [
    offer ? "План выплат до оферты" : "План выплат до погашения",
    `на ${formatDate(plan.settlement_date)}`,
    plan.end_date_confirmed === false
      ? offer
        ? "дата выкупа не подтверждена"
        : "дата погашения не подтверждена"
      : plan.complete
        ? "полный"
        : "неполный",
    `дат · ${plan.payments.length}`,
    offer &&
      (plan.redemption_kopecks
        ? `выкуп ${rub(plan.redemption_kopecks)}`
        : "цена выкупа не указана"),
  ]
    .filter(Boolean)
    .join(" · ");
  return (
    <Disclosure title={title}>
      {() => (
        <div className={styles.scroll}>
          <table
            className={styles.table}
            aria-label={offer ? "План выплат до оферты" : "План выплат до погашения"}
          >
            <thead>
              <tr>
                <th scope="col">Дата по плану</th>
                <th scope="col">Купон</th>
                <th scope="col">Возврат номинала</th>
                {offer && !original && <th scope="col">Цена выкупа</th>}
                {!original && <th scope="col">Итого на бумагу</th>}
              </tr>
            </thead>
            <tbody>
              {plan.payments.map((p, i) => {
                const lastOffer = offer && i === plan.payments.length - 1;
                return (
                  <tr key={p.date}>
                    <td>
                      {formatDate(p.date)}
                      {p.record_date && <small>Фиксация прав {formatDate(p.record_date)}</small>}
                    </td>
                    <td>{rub(p.coupon_kopecks)}</td>
                    <td>{lastOffer && !original ? "—" : rub(p.principal_kopecks)}</td>
                    {offer && !original && (
                      <td>
                        {lastOffer && plan.end_date_confirmed && plan.redemption_kopecks
                          ? rub(plan.redemption_kopecks)
                          : "—"}
                      </td>
                    )}
                    {!original && <td>{rub(p.total_kopecks)}</td>}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </Disclosure>
  );
}

export function FactValue({
  field,
  value,
  original = false,
}: {
  field: string;
  value: unknown;
  original?: boolean;
}) {
  if (value && (field.startsWith("schedule.") || field.startsWith("offer_schedule."))) {
    return (
      <BondCalendar
        plan={value as Schedule}
        offer={field.startsWith("offer_schedule.")}
        original={original}
      />
    );
  }
  return display(field, value);
}
