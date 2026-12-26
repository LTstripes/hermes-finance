import type {
  InvestmentAmount,
  InvestmentAssetClass,
  InvestmentWindow,
} from "../../api/investmentResults";
import { periodLabel } from "../returns/model";
import { classNames } from "./investmentPresentation";
import styles from "./Portfolio.module.css";

type Bar = { label: string; item: InvestmentWindow | null };

function limitation(result: InvestmentAmount) {
  const codes = result.reason_codes;
  if (codes.includes("clean_opening_value_missing"))
    return codes.includes("clean_closing_value_missing")
      ? "не хватает оценок на обеих границах"
      : "не хватает оценки на начало";
  if (codes.includes("clean_closing_value_missing")) return "не хватает оценки на конец";
  if (
    codes.includes("instrument_result_date_mismatch") ||
    codes.includes("position_result_date_mismatch")
  )
    return "даты оценок не совпадают с границами расчёта";
  if (codes.includes("deposit_snapshot_missing")) return "есть пропуски в отчётах по вкладу";
  if (codes.includes("in_kind_value_unverified")) return "не подтверждена стоимость перевода бумаг";
  if (codes.includes("position_closure_unconfirmed")) return "не подтверждено закрытие позиции";
  if (codes.includes("instrument_mapping_unconfirmed")) return "бумага не сопоставлена с выпиской";
  if (codes.includes("month_instrument_results_unavailable")) return "не хватает данных по бумагам";
  if (codes.includes("clean_trades_incomplete")) return "не хватает данных о сделках";
  if (codes.includes("paid_income_incomplete")) return "не все выплаты подтверждены";
  if (
    codes.includes("gold_partial_result") ||
    codes.includes("physical_gold_period_evidence_unavailable")
  )
    return "не хватает данных по золоту";
  if (
    codes.some(
      (code) =>
        code.endsWith("_overlap_unproven") || code === "snapshot_account_already_covered_by_source",
    )
  )
    return "часть сумм исключена во избежание двойного учёта";
  if (result.known_kopecks == null) return "нет результата";
  if (result.coverage !== "complete") return "известна только часть результата";
  return result.estimate ? "есть оценочные суммы" : null;
}

function compare(window: InvestmentWindow, bars: Bar[]) {
  const notes = new Map<string, number[]>();
  bars.forEach(({ item }, index) => {
    const reason = item ? limitation(item.totals.result) : "нет закрытого отчёта";
    if (reason) notes.set(reason, [...(notes.get(reason) ?? []), index]);
  });
  const result = window.totals.result;
  const reason = limitation(result);
  const details = reason ? [`За весь период · ${reason}.`] : [];
  for (const [note, indices] of notes) {
    const first = indices[0],
      last = indices[indices.length - 1];
    const labels =
      indices.length > 1 && last - first + 1 === indices.length
        ? `${bars[first].label} — ${bars[last].label}`
        : indices.map((i) => bars[i].label).join(", ");
    details.push(`${labels} · ${note}.`);
  }
  const changes = (Object.keys(classNames) as InvestmentAssetClass[]).filter((key) =>
    bars.some(
      ({ item }) =>
        item?.totals.result.known_kopecks != null &&
        Boolean(item.class_results?.[key]) !== Boolean(window.class_results?.[key]),
    ),
  );
  if (changes.length)
    details.push(
      `Состав классов различается · ${changes.map((key) => classNames[key]).join(", ")}.`,
    );
  if (details.length) return { title: "Почему итог и столбцы могут различаться", details };

  // Check only an uninterrupted series of exact results. Never use this sum as the result.
  const months = bars.flatMap(({ item }) =>
    item?.totals.result.known_kopecks != null
      ? [{ months: item.months, period: item.period, value: item.totals.result.known_kopecks }]
      : [],
  );
  if (
    months.length !== window.months ||
    window.missing_closed_months.length ||
    months.at(-1)?.period.end !== window.period.end ||
    months.some(
      (month, i) =>
        month.months !== 1 ||
        month.period.start !== (i ? months[i - 1].period.end : window.period.start),
    )
  )
    return { title: "Границы итога и столбцов не совпадают", details };
  const sum = months.reduce((sum, month) => sum + BigInt(month.value), 0n);
  if (sum.toString() === result.known_kopecks)
    return { title: "Итог совпадает с суммой столбцов до копейки", details };
  return {
    title: "Сумма столбцов отличается от итога",
    details: ["Разница есть до округления. Проверьте состав активов и оценки на границах месяцев."],
  };
}

export function ResultComparison({ window, bars }: { window: InvestmentWindow; bars: Bar[] }) {
  const { title, details } = compare(window, bars);
  return (
    <details className={styles.options}>
      <summary>{title}</summary>
      <div className={styles.lines}>
        <p>
          Границы оценок · {periodLabel(window.period)}. Итог рассчитывается сразу за весь период. В
          график входят только закрытые месяцы. Для изменения цены нужны оценки на начало и конец
          каждого месяца.
        </p>
        {details.map((text) => (
          <p key={text}>{text}</p>
        ))}
      </div>
    </details>
  );
}
