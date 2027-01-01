import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";
import { apiRequest } from "../../api/client";
import { reasonCopy } from "../../lib/reasonCopy";
import { performanceDetailHref } from "../capitalPerformanceContext";
import {
  type Context,
  dateLabel,
  type Overview,
  type Period,
  type PortfolioAccount,
  periodLabel,
  samePeriod,
  unavailable,
} from "./model";
import { type DailyTwrr, dailyGap } from "./PortfolioRates";
import styles from "./Returns.module.css";
import { CompactValue } from "./ReturnsInfo";
import { useReturnsInvalidated } from "./useReturnsInvalidated";

type StatementRow = Period & {
  kind: "year" | "quarter" | "month";
  estimate: DailyTwrr;
  exact_twrr?: { value: string; basis: string } | null;
};
type Calendar = {
  end: string;
  groups: { label: string; account_ids: number[]; rows: StatementRow[] }[];
};

function sameAccounts(ids: number[], expected: number[]) {
  return (
    ids.length === expected.length &&
    new Set(ids).size === expected.length &&
    expected.every((id) => ids.includes(id))
  );
}

/** Only the calendar can supply a combined result. A single linked account is not a fallback. */
function statementMonth(calendar: Calendar | undefined, period: Period, expected: number[]) {
  if (!expected.length || calendar?.end !== period.end) return;
  const group = calendar.groups.find(
    (g) => (expected.length === 1 || g.label === "Вместе") && sameAccounts(g.account_ids, expected),
  );
  const row = group?.rows.find((r) => r.kind === "month" && samePeriod(r, period));
  if (
    row &&
    row.estimate.account_count === expected.length &&
    (!row.estimate.account_ids || sameAccounts(row.estimate.account_ids, expected))
  )
    return row;
}

const statementWarnings: Record<string, string> = {
  assumed_flow: "Часть вводов и выводов определена по назначению платежа. Проверь эти операции.",
  statement_adjustment:
    "В аналитическом отчёте часть комиссий исключена. Здесь они уменьшают результат.",
  source_control_mismatch:
    "Итоги выписок расходятся. Для дневной оценки взяты остатки по фактической поставке бумаг.",
  source_sections_not_financially_accepted: "Часть разделов выписок ещё не подтверждена в учёте.",
  non_positive_dietz_denominator:
    "Для расчёта по Дитцу нужна положительная средневзвешенная сумма вложений.",
  negative_dietz_factor: "По Дитцу потеря превышает сумму вложений с учётом дат операций.",
};

function StatementFigures({ row }: { row: StatementRow }) {
  const a = row.estimate;
  const exact = row.exact_twrr?.value;
  const rate = exact ?? (a.method === "daily_twrr" && a.status === "estimated" ? a.value : null);
  const notices = new Set(
    a.warnings.map(
      (code) => statementWarnings[code] ?? reasonCopy(code, { surface: "returns" }).message,
    ),
  );
  if (row.exact_twrr?.basis === "statement_no_external_flows_xml")
    notices.add("После сверки расхождения с PDF для точной ставки выбрана оценка из XML брокера.");
  if (a.status === "unavailable" && (exact == null || a.pnl_kopecks == null))
    notices.add(dailyGap(a) ?? "Сверь даты и остатки по выпискам всех выбранных счетов.");
  const fraction = (value: string) => (
    <CompactValue metric={{ ...unavailable, value, unit: "fraction" }} />
  );
  return (
    <>
      <div className={styles.portfolioFigures}>
        {a.pnl_kopecks != null && (
          <div>
            После комиссий
            <strong>
              <CompactValue metric={{ ...unavailable, value: a.pnl_kopecks }} signed />
            </strong>
          </div>
        )}
        {rate != null && (
          <div>
            {exact != null ? "Точная TWRR" : "Дневная TWRR · оценка"}
            <strong>{fraction(rate)}</strong>
          </div>
        )}
        {a.xirr_period != null && (
          <div>
            XIRR за период<strong>{fraction(a.xirr_period)}</strong>
          </div>
        )}
        {a.modified_dietz != null && (
          <div>
            Дитц за период<strong>{fraction(a.modified_dietz)}</strong>
          </div>
        )}
      </div>
      {a.pnl_kopecks != null && (
        <p className={styles.basisNote}>
          Купоны и дивиденды уже учтены. Пополнения, выводы и подарки исключены из результата.
        </p>
      )}
      {Array.from(notices, (note) => (
        <p key={note} role="note">
          {note}
        </p>
      ))}
    </>
  );
}

export function StatementMonth({ data }: { data: Overview }) {
  const period = data.selected.period;
  const scope = data.portfolio_scope;
  const accounts = scope?.accounts.filter((a) => a.for_statements) ?? [];
  const key = ["returns", "statement-periods", period.end];
  const calendar = useQuery({
    queryKey: key,
    queryFn: ({ signal }) =>
      apiRequest<Calendar>(`/api/returns/statement-periods?end=${period.end}`, { signal }),
    enabled: accounts.length > 0,
    retry: false,
  });
  const stale = useReturnsInvalidated(key);
  if (!scope || !accounts.length) return null;
  const broker = accounts.some((a) => a.account_type === "brokerage");
  const iis = accounts.some((a) => a.account_type === "iis");
  const title = iis
    ? broker
      ? "Брокерские счета и ИИС"
      : "ИИС"
    : accounts.length === 1
      ? "Брокерский счёт"
      : "Брокерские счета";
  const row = statementMonth(
    calendar.data,
    period,
    accounts.map((a) => a.id),
  );
  return (
    <section
      className={`${styles.panel} ${styles.portfolioPanel}`}
      aria-label="Брокерские счета по выпискам"
    >
      <h2>{title} по выпискам</h2>
      <p className={styles.basisNote}>
        {accounts.map((a) => a.name).join(" · ")} · {periodLabel(period)}
      </p>
      {calendar.isError ? (
        <p role="alert">
          Не удалось загрузить результат по выпискам.{" "}
          <button type="button" onClick={() => void calendar.refetch()}>
            Повторить
          </button>
        </p>
      ) : calendar.isFetching || stale ? (
        <p role="status">Сверяем выписки за месяц…</p>
      ) : row ? (
        <StatementFigures row={row} />
      ) : (
        <p>
          Проверь, что выписки за месяц привязаны ко всем выбранным счетам. Общего расчёта за эти
          даты нет.
        </p>
      )}
      {scope.reporting_month_id != null && (
        <Link
          to={`/v2/returns?view=results&month=${scope.reporting_month_id}&statement_year=1&statement_detail=month`}
        >
          Сверить счета по выпискам в календаре →
        </Link>
      )}
    </section>
  );
}

const membershipLabels = {
  included: "В составе",
  excluded: "Исключены",
  changed: "Участие менялось",
  unknown: "Нужно подтвердить участие",
};
const classLabels = { deposit: "Вклады", savings: "Накопительные счета", gold: "Золото" } as const;

function Composition({ accounts, context }: { accounts: PortfolioAccount[]; context: Context }) {
  const hints = accounts.flatMap((account) => {
    if (account.membership !== "unknown") return [];
    const source = context.accounts.find(
      (a) =>
        a.account_link?.status === "linked" && a.account_link.financial_account_id === account.id,
    );
    const ranges = source && context.statement_ranges?.[source.id];
    return ranges?.length ? [`${account.name} · ${ranges.map(periodLabel).join(", ")}`] : [];
  });
  return (
    <>
      {Object.entries(membershipLabels).map(([key, label]) => {
        const names = accounts.filter((a) => a.membership === key).map((a) => a.name);
        return names.length ? (
          <p key={key}>
            <b>{label}</b> · {names.join(", ")}
          </p>
        ) : null;
      })}
      <details>
        <summary>Вклады, накопительные счета и золото на даты оценок</summary>
        {(Object.keys(classLabels) as (keyof typeof classLabels)[]).map((key) => {
          const observations = accounts.flatMap((a) => {
            const start = a.opening_assets.includes(key);
            const end = a.closing_assets.includes(key);
            if (!start && !end) return [];
            const when = start && end ? "обе даты" : start ? "только начало" : "только конец";
            return [`${a.name} (${when})`];
          });
          return (
            <p key={key}>
              {classLabels[key]} ·{" "}
              {observations.join(", ") || "нет записей на эти даты в закрытых отчётах"}
            </p>
          );
        })}
      </details>
      {hints.length > 0 && (
        <details>
          <summary>За какие даты есть выписки</summary>
          <p>
            Сверь эти интервалы с фактическим участием счетов. Сами выписки не подтверждают состав
            портфеля.
          </p>
          {hints.map((hint) => (
            <p key={hint}>{hint}</p>
          ))}
        </details>
      )}
    </>
  );
}

export function CapitalPeriod({ data, context }: { data: Overview; context: Context }) {
  const { period, pnl, rate } = data.selected;
  const accounts = data.portfolio_scope?.accounts ?? [];
  const reasons = new Set([
    ...(rate.value == null ? rate.reason_codes : []),
    ...(pnl.value == null ? pnl.reason_codes : []),
  ]);
  const gaps = accounts.filter((a) => a.membership === "unknown");
  const selection = gaps.length === 1 ? `&prepare_account=${gaps[0].id}` : "";
  if (gaps.length) reasons.delete("not_computable_scope_membership_history_missing");
  if (accounts.some((a) => a.membership === "changed"))
    reasons.delete("not_computable_scope_membership_changed");
  const messages = new Set(
    Array.from(reasons, (code) => reasonCopy(code, { surface: "performance" }).message),
  );
  const prepare = performanceDetailHref({
    ...period,
    scope: "portfolio",
    accountId: null,
    view: "accounts",
  });
  return (
    <section
      className={`${styles.panel} ${styles.portfolioPanel}`}
      aria-label="Ликвидный капитал по составу за период"
    >
      <h2>Ликвидный капитал по составу за период</h2>
      <p className={styles.basisNote}>По закрытым отчётам · {periodLabel(period)}</p>
      {(rate.value !== null || pnl.value !== null) && (
        <section className={styles.portfolioFigures} aria-label="Результат периода">
          {rate.value !== null && (
            <div>
              Точная TWRR
              <strong>
                <CompactValue metric={rate} />
              </strong>
            </div>
          )}
          {pnl.value !== null && (
            <div>
              Изменение стоимости после вводов и выводов
              <strong>
                <CompactValue metric={pnl} signed />
              </strong>
            </div>
          )}
        </section>
      )}
      {pnl.value !== null && (
        <p className={styles.basisNote}>
          Изменение стоимости само по себе не показывает прибыль или доходность.
        </p>
      )}
      {accounts.length > 0 && <Composition accounts={accounts} context={context} />}
      {gaps.length > 0 && (
        <p>
          Проверь состав с {dateLabel(period.start)} по {dateLabel(period.end)} включительно. Для
          расчёта за месяц нужна и дата закрытия предыдущего месяца.
        </p>
      )}
      {rate.value === null && (
        <p>Точная TWRR пока недоступна. {Array.from(messages).slice(0, 2).join(" ")}</p>
      )}
      {rate.value !== null && pnl.value === null && messages.size > 0 && (
        <p>Изменение стоимости в рублях пока неизвестно. {Array.from(messages)[0]}</p>
      )}
      <div className={styles.portfolioLinks}>
        <Link
          to={`${prepare}&prepare_reason=membership_history${selection}#performance-preparation`}
        >
          Проверить состав счетов
        </Link>
        <Link to={`${prepare}#funding-review`}>Сверить вводы и выводы</Link>
      </div>
    </section>
  );
}
