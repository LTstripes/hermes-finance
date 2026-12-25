import type { ReactElement, ReactNode } from "react";
import { useSelectionIndicator } from "./SelectionIndicator";
import styles from "./MetricStrip.module.css";

export type MetricItem = {
  label: string;
  value: ReactNode;
  note: ReactNode;
  icon?: "line" | "bars" | ReactElement;
  selected?: boolean;
  onSelect?: () => void;
};

function MetricIcon({ icon }: Pick<MetricItem, "icon">) {
  if (typeof icon !== "string") return icon;
  return (
    <svg
      aria-hidden="true"
      width="17"
      height="17"
      viewBox="0 0 20 20"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d={icon === "line" ? "M2 3v14h16M5 12l5-6 4 3 4-5" : "M2 17h16M5 13V8m5 5V3m5 10V6"} />
    </svg>
  );
}

/** A metric can change the chart, open details or just display a read-only fact. */
export function MetricStrip({
  label,
  items,
  children,
}: {
  label: string;
  items: readonly MetricItem[];
  children?: ReactNode;
}) {
  const { ref } = useSelectionIndicator<HTMLDivElement>();
  return (
    <section aria-label={label} className={styles.card}>
      <div className={styles.strip} ref={ref}>
        {items.map(({ label, value, note, icon, selected, onSelect }) => {
          const content = (
            <>
              <span className={styles.label}>
                {label}
                <MetricIcon icon={icon} />
              </span>
              <strong className={styles.value}>{value}</strong>
              <span className={styles.note}>{note}</span>
            </>
          );
          return onSelect ? (
            <button
              type="button"
              className={styles.metric}
              key={label}
              aria-pressed={selected}
              onClick={onSelect}
            >
              {content}
            </button>
          ) : (
            <div className={styles.metric} key={label}>
              {content}
            </div>
          );
        })}
      </div>
      {children}
    </section>
  );
}
