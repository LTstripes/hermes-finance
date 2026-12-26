import { Link } from "react-router";
import type { DiaryCoverage } from "../../api/diaryAnalysis";
import { formatMoney, formatPercent, pluralRu } from "../../lib/format";
import styles from "./DiaryLife.module.css";
import { analysisPath } from "./ExpenseTabs";
import spending from "./Spending.module.css";

const zeroBase = "При нулевой сумме доля не рассчитывается";

// The server rounds to tenths. Keep the exact endpoints distinct on both tabs.
function reviewShare({ percent, covered, remaining }: DiaryCoverage) {
  if (percent === null) return null;
  const rounded = formatPercent(percent, { share: true });
  if (rounded === "100,0%" && remaining !== "0.00") return ">99,9%";
  if (rounded === "0,0%" && covered !== "0.00") return "<0,1%";
  return rounded;
}

export function remainingLabel(amount: string | null, count: number) {
  return `${formatMoney(amount)} · ${count} ${pluralRu(count, ["операция", "операции", "операций"])}`;
}

export function ReviewLink({
  month,
  value,
  incomplete,
}: {
  month: string;
  value: DiaryCoverage;
  incomplete: boolean;
}) {
  const { remaining, remaining_count: count } = value;
  if (remaining === null) return null;
  const share = reviewShare(value);
  return (
    <Link
      className={spending.queue}
      to={`${analysisPath}?month=${month}${count ? "&bucket=unknown" : ""}`}
    >
      <span>
        {share ? <strong>Разобрано {share} по сумме</strong> : zeroBase}
        {incomplete && " · по известным данным"}
      </span>
      <strong>
        {count
          ? `Не разобрано · ${remainingLabel(remaining, count)}`
          : `Неразобранных операций нет · ${formatMoney(remaining)}`}{" "}
        →
      </strong>
    </Link>
  );
}

export function ReviewProgress({
  value,
  preview = false,
}: {
  value: DiaryCoverage;
  preview?: boolean;
}) {
  const { covered, total, remaining, remaining_count: count, percent } = value;
  if (total === null) return null;
  const share = reviewShare(value);
  return (
    <div className={styles.progress}>
      <strong>
        {share
          ? `${preview ? "После разметки" : "Разобрано"} ${share} по сумме за месяц · ${formatMoney(covered)} из ${formatMoney(total)}`
          : zeroBase}
      </strong>
      {percent !== null && (
        <progress
          aria-label="Разобрано по сумме"
          aria-valuetext={share ?? undefined}
          value={percent}
          max="100"
        />
      )}
      <span>
        {preview ? "Останется" : "Осталось"} разобрать {remainingLabel(remaining, count)}
      </span>
    </div>
  );
}
