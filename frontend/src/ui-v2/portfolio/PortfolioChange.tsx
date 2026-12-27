import { useQuery } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";
import { Link } from "react-router";
import { getCapitalGrowth, type GrowthPeriod } from "../../api/capitalGrowth";
import { getRiskAllocation, type RiskAllocationResponse } from "../../api/riskAllocation";
import type {
  AssetAllocationPoint,
  CapitalCompositionPoint,
  CapitalFlowBreakdown,
  ClosedReportComparison,
  MonthlyCapitalChange,
  ReportingMonth,
} from "../../api/types";
import { SidePanel } from "../../components/ui/SidePanel";
import { formatDate, formatMonth } from "../../lib/format";
import { queryKeys } from "../../queryClient";
import { classMeta } from "../assetClasses";
import { CapitalBridgeChart, type BridgeStep } from "../CapitalBridgeChart";
import { CapitalFlowCheck } from "../CapitalFlowCheck";
import { CapitalScope } from "../CapitalContributions";
import { assetPartial, GrowthBars, HistoryDetail, reasons } from "../CapitalGrowthHistory";
import { capitalClassLabel, CapitalReconciliation } from "../CapitalReconciliation";
import { useDiaryBasis } from "../DiaryBasis";
import sheet from "../ReportSheet.module.css";
import { Segmented } from "../SelectionIndicator";
import { isQueryReady, UiV2WidgetState } from "../UiV2StateBlocks";
import { moneyText, moneyDeltaText, moneyTone } from "../valueFormat";
import { periodName } from "./investmentPresentation";
import styles from "./Portfolio.module.css";

type Basis = "report" | "diary";
function GrowthBridge({
  period,
  basis,
  month,
}: {
  period: GrowthPeriod;
  basis: Basis;
  month: ReportingMonth;
}) {
  const growth = period[basis];
  if (!growth) return null;
  const a = growth.amounts;
  const limits = growth.limitations.map((reason) => reasons[reason]).filter(Boolean);
  const steps: BridgeStep[] = [
    { label: formatDate(period.start_date), amount: period.start, kind: "level" },
    { label: "Личные накопления", amount: a.personal_savings, kind: "change" },
    { label: "Результат активов", amount: a.assets_known, kind: "change" },
    ...(a.valuation_difference && moneyTone(a.valuation_difference) !== "neutral"
      ? [{ label: "Разница оценки", amount: a.valuation_difference, kind: "change" as const }]
      : []),
    {
      label: "Необъяснённый остаток",
      amount: a.unexplained,
      kind: "change",
      testId: "capital-unexplained",
    },
    { label: formatDate(period.end_date), amount: period.end, kind: "level" },
  ];
  return (
    <section className={sheet.section}>
      <div className={sheet.sectionHead}>
        <h2 id="capital-change-title">Изменение капитала</h2>
        <strong>{moneyDeltaText(period.change)}</strong>
      </div>
      <CapitalBridgeChart steps={steps} />
      {moneyTone(a.debt_effect) !== "neutral" && (
        <p>Влияние долгов уже в остатках · {moneyDeltaText(a.debt_effect)}</p>
      )}
      {limits.length > 0 && (
        <p className={sheet.gapNote}>Ограничения расчёта — {limits.join(", ")}.</p>
      )}
      <Link to={`/v2/close?month=${month.id}&panel=close#diary-close`}>
        Сверить расходы, остаток и движение по счетам →
      </Link>
    </section>
  );
}

function AccountDetails({
  first,
  last,
  flow,
  open,
  onClose,
}: {
  first?: CapitalCompositionPoint;
  last: RiskAllocationResponse | undefined;
  flow?: CapitalFlowBreakdown | null;
  open: boolean;
  onClose: () => void;
}) {
  const query = useQuery({
    queryKey: queryKeys.riskAllocation(first?.reporting_month_id ?? null, 5),
    queryFn: ({ signal }) =>
      getRiskAllocation(first?.reporting_month_id as number, 5, "v1", signal),
    enabled: open && !!first,
  });
  const start =
    query.isSuccess &&
    query.data.reporting_month_id === first?.reporting_month_id &&
    query.data.as_of_date === first.snapshot_date
      ? query.data
      : null;
  const opening =
    start?.allocation_by_account.support.status === "supported"
      ? start.allocation_by_account.items
      : [];
  const closing =
    last?.allocation_by_account.support.status === "supported"
      ? last.allocation_by_account.items
      : [];
  const items = [...new Set([...opening, ...closing].map((g) => g.key))];
  return (
    <SidePanel open={open} onClose={onClose} title="Расчёт по счетам">
      {open && (
        <div className={styles.lines}>
          {query.isError && (
            <UiV2WidgetState
              title="Нет данных на начало периода"
              retry={() => void query.refetch()}
            />
          )}
          {first && last && (
            <strong>
              {formatDate(first.snapshot_date)} → {formatDate(last.as_of_date)}
            </strong>
          )}
          <p>
            Стоимость ликвидных активов на границах периода. Изменение остатков может включать
            переводы.
          </p>
          {items.map((key) => {
            const a = opening.find((i) => i.key === key),
              b = closing.find((i) => i.key === key);
            const item = b ?? a;
            if (!item) return null;
            const parts = flow
              ? [
                  { name: "Вклад счёта без выплат", data: flow.investment_market_change },
                  { name: "Разница оценки", data: flow.investment_valuation_difference },
                  { name: "Золото", data: flow.physical_gold_revaluation },
                ]
              : [];
            return (
              <div key={key}>
                <h3>{item.label}</h3>
                <p>
                  {moneyText(a?.amount, "—")} → {moneyText(b?.amount, "—")}
                </p>
                {parts.map((part) =>
                  part.data?.items
                    .filter((row) => row.account_id === item.account_id)
                    .map((row) => (
                      <p key={part.name + row.instrument_id}>
                        {part.name} · {moneyDeltaText(row.amount, "—")}
                      </p>
                    )),
                )}
              </div>
            );
          })}
          {!items.length && (
            <p>{query.isFetching ? "Проверяем счета…" : "Нужны оценки по счетам."}</p>
          )}
        </div>
      )}
    </SidePanel>
  );
}

export function PortfolioChange({
  month,
  current,
  points,
  risk,
  deltas,
  comparison,
  monthly,
  failed,
  monthlyChange,
  previousId,
  loading,
  retry,
}: {
  month: ReportingMonth;
  current?: CapitalCompositionPoint | null;
  points: CapitalCompositionPoint[];
  risk?: RiskAllocationResponse;
  deltas?: AssetAllocationPoint[] | null;
  comparison?: ClosedReportComparison;
  monthlyChange?: MonthlyCapitalChange | null;
  previousId: number | null;
  failed: boolean;
  monthly: (basis: ReturnType<typeof useDiaryBasis>) => ReactNode;
  loading: boolean;
  retry: () => void;
}) {
  const history = useQuery({
    queryKey: [...queryKeys.closedReportComparison, "growth-history", month.id],
    queryFn: ({ signal }) => getCapitalGrowth(month.id, signal),
    retry: false,
  });
  const [months, selectWindow] = useState(1);
  const [diary, setDiary] = useState(false);
  const [selected, select] = useState<string>();
  const [accounts, showAccounts] = useState(false);
  const context = comparison?.spending_context;
  const monthBasis = useDiaryBasis(
    context?.month === `${month.year}-${String(month.month).padStart(2, "0")}` ? context : null,
  );
  const data =
    isQueryReady(history) && history.data?.reporting_month_id === month.id
      ? history.data
      : undefined;
  const last = data?.points.at(-1);
  const valid =
    last &&
    last.months === 1 &&
    last.end_date === month.snapshot_date &&
    last.end.amount === current?.liquid_capital_net?.amount;
  const windows = valid ? (data?.windows.filter((w) => [6, 12].includes(w.months)) ?? []) : [];
  const period = months === 1 && valid ? last : windows.find((w) => w.months === months);
  const monthlyReport = months === 1 && !!monthlyChange;
  const periods = [1, ...windows.map((w) => w.months)];
  const basis = monthlyReport
    ? monthBasis.adjusted
      ? "diary"
      : "report"
    : diary && period?.diary
      ? "diary"
      : "report";
  const entries = valid ? (data?.points.slice(-(months === 1 ? 6 : months)) ?? []) : [];
  const bars = entries.map((p) => ({ period: p, growth: p[basis] ?? p.report }));
  const picked = bars.find((row) => row.period.end_date.startsWith(selected ?? "x"));
  const openingDate = period?.start_date ?? comparison?.previous?.snapshot_date;
  const first = monthlyReport
    ? points.find(
        (p) =>
          p.reporting_month_id === previousId &&
          (!comparison?.previous || comparison.previous.snapshot_date === p.snapshot_date),
      )
    : points.find((p) => p.snapshot_date === openingDate);
  const changes = monthlyReport ? deltas : null;
  const growth = period?.[basis];
  const flow = monthlyChange?.flow_breakdown;
  const savings =
    monthBasis.adjusted?.adjusted_personal_savings ?? comparison?.growth_sources?.personal_savings;
  const residual = monthBasis.adjusted?.adjusted_unexplained ?? flow?.unexplained;
  const assets = comparison?.growth_sources?.investment_and_passive_income_known_subtotal;
  const matches =
    !monthlyReport ||
    ((!first ||
      (period?.start_date === first.snapshot_date &&
        period?.start.amount === first.liquid_capital_net?.amount)) &&
      (!flow ||
        (period?.start.amount === flow.start.amount && period.end.amount === flow.end.amount)) &&
      (!savings || growth?.amounts.personal_savings.amount === savings.amount) &&
      (!assets || growth?.amounts.assets_known.amount === assets.amount) &&
      (!residual || growth?.amounts.unexplained.amount === residual.amount));
  const classes =
    changes?.map((d) => d.asset_class) ??
    (first ? current?.allocation.map((d) => d.asset_class) : []) ??
    [];
  return (
    <>
      <div className={styles.footer}>
        <Segmented aria-label="Период изменения">
          {periods.map((n) => (
            <button
              type="button"
              key={n}
              aria-pressed={n === months}
              onClick={() => {
                selectWindow(n);
                select(undefined);
                setDiary(false);
              }}
            >
              {periodName(month, n)}
            </button>
          ))}
        </Segmented>
        {monthlyReport
          ? monthBasis.controls
          : period?.diary && (
              <Segmented aria-label="Расходы для объяснения капитала">
                <button
                  type="button"
                  aria-pressed={basis === "report"}
                  onClick={() => setDiary(false)}
                >
                  По отчёту
                </button>
                <button
                  type="button"
                  aria-pressed={basis === "diary"}
                  onClick={() => setDiary(true)}
                >
                  С дневником
                </button>
              </Segmented>
            )}
      </div>
      {monthlyReport ? (
        monthly(monthBasis)
      ) : period ? (
        <GrowthBridge period={period} basis={basis} month={month} />
      ) : (
        <div id="capital-change-title">
          <UiV2WidgetState
            title={
              loading || history.isFetching
                ? "Загружаем изменение капитала…"
                : failed
                  ? "Не удалось загрузить изменение капитала"
                  : "Нет данных для сравнения месяцев"
            }
            retry={
              loading || history.isFetching
                ? undefined
                : () => {
                    retry();
                    void history.refetch();
                  }
            }
          />
        </div>
      )}
      {period && growth && matches && (
        <details className={styles.options}>
          <summary>
            Личные накопления{growth.limitations.includes("expenses") && " (частично)"}{" "}
            {moneyDeltaText(growth.amounts.personal_savings)} · От активов
            {assetPartial(growth) && " (частично)"} {moneyDeltaText(growth.amounts.assets_known)} ·
            Изменение{growth.limitations.includes("partial_capital") && " (частично)"}{" "}
            {moneyDeltaText(period.change)}
          </summary>
          {monthlyReport && flow && (
            <p>
              На графике пассивный доход входит в доходы месяца. Здесь он перенесён из доходов в
              результат активов. Итог тот же.
            </p>
          )}
          <HistoryDetail period={period} growth={growth} />
        </details>
      )}
      {monthlyReport && period && !matches && (
        <p className={sheet.gapNote}>Данные месяца изменились. Обнови отчёт.</p>
      )}
      {(period || monthlyReport) && <CapitalScope />}
      {!monthlyReport && months === 1 && period && data?.latest_reconciliation && (
        <CapitalFlowCheck check={data.latest_reconciliation} />
      )}
      {classes.length > 0 && (
        <section className={sheet.section}>
          <div className={sheet.sectionHead}>
            <h2>Изменение по классам</h2>
            <button type="button" className={styles.action} onClick={() => showAccounts(true)}>
              Расчёт по счетам →
            </button>
          </div>
          <small className={sheet.muted}>
            {first && `${formatDate(first.snapshot_date)} → ${formatDate(month.snapshot_date)} · `}
            Активы до вычета долгов. Остатки включают переводы и покупки.
          </small>
          <dl className={styles.facts}>
            {classes.map((key) => (
              <div key={key}>
                <dt>
                  <i className={styles.dot} style={{ backgroundColor: classMeta(key).color }} />
                  {capitalClassLabel(key)}
                </dt>
                <dd>
                  {changes ? (
                    moneyDeltaText(changes.find((d) => d.asset_class === key)?.amount, "—")
                  ) : (
                    <>
                      {moneyText(first?.allocation.find((d) => d.asset_class === key)?.amount, "—")}{" "}
                      →{" "}
                      {moneyText(
                        current?.allocation.find((d) => d.asset_class === key)?.amount,
                        "—",
                      )}
                    </>
                  )}
                </dd>
              </div>
            ))}
          </dl>
          {monthlyReport && comparison?.explanation && (
            <CapitalReconciliation comparison={comparison} />
          )}
        </section>
      )}
      <AccountDetails
        first={first}
        last={risk}
        flow={monthlyReport ? flow : null}
        open={accounts}
        onClose={() => showAccounts(false)}
      />
      {matches && bars.length > 0 && (
        <section className={sheet.section}>
          <div className={sheet.sectionHead}>
            <h2>Накопления и результат активов</h2>
            <span className={sheet.muted}>За {bars.length} мес.</span>
          </div>
          <GrowthBars items={bars} active={selected} select={select} />
          <div className={styles.footer}>
            <span>
              <i className={styles.dot} style={{ backgroundColor: "var(--accent)" }} />
              Личные накопления
            </span>
            <span>
              <i className={styles.dot} style={{ backgroundColor: "var(--c-dep)" }} />
              Результат активов · без необъяснённого остатка
            </span>
          </div>
          {basis === "diary" && bars.some((row) => !row.period.diary) && (
            <small>В месяцах без дневника показан отчёт.</small>
          )}
          {picked && <HistoryDetail {...picked} selected reset={() => select(undefined)} />}
        </section>
      )}
      {history.isError && monthlyReport && (
        <UiV2WidgetState
          title="История накоплений недоступна"
          retry={() => void history.refetch()}
        />
      )}
      {!monthlyReport && !period && !loading && !history.isFetching && (
        <Link to={`/v2/close?month=${month.id}&panel=close`}>
          Проверить отчёт за {formatMonth(month.year, month.month)} →
        </Link>
      )}
    </>
  );
}
