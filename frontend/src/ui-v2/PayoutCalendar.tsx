import { Link } from "react-router";
import type { PayoutCalendarMonth } from "../api/payouts";
import type { Instrument, MoneyValue } from "../api/types";
import { formatDate, formatMoney, formatMonth } from "../lib/format";
import { ComparisonDetails } from "./PayoutComparison";
import styles from "./UiV2PayoutForecast.module.css";
import { wholeMoneyText } from "./wholeMoney";

// Aggregate authoritative calendar buckets exactly, keeping currencies separate.
export function calendarTotal(values: MoneyValue[]): string {
  const totals = new Map<string, bigint>();
  for (const value of values) {
    if (!/^-?\d+\.\d{2}$/.test(value.amount)) return "Не определён";
    totals.set(
      value.currency,
      (totals.get(value.currency) ?? 0n) + BigInt(value.amount.replace(".", "")),
    );
  }
  if (!totals.size) return formatMoney("0.00");
  return [...totals]
    .map(([currency, minor]) => {
      const absolute = minor < 0n ? -minor : minor;
      const amount = `${minor < 0n ? "-" : ""}${absolute / 100n}.${String(absolute % 100n).padStart(2, "0")}`;
      return formatMoney(amount, { currency: currency === "RUB" ? "₽" : currency });
    })
    .join(" · ");
}

function payoutKindLabel(kind: string): string {
  const labels: Record<string, string> = {
    coupon: "Купон",
    dividend: "Дивиденд",
    redemption: "Возврат номинала",
    interest: "Проценты",
    other: "Другая выплата",
  };
  return labels[kind] ?? "Другая выплата";
}

export function PayoutCalendar({
  calendar,
  instrumentById,
}: {
  calendar: PayoutCalendarMonth[];
  instrumentById: ReadonlyMap<number, Instrument>;
}) {
  const chartMax = Math.max(0, ...calendar.map((entry) => Number(entry.total_net.amount) || 0));
  return (
    <>
      <figure className={styles.chart} aria-label="Прогноз выплат по месяцам">
        <figcaption className="muted tiny">
          Весь денежный поток · включая возврат номинала
        </figcaption>
        <div className={styles.bars}>
          {calendar.map((entry) => {
            const value = Number(entry.total_net.amount);
            const height =
              chartMax > 0 && Number.isFinite(value) ? (Math.max(0, value) / chartMax) * 100 : 0;
            return (
              <div className={styles.barColumn} key={`${entry.year}-${entry.month}`}>
                <span
                  className={styles.barTrack}
                  title={`${formatMonth(entry.year, entry.month)}: ${wholeMoneyText(entry.total_net)}`}
                >
                  <span style={{ height: `${height}%` }} />
                </span>
                <span>{String(entry.month).padStart(2, "0")}</span>
              </div>
            );
          })}
        </div>
      </figure>
      <div className={styles.months}>
        {calendar.map((entry, index) => (
          <details className={styles.month} key={`${entry.year}-${entry.month}`} open={index === 0}>
            <summary>
              <span>{formatMonth(entry.year, entry.month)}</span>
              <span className="muted tiny">{entry.items.length} выплат</span>
              {entry.actual_attribution_coverage === "unknown" ? (
                <span className="muted tiny">Полнота неизвестна; известная часть</span>
              ) : null}
              <strong title={calendarTotal([entry.total_net])}>
                ≈ {wholeMoneyText(entry.total_net)}
              </strong>
            </summary>
            {entry.items.length ? (
              <table
                className={styles.payments}
                aria-label={`Выплаты ${formatMonth(entry.year, entry.month)}`}
              >
                <thead>
                  <tr>
                    <th scope="col">Дата</th>
                    <th scope="col">Бумага / счёт</th>
                    <th scope="col">Вид</th>
                    <th scope="col">Сумма</th>
                  </tr>
                </thead>
                <tbody>
                  {[...entry.items]
                    .sort((a, b) => a.expected_date.localeCompare(b.expected_date))
                    .map((item) => {
                      const instrument = instrumentById.get(item.instrument_id);
                      const name = instrument
                        ? instrument.short_name === undefined
                          ? instrument.name
                          : (instrument.short_name ?? "Без названия")
                        : (item.short_name ?? "Без названия");
                      return (
                        <tr key={`${item.source_kind}-${item.source_id}`}>
                          <td>{formatDate(item.expected_date)}</td>
                          <td>
                            {instrument?.isin ? (
                              <Link
                                to={`/v2/returns/instrument/${encodeURIComponent(instrument.isin)}`}
                                title={instrument.name}
                              >
                                {name}
                              </Link>
                            ) : (
                              <strong>{name}</strong>
                            )}
                            <small>{item.account_name}</small>
                          </td>
                          <td>
                            {payoutKindLabel(item.flow_type)}
                            {item.flow_type === "redemption" ? (
                              <small>возврат капитала, не доход</small>
                            ) : null}
                          </td>
                          <td
                            className={styles.paymentAmount}
                            title={calendarTotal([item.expected_net_amount])}
                          >
                            <span className={styles.amount}>
                              {item.is_approximate ? "≈ " : ""}
                              {wholeMoneyText(item.expected_net_amount)}
                            </span>
                            {item.payout_comparison && (
                              <ComparisonDetails data={item.payout_comparison} kind="coupon" />
                            )}
                            {item.dividend_comparison && (
                              <ComparisonDetails data={item.dividend_comparison} kind="dividend" />
                            )}
                          </td>
                        </tr>
                      );
                    })}
                </tbody>
              </table>
            ) : (
              <p className="muted tiny">Нет сохранённых выплат.</p>
            )}
          </details>
        ))}
      </div>
    </>
  );
}
