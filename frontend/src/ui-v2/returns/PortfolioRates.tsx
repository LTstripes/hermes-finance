import { Link, useSearchParams } from "react-router";
import { performanceDetailHref } from "../capitalPerformanceContext";
import sheet from "../ReportSheet.module.css";
import {
  dateLabel,
  displayCompactRate,
  displayMetric,
  periodLabel,
  type Period,
  unavailable,
} from "./model";
import styles from "./AssetResult.module.css";
import { canonicalId, validDetailPeriod } from "./navigation";
import { portfolioSelectionQuery } from "./portfolioSelection";
import { Info } from "./ReturnsInfo";
import { HistoricalFees } from "./ReturnsAnnualRate";

type Rate = { value: string | null; reason: string | null };
export type DailyTwrr = Rate & {
  account_ids?: number[] | null;
  pnl_kopecks?: string | null;
  opening_kopecks?: string | null;
  closing_kopecks?: string | null;
  xirr_period?: string | null;
  xirr_annualized?: string | null;
  modified_dietz?: string | null;
  method: "daily_twrr";
  status: "estimated" | "unavailable";
  account_count: number;
  warnings: string[];
  flow_dates: string[];
  priced_dates: string[];
  missing_date: string | null;
  missing_account_id: number | null;
  gifts_kopecks: string | null;
  net_funding_kopecks: string | null;
};
export type SelectedRates = {
  excluded_fees_kopecks?: string | null;
  account_ids?: number[] | null;
  security_basis?: "snapshot" | "statement" | null;
  daily_twrr?: DailyTwrr | null;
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

export function estimatedTwrr(data?: SelectedRates | null) {
  const daily = data?.daily_twrr;
  return data?.period &&
    data.twrr.value === null &&
    daily?.method === "daily_twrr" &&
    daily.status === "estimated" &&
    daily.value !== null
    ? daily
    : null;
}

export function dailyGap(daily: DailyTwrr) {
  const day = daily.missing_date ? ` на ${dateLabel(daily.missing_date)}` : "";
  switch (daily.reason) {
    case "invalid_prices":
    case "missing_price":
      return `Для дневной TWRR проверь котировки закрытия${day}.`;
    case "missing_cash":
    case "incomplete_holdings":
      return `Для дневной TWRR сверь остатки денег и поставки бумаг${day}.`;
    case "incompatible_basis":
      return `Для дневной TWRR проверь рублёвые цены и НКД${day}.`;
    case "overall_internal_transfer_unproven":
      return "Для дневной TWRR сверь обе стороны перевода между счетами.";
    case "investment_proof_stale":
      return "Для дневной TWRR повтори сверку выписок за этот период.";
    case "twrr_base":
      return "Для дневной TWRR нужна положительная стоимость в начале каждого интервала.";
    case "statement_month_missing":
      return "Для этого периода нужны сверенные выписки за все выбранные даты.";
    case "statement_accounts_incomplete":
    case "statement_scope_ambiguous":
      return "Для дневной TWRR нужны выписки за одни даты по неизменному составу счетов.";
    case "unknown_flow":
    case "unresolved_movement":
    case "statement_reconciliation_incomplete":
      return "Для дневной TWRR сверь движения денег и бумаг за этот период.";
    case "missing_endpoint":
      return "Для дневной TWRR нужны обе граничные оценки счёта.";
    default:
      return null;
  }
}

function DailyExplanation({ daily }: { daily: DailyTwrr }) {
  const money = (value: string | null) => displayMetric({ ...unavailable, value, unit: "kopecks" });
  return (
    <>
      <p>
        {daily.account_count === 1
          ? "В расчёте один счёт."
          : `Количество счетов в расчёте — ${daily.account_count}.`}{" "}
        {daily.flow_dates.length
          ? `Даты внешних движений — ${daily.flow_dates.map(dateLabel).join(", ")}. Вводы и выводы учтены в конце дня. Для точной TWRR нужны оценки всего состава до и после каждого движения.`
          : "Сравнили стоимость на границах выписки, включая деньги и бумаги."}
      </p>
      {daily.warnings.includes("source_control_mismatch") && (
        <p>
          Контрольные суммы в выписках расходятся. Для оценки использованы остатки по фактической
          поставке.
        </p>
      )}
      {daily.warnings.includes("assumed_flow") && (
        <p>Часть движений определена автоматически по назначению платежа.</p>
      )}
      {daily.warnings.includes("source_sections_not_financially_accepted") && (
        <p>Часть разделов выписки ещё не подтверждена в учёте.</p>
      )}
      {daily.gifts_kopecks !== null && daily.gifts_kopecks !== "0" && (
        <p>
          Чистый ввод {money(daily.net_funding_kopecks)} · подарки брокера{" "}
          {money(daily.gifts_kopecks)}. Оба потока исключены из заработка.
        </p>
      )}
    </>
  );
}

export function PortfolioRates({
  data,
  scopes,
}: {
  data: SelectedRates;
  scopes?: { account_id?: number | null; label?: string }[];
}) {
  const [params] = useSearchParams();
  const review = membershipHref(data, params);
  const daily = estimatedTwrr(data);
  const sharedMembership =
    daily &&
    [data.xirr, data.twrr].every(
      (m) => m.value === null && (m.reason === "membership" || m.reason === "membership_history"),
    );
  const gap =
    data.twrr.value === null && data.daily_twrr?.status === "unavailable"
      ? dailyGap(data.daily_twrr)
      : null;
  const missingId = data.daily_twrr?.missing_account_id;
  const missingAccount =
    missingId != null ? scopes?.find((s) => s.account_id === missingId)?.label : null;
  const periodXirr = daily?.xirr_period;
  const fields = [
    [
      periodXirr != null ? "XIRR за период" : "XIRR годовых",
      periodXirr != null ? { value: periodXirr, reason: null } : data.xirr,
      periodXirr != null
        ? "Расчёт по выпискам с учётом суммы и даты каждого внешнего движения."
        : "Годовая доходность с учётом дат и сумм вводов и выводов денег.",
    ],
    [
      daily ? "Дневная TWRR · оценка" : "TWRR за период",
      daily ?? data.twrr,
      "Доходность за указанный период без влияния внешних денежных потоков.",
    ],
  ] as const;
  const messages = fields.map(([, m]) => selectedRateReason(m));
  const same = messages[0] && messages[0] === messages[1];
  return (
    <section aria-label="Доходность выбранного состава">
      {data.period && <p className={styles.meta}>Расчёт за {periodLabel(data.period)}</p>}
      {data.pnl_kopecks != null && <HistoricalFees amount={data.excluded_fees_kopecks} />}
      <div className={styles.rates}>
        {fields.map(([name, metric, explanation], i) => (
          <div key={name}>
            <span className={sheet.figureLabel}>{name}</span>
            <div className={styles.rateValue}>
              <strong>
                {metric.value === null
                  ? "—"
                  : (i === 1 && daily) || (i === 0 && periodXirr != null)
                    ? "≈ " +
                      displayMetric({ ...unavailable, value: metric.value, unit: "fraction" })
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
                {i === 1 && daily && <DailyExplanation daily={daily} />}
              </Info>
            </div>
            {!sharedMembership && !same && messages[i] && (
              <small className={styles.meta}>{messages[i]}</small>
            )}
          </div>
        ))}
      </div>
      {same && <small className={styles.meta}>{messages[0]}</small>}
      {gap && (
        <div className={styles.meta}>
          {missingAccount && <strong>{missingAccount} · </strong>}
          {gap}
        </div>
      )}
      {daily && (
        <small className={styles.meta}>
          {daily.flow_dates.length
            ? `Учтена стоимость на конец дня для всех дат внешних движений (${daily.priced_dates.length}).`
            : "Внешних движений по выписке не было. Оценка по стоимости на начало и конец периода."}
        </small>
      )}
      {daily?.modified_dietz != null && (
        <small className={styles.meta}>
          Модифицированный Дитц за период ≈{" "}
          {displayMetric({ ...unavailable, unit: "fraction", value: daily.modified_dietz })}
        </small>
      )}
      {sharedMembership && periodXirr == null && (
        <div className={styles.meta}>
          Для XIRR и точной TWRR нужно подтвердить историю участия счетов.
        </div>
      )}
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
