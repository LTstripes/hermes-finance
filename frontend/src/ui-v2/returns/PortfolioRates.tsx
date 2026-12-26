import { Link, useSearchParams } from "react-router";
import { performanceDetailHref } from "../capitalPerformanceContext";
import sheet from "../ReportSheet.module.css";
import { displayCompactRate, periodLabel, type Period } from "./model";
import styles from "./AssetResult.module.css";
import { canonicalId, validDetailPeriod } from "./navigation";
import { portfolioSelectionQuery } from "./portfolioSelection";
import { Info } from "./ReturnsInfo";

type Rate = { value: string | null; reason: string | null };
export type SelectedRates = {
  account_ids?: number[] | null;
  security_basis?: "snapshot" | "statement" | null;
  membership_review?: { scope: "account" | "portfolio"; account_ids: number[] } | null;
  period: Period | null;
  xirr: Rate;
  twrr: Rate;
  pnl_kopecks: string | null;
  estimate: boolean;
};
export function selectedRateReason(metric: Rate) {
  return metric.value === null
    ? (reasons[metric.reason ?? ""] ?? "Недостаточно подтверждённых оценок и движений за период.")
    : null;
}
const reasons: Record<string, string> = {
  transfer_identity: "Нужно подтвердить связь переводов между выбранными активами.",
  savings_transfer: "По выписке виден перевод по вкладу. Нужно подтвердить его вторую сторону.",
  gold_funding: "Нужно подтвердить, с какого счёта оплачены сделки с золотом.",
  historical_fx: "Нужна подтверждённая оценка в рублях.",
  period: "Нужны две подтверждённые оценки на разные даты.",
  membership: "Не удалось однозначно определить состав счетов за выбранный период.",
  membership_history: "Не удалось однозначно определить состав счетов за выбранный период.",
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
function membershipHref(data: SelectedRates, params: URLSearchParams) {
  const review = data.membership_review;
  const period = data.period;
  const missing = [data.xirr, data.twrr].some(
    (m) => m.value === null && (m.reason === "membership" || m.reason === "membership_history"),
  );
  if (!missing || !review || !validDetailPeriod(period)) return null;
  if (
    ["start", "end"].some((k) => params.getAll(k).length > 1) ||
    (params.has("start") && params.get("start") !== period.start) ||
    (params.has("end") && params.get("end") !== period.end)
  )
    return null;
  const ids = review.account_ids;
  if (
    !ids.length ||
    ids.some((id) => canonicalId(id) === null) ||
    (review.scope === "account" && ids.length !== 1)
  )
    return null;
  const href = performanceDetailHref({
    ...period,
    scope: review.scope,
    accountId: review.scope === "account" ? ids[0] : null,
    view: "accounts",
  });
  const extra = new URLSearchParams({
    prepare_reason: "membership_history",
    portfolio_selection: portfolioSelectionQuery(params),
  });
  if (ids.length === 1) extra.set("prepare_account", String(ids[0]));
  return `${href}&${extra}#performance-preparation`;
}

export function PortfolioRates({ data }: { data: SelectedRates }) {
  const [params] = useSearchParams();
  const review = membershipHref(data, params);
  const fields = [
    ["XIRR годовых", data.xirr, "Годовая доходность с учётом дат и сумм вводов и выводов денег."],
    [
      "TWRR за период",
      data.twrr,
      "Доходность за указанный период без влияния внешних денежных потоков.",
    ],
  ] as const;
  const messages = fields.map(([, m]) => selectedRateReason(m));
  const same = messages[0] && messages[0] === messages[1];
  return (
    <section aria-label="Доходность выбранного состава">
      {data.period && <p className={styles.meta}>Расчёт за {periodLabel(data.period)}</p>}
      <div className={styles.rates}>
        {fields.map(([name, metric, explanation], i) => (
          <div key={name}>
            <span className={sheet.figureLabel}>{name}</span>
            <div className={styles.rateValue}>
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
              <Info label={name}>
                <p>{explanation}</p>
              </Info>
            </div>
            {!same && messages[i] && <small className={styles.meta}>{messages[i]}</small>}
          </div>
        ))}
      </div>
      {same && <small className={styles.meta}>{messages[0]}</small>}
      {review && (
        <div>
          <Link to={review}>Проверить состав счетов</Link>
        </div>
      )}
      {validDetailPeriod(data.period) && !params.has("scope") && (
        <div>
          <Link
            to={`${performanceDetailHref({
              ...data.period,
              scope: "portfolio",
              accountId: null,
              view: "accounts",
            })}#funding-review`}
          >
            Сверить вводы и выводы по портфелю
          </Link>
        </div>
      )}
      {data.estimate && data.xirr.value !== null && (
        <small className={styles.meta}>Годовая ставка предварительная.</small>
      )}
    </section>
  );
}
