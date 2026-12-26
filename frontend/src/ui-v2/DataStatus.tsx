import type { ReactNode } from "react";
import styles from "./DataStatus.module.css";

/** One keyboard/touch disclosure per block, including combined coverage and estimates. */
export function DataStatus({
  partial,
  estimate,
  unavailable,
  marked,
  label,
  children,
}: {
  partial?: boolean;
  estimate?: boolean;
  unavailable?: boolean;
  marked?: boolean;
  label?: string;
  children?: ReactNode;
}) {
  const summary =
    label ||
    [
      partial && (marked ? "* — известная часть" : "Данные неполные"),
      estimate && "≈ — оценка",
      unavailable && (marked ? "Прочерк — нет данных" : "Нет данных"),
    ]
      .filter(Boolean)
      .join(" · ");
  if (!summary) return null;
  return (
    <details className={styles.status}>
      <summary>{summary}</summary>
      <div>
        {partial && (
          <p>В сумму вошла только известная часть. Итог может измениться при уточнении данных.</p>
        )}
        {estimate && <p>Сумма со знаком ≈ рассчитана с допущениями.</p>}
        {marked && <p>0 ₽ означает, что известная сумма равна нулю.</p>}
        {children}
      </div>
    </details>
  );
}
