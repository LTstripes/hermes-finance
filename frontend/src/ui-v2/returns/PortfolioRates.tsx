import sheet from "../ReportSheet.module.css";
import { displayCompactRate, periodLabel, type Period } from "./model";
import styles from "./AssetResult.module.css";

type Rate = { value: string | null; reason: string | null };
export type SelectedRates = {
  period: Period | null;
  xirr: Rate;
  twrr: Rate;
  pnl_kopecks: string | null;
  estimate: boolean;
};
const reasons: Record<string, string> = {
  transfer_identity: "Нужно подтвердить связь переводов между выбранными активами.",
  savings_transfer: "По выписке виден перевод по вкладу. Нужно подтвердить его вторую сторону.",
  gold_funding: "Нужно подтвердить, с какого счёта оплачены сделки с золотом.",
  historical_fx: "Нужна подтверждённая оценка в рублях.",
  period: "Нужны две подтверждённые оценки на разные даты.",
  membership: "Нужно подтвердить состав счетов за выбранный период.",
  membership_history: "Нужно подтвердить состав счетов за выбранный период.",
  deposit_flows: "Нужны подтверждённые даты и суммы движений по вкладам.",
  gold_valuation: "Нужна подтверждённая стоимость остатка золота на границах периода.",
  class_flows: "Нужны оценки и полная история движений выбранных классов.",
  external_flows: "Нужна полная история вводов и выводов за период.",
  no_recorded_external_flows: "Нужно подтвердить историю вводов и выводов за период.",
  opening_valuation: "Нужна оценка активов на начало периода.",
  closing_valuation: "Нужна оценка активов на конец периода.",
  valuation_boundary: "Нужна стоимость активов в момент ввода или вывода денег.",
  flow_valuations: "Нужна стоимость активов в момент ввода или вывода денег.",
  broker_history: "Нужны брокерские данные для годовой доходности с начала вложений.",
  xirr_root: "По этим потокам нельзя определить единственную годовую ставку.",
  twrr_base: "Для расчёта нужна положительная начальная стоимость.",
};
export function PortfolioRates({ data }: { data: SelectedRates }) {
  const fields = [
    ["XIRR годовых", data.xirr],
    ["TWRR за период", data.twrr],
  ] as const;
  const messages = fields.map(([, m]) =>
    m.value === null
      ? (reasons[m.reason ?? ""] ?? "Недостаточно подтверждённых оценок и движений за период.")
      : null,
  );
  const same = messages[0] && messages[0] === messages[1];
  return (
    <section aria-label="Доходность выбранного состава">
      {data.period && <p className={styles.meta}>Расчёт за {periodLabel(data.period)}</p>}
      <div className={styles.rates}>
        {fields.map(([name, metric], i) => (
          <div key={name}>
            <span className={sheet.figureLabel}>{name}</span>
            <strong>
              {metric.value === null
                ? "—"
                : (i === 0 && data.estimate ? "≈ " : "") +
                  displayCompactRate(
                    {
                      value: metric.value,
                      unit: "fraction",
                      method: "",
                      reason_codes: [],
                      estimate: false,
                    },
                    false,
                  )}
            </strong>
            {!same && messages[i] && <small className={styles.meta}>{messages[i]}</small>}
          </div>
        ))}
      </div>
      {same && <small className={styles.meta}>{messages[0]}</small>}
      {data.estimate && data.xirr.value !== null && (
        <small className={styles.meta}>Годовая ставка предварительная.</small>
      )}
    </section>
  );
}
