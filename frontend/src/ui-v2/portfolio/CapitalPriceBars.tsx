import type { ClassPrice } from "./capitalClassPrices";
import { moneyDeltaText, moneyTone } from "../valueFormat";
import styles from "./CapitalPriceBars.module.css";

/** An independent scale keeps partial price movements outside the waterfall. */
export function CapitalPriceBars({ parts, partial }: { parts: ClassPrice[]; partial: boolean }) {
  const high = Math.max(0, ...parts.map((p) => Number(p.amount.amount)));
  const low = Math.min(0, ...parts.map((p) => Number(p.amount.amount)));
  const range = high - low || 1;
  return (
    <aside className={styles.detail} aria-label="Изменение цены по бумагам">
      <h3>Цена и сделки</h3>
      <div className={styles.columns}>
        {parts.map(({ key, label, amount }) => {
          const value = Number(amount.amount);
          return (
            <div key={key} className={styles.column}>
              <span className={styles.plot} aria-hidden="true">
                <span className={styles.zero} style={{ bottom: `${(-low / range) * 100}%` }} />
                <span
                  className={styles.bar}
                  data-tone={moneyTone(amount)}
                  style={{
                    bottom: `${((Math.min(0, value) - low) / range) * 100}%`,
                    height: `${(Math.abs(value) / range) * 100}%`,
                  }}
                />
              </span>
              <strong data-tone={moneyTone(amount)}>{moneyDeltaText(amount)}</strong>
              <span>{label}</span>
            </div>
          );
        })}
      </div>
      <p>
        {partial && "Показана известная часть. "}Без выплат и отдельных комиссий. Эти суммы показаны
        для сравнения и не прибавляются к итогу.
      </p>
    </aside>
  );
}
