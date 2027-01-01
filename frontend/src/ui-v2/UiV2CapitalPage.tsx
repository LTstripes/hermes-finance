import { useQuery } from "@tanstack/react-query";
import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { Link, useLocation, useSearchParams } from "react-router";
import { listAccounts } from "../api/accounts";
import { getCapitalComposition, getClosedReportComparison } from "../api/analytics";
import { listCashBalances } from "../api/cash";
import { getDashboard } from "../api/dashboard";
import { listDeposits } from "../api/deposits";
import { listInstruments } from "../api/instruments";
import { investmentResultsQuery } from "../api/investmentResults";
import { listMonths } from "../api/months";
import { listPositions } from "../api/positions";
import { listProperties } from "../api/properties";
import { getRiskAllocation } from "../api/riskAllocation";
import type {
  CapitalChangeComponent,
  CapitalChangeHint,
  CapitalCompositionPoint,
  CapitalFlowBreakdown,
  ClosedReportComparison,
  DashboardMortgage,
  HousingScenarios,
  MonthlyCapitalChange,
  PortfolioSourceCoverage,
  PropertySnapshot,
  ReportingMonth,
} from "../api/types";
import {
  CapitalCompositionChart,
  type CapitalCompositionMode,
} from "../components/charts/CapitalCompositionChart";
import { PortfolioCoverageNote } from "../components/PortfolioCoverageNote";
import { HelpTip } from "../components/ui";
import { formatMonth, formatPercent } from "../lib/format";
import { ASSET_CLASS_LABELS } from "../lib/riskSupportCopy";
import { queryKeys } from "../queryClient";
import { CLASS_COLORS } from "./assetClasses";
import { type BridgeStep, CapitalBridgeChart } from "./CapitalBridgeChart";
import { CapitalDraftValuation } from "./CapitalDraftValuation";
import { CapitalFlowCheck } from "./CapitalFlowCheck";
import {
  buildHoldingRows,
  type HoldingFilter,
  isRiskAssetClass,
  UNASSIGNED_CASH_KEY,
} from "./capitalHoldings";
import { goldGaps } from "./capitalPerformanceCopy";
import type { useDiaryBasis } from "./DiaryBasis";
import {
  closedMonthStatus,
  latestClosedMonth,
  reportIndex,
  sortReportingMonths,
} from "./monthSelection";
import { CapitalMetrics } from "./portfolio/CapitalMetrics";
import { CapitalPriceBars } from "./portfolio/CapitalPriceBars";
import priceStyles from "./portfolio/CapitalPriceBars.module.css";
import { capitalClassPrices } from "./portfolio/capitalClassPrices";
import { HoldingsTable } from "./portfolio/HoldingsTable";
import { PortfolioChange } from "./portfolio/PortfolioChange";
import { PortfolioTitle, selectedReport } from "./portfolio/PortfolioTitle";
import { SnapshotAllocation } from "./portfolio/SnapshotAllocation";
import sheet from "./ReportSheet.module.css";
import { Segmented } from "./SelectionIndicator";
import { isSectionEntry } from "./sectionEntry";
import { monthPath, validMonth } from "./spending/common";
import capitalStyles from "./UiV2Capital.module.css";
import { UiV2Shell } from "./UiV2Shell";
import { isQueryReady, UiV2Loading, UiV2Notice, UiV2WidgetState } from "./UiV2StateBlocks";
import { moneyText as money, moneyDeltaText, moneyTone } from "./valueFormat";
import { wholeMoneyText as whole, wholeMoneyDeltaText as wholeDelta } from "./wholeMoney";

type HistoryWindow = 3 | 12 | "all";

function rowsMatchMonth(
  rows: Array<{ reporting_month_id: number }> | undefined,
  monthId: number | null,
): boolean {
  if (monthId === null) return false;
  return rows?.every((row) => row.reporting_month_id === monthId) ?? false;
}

function isZeroAmount(amount: string): boolean {
  return /^-?0(?:\.0+)?$/.test(amount.trim());
}

function SheetSection({
  actions,
  children,
  eyebrow,
  help,
  id,
  title,
}: {
  actions?: ReactNode;
  children: ReactNode;
  eyebrow: string;
  help?: ReactNode;
  id: string;
  title: string;
}) {
  return (
    <section aria-labelledby={id} className={sheet.section} data-testid={`capital-panel-${id}`}>
      <div className={sheet.sectionHead}>
        <div>
          <p className={sheet.eyebrow}>{eyebrow}</p>
          <h2 id={id}>
            {title}
            {help}
          </h2>
        </div>
        {actions ? <div className={sheet.sectionActions}>{actions}</div> : null}
      </div>
      {children}
    </section>
  );
}

function Composition({
  assetClasses,
  points,
  ready,
  loading,
  retry,
  snapshot,
}: {
  assetClasses: string[];
  points: CapitalCompositionPoint[];
  ready: boolean;
  loading: boolean;
  retry: () => void;
  snapshot: ReactNode;
}) {
  const [params, setParams] = useSearchParams();
  const atDate = params.get("composition") === "snapshot";
  function switchView(snapshot: boolean) {
    const next = new URLSearchParams(params);
    if (snapshot) next.set("composition", "snapshot");
    else next.delete("composition");
    setParams(next, { replace: true, preventScrollReset: true });
  }
  const [window, setWindow] = useState<HistoryWindow>(12);
  const [mode, setMode] = useState<CapitalCompositionMode>("amount");
  const end = points.at(-1);
  const visible =
    window === "all" || !end
      ? points
      : points.filter((p) => reportIndex(end) - reportIndex(p) < window);
  return (
    <div
      className={capitalStyles.composition}
      data-testid="capital-panel-capital-composition-title"
    >
      <div className={capitalStyles.compositionHead}>
        <div className={sheet.sectionActions}>
          <h2 id="capital-composition-title">Состав портфеля</h2>
          <Segmented aria-label="Вид состава">
            <button aria-pressed={!atDate} onClick={() => switchView(false)} type="button">
              История
            </button>
            <button aria-pressed={atDate} onClick={() => switchView(true)} type="button">
              На дату
            </button>
          </Segmented>
        </div>
        {!atDate && (
          <div className={sheet.sectionActions}>
            <Segmented aria-label="Показатель состава">
              <button
                aria-pressed={mode === "amount"}
                onClick={() => setMode("amount")}
                type="button"
              >
                Суммы
              </button>
              <button
                aria-pressed={mode === "share"}
                onClick={() => setMode("share")}
                type="button"
              >
                Доли
              </button>
            </Segmented>
            <Segmented aria-label="Период состава">
              {([3, 12, "all"] as const).map((value) => (
                <button
                  aria-pressed={window === value}
                  key={value}
                  onClick={() => setWindow(value)}
                  type="button"
                >
                  {value === 3 ? "3 мес" : value === 12 ? "12 мес" : "Всё"}
                </button>
              ))}
            </Segmented>
          </div>
        )}
      </div>
      {atDate ? (
        snapshot
      ) : !ready && loading ? (
        <UiV2Loading label="Загружаем состав портфеля…" />
      ) : !ready ? (
        <UiV2WidgetState retry={retry} />
      ) : visible.length === 0 ? (
        <UiV2WidgetState title="История появится после закрытия первого отчёта" />
      ) : (
        <div data-point-count={visible.length} data-testid="capital-composition">
          <CapitalCompositionChart
            columns
            showTable
            assetClasses={assetClasses}
            classColors={CLASS_COLORS}
            height={232}
            mode={mode}
            points={visible}
          />
        </div>
      )}
    </div>
  );
}

function CapitalChange({
  current,
  change,
  basis,
  spending,
}: {
  current: ReportingMonth;
  change: MonthlyCapitalChange;
  basis: ReturnType<typeof useDiaryBasis>;
  spending: ClosedReportComparison["spending_context"];
}) {
  const flow = change.flow_breakdown;
  if (flow) {
    const month = `${current.year}-${String(current.month).padStart(2, "0")}`;
    return (
      <CapitalFlowChange
        key={month}
        eyebrow={formatMonth(current.year, current.month)}
        current={current}
        flow={flow}
        hints={change.context_hints ?? []}
        spending={spending?.month === month ? spending : null}
        adjusted={basis.adjusted}
      />
    );
  }
  const breakdown = change.breakdown;
  return (
    <SheetSection
      eyebrow={formatMonth(current.year, current.month)}
      help={
        breakdown ? (
          <HelpTip label="Как читать изменение капитала">
            Показаны известные суммы. Прочие изменения — изменение включённых обязательств.
            Неподтверждённые движения и недоступные результаты остаются в отдельном необъяснённом
            остатке.
          </HelpTip>
        ) : undefined
      }
      id="capital-change-title"
      title="Как изменился капитал за месяц"
    >
      {breakdown ? (
        <>
          <CapitalBridgeChart
            steps={[
              { label: "Начало месяца", amount: breakdown.start, kind: "level" },
              {
                label: "Внешние внесения и изъятия",
                amount: breakdown.external_net,
                kind: "change",
              },
              {
                label: "Инвестиционный результат",
                amount: breakdown.investment_result,
                kind: "change",
              },
              { label: "Прочие изменения", amount: breakdown.other_changes, kind: "change" },
              {
                label: "Необъяснённый остаток",
                amount: breakdown.unexplained,
                kind: "change",
                testId: "capital-unexplained",
              },
              { label: "Конец месяца", amount: breakdown.end, kind: "level" },
            ]}
          />
          {change.reason_codes.includes("capital_investment_source_estimate") ? (
            <p className={sheet.gapNote}>
              Инвестиционный результат включает оценку по выпискам с совпадающими остатками.
            </p>
          ) : null}
          <Link to={`/v2/close?month=${current.id}&panel=close#diary-close`}>
            Сверить расходы, остаток и движение по счетам →
          </Link>
        </>
      ) : (
        <p className={sheet.muted}>
          Для объяснения нужны данные на конец этого и предыдущего календарного месяца.
        </p>
      )}
    </SheetSection>
  );
}

/** A partial component shows its proven part; a fully unknown one stays in the residual. */
function componentStep(label: string, component: CapitalChangeComponent): BridgeStep | null {
  if (component.amount) return { label, amount: component.amount, kind: "change" };
  if (component.items.some((item) => item.amount !== null))
    return {
      label: `${label} (известная часть)`,
      amount: component.known_subtotal,
      kind: "change",
    };
  return null;
}

function DiaryExplanation({
  diary,
  active,
}: {
  diary: NonNullable<ClosedReportComparison["spending_context"]>;
  active: boolean;
}) {
  const sources = {
    statement_only: diary.includes_report_entries ? "Выписка" : "Только выписка",
    manual_only: diary.includes_report_entries ? "Ручные записи" : "Только ручные записи",
    statement_and_manual: "Выписка и ручные записи",
  };
  const { status, expense_delta, adjusted_unexplained } = diary;
  return (
    <p>
      {status === "available" && expense_delta && adjusted_unexplained ? (
        <>
          {active ? (
            "Показан расчёт с дневником. Итог капитала прежний."
          ) : (
            <>
              С дневником остаток составил бы{" "}
              <strong>{moneyDeltaText(adjusted_unexplained)}</strong>.
            </>
          )}{" "}
          Изменение расходов относительно отчёта {moneyDeltaText(expense_delta)}.{" "}
        </>
      ) : status === "pending" ? (
        "В дневнике есть операции в обработке. Сравнение появится после их проведения и обновления выписки. "
      ) : (
        "Чтобы сравнить остаток с дневником, разбери спорные расходы. "
      )}
      {sources[diary.coverage_kind]}
      {diary.includes_report_entries ? " + записи отчёта" : ""}
      {diary.partial ? ". Полный месяц по выписке не подтверждён" : ""}.{" "}
      {validMonth(diary.month) && <Link to={monthPath(diary.month)}>Открыть расходы за месяц</Link>}
    </p>
  );
}

function CapitalFlowChange({
  current,
  eyebrow,
  flow,
  hints,
  spending,
  adjusted,
}: {
  current: ReportingMonth;
  eyebrow: string;
  flow: CapitalFlowBreakdown;
  hints: CapitalChangeHint[];
  spending: ClosedReportComparison["spending_context"];
  adjusted: ReturnType<typeof useDiaryBasis>["adjusted"];
}) {
  const monthId = current.id;
  const hasAccounts = flow.investment_market_change.items.length > 0;
  const query = useQuery({
    ...investmentResultsQuery({ reportingMonthId: monthId }),
    enabled: hasAccounts,
  });
  const classes = capitalClassPrices(
    current,
    flow.investment_market_change,
    isQueryReady(query) ? query.data : undefined,
  );
  const market = componentStep("Брокерские и ИИС без выплат", flow.investment_market_change);
  const valuation = flow.investment_valuation_difference
    ? componentStep("Разница оценки капитала и выписок", flow.investment_valuation_difference)
    : null;
  const gold = componentStep("Золото за месяц", flow.physical_gold_revaluation);
  const unknown = [
    flow.investment_market_change.amount ? null : "изменение стоимости брокерского счёта и ИИС",
    flow.investment_valuation_difference && !flow.investment_valuation_difference.amount
      ? "разница оценки капитала и выписок"
      : null,
    flow.physical_gold_revaluation.amount || flow.physical_gold_revaluation.items.length === 0
      ? null
      : "результат золота за месяц",
  ].filter((text): text is string => text !== null);
  // One line per distinct next step; the same advice for two accounts is shown once.
  const unavailableHints = [
    ...new Set(
      [
        flow.investment_market_change,
        flow.investment_valuation_difference,
        flow.physical_gold_revaluation,
      ]
        .flatMap((component) => component?.items ?? [])
        .filter((item) => item.amount === null)
        .flatMap(
          (item) => item.unavailable_hint || item.reason_codes.map((code) => goldGaps.get(code)),
        )
        .filter((hint): hint is string => Boolean(hint)),
    ),
  ];
  const steps: BridgeStep[] = [
    { label: "Начало месяца", amount: flow.start, kind: "level" },
    {
      label: "Доходы минус расходы",
      amount: adjusted?.adjusted_monthly_flow ?? flow.monthly_flow,
      kind: "change",
    },
    ...(classes?.split
      ? classes.parts.map(({ label, amount }) => ({ label, amount, kind: "change" as const }))
      : market
        ? [market]
        : []),
    ...(valuation ? [valuation] : []),
    ...(gold ? [gold] : []),
    {
      label: "Необъяснённый остаток",
      amount: adjusted?.adjusted_unexplained ?? flow.unexplained,
      note:
        spending || flow.unexplained_hint || unknown.length || unavailableHints.length ? (
          <>
            {spending && <DiaryExplanation diary={spending} active={!!adjusted} />}
            {!adjusted && flow.unexplained_hint ? (
              <p className={sheet.gapNote}>{flow.unexplained_hint}</p>
            ) : null}
            {unknown.length > 0 ? (
              <p className={sheet.gapNote}>
                Пока не подтверждено и входит в необъяснённый остаток: {unknown.join(", ")}.
              </p>
            ) : null}
            {unavailableHints.length > 0 ? (
              <ul className={sheet.gapNote} data-testid="capital-market-hints">
                {unavailableHints.map((hint) => (
                  <li key={hint}>{hint}</li>
                ))}
              </ul>
            ) : null}
          </>
        ) : null,
      kind: "change",
      testId: "capital-unexplained",
    },
    { label: "Конец месяца", amount: flow.end, kind: "level" },
  ];
  return (
    <SheetSection
      eyebrow={eyebrow}
      help={
        <HelpTip label="Как читать изменение капитала">
          Доходы минус расходы — по записям месяца, до откладывания: откладывание остаётся внутри
          капитала. Проценты, купоны и дивиденды входят сюда один раз. Покупка по кредитке — это
          расход, а погашение кредитки со своего счёта не меняет капитал. Всё, что не подтверждено,
          остаётся в необъяснённом остатке. Разница оценки капитала и выписок: капитал считает
          облигации без НКД и не включает мелкие рубли на счетах, а выписка брокера — с ними; это
          разница основы оценки, а не прибыль или убыток.
          {spending &&
            " Сравнение с дневником учитывает только разницу расходов. Оно меняется при обновлении дневника. Суммы закрытого отчёта остаются прежними."}
        </HelpTip>
      }
      id="capital-change-title"
      title="Как изменился капитал за месяц"
    >
      <p className={sheet.muted}>
        Здесь показаны причины изменения капитала. В остатках по классам ниже учтены ещё и покупки,
        продажи и переводы.
      </p>
      {classes && !classes.split ? (
        <div className={priceStyles.layout}>
          <CapitalBridgeChart steps={steps} />
          <CapitalPriceBars parts={classes.parts} partial={classes.partial} />
        </div>
      ) : (
        <CapitalBridgeChart steps={steps} />
      )}
      {hasAccounts && query.isError && (
        <UiV2WidgetState
          title="Не удалось загрузить изменение цены по бумагам"
          retry={() => void query.refetch()}
        />
      )}
      {flow.reconciliation && <CapitalFlowCheck check={flow.reconciliation} />}
      <Link to={`/v2/close?month=${monthId}&panel=close#diary-close`}>
        Сверить расходы, остаток и движение по счетам →
      </Link>
      {!adjusted &&
        hints.map((hint) => (
          <p className={sheet.gapNote} data-testid="capital-card-hint" key={hint.reason_code}>
            Долг по кредитке вырос на {whole(hint.card_debt_growth)}, а расходов за месяц внесено{" "}
            {whole(hint.recorded_expenses)}.{" "}
            {spending
              ? "Проверь, какие покупки уже есть в дневнике."
              : "Если это покупки, внесите их в расходы месяца — тогда остаток уменьшится."}
          </p>
        ))}
    </SheetSection>
  );
}

function housingMoney(amount: string | null) {
  return amount === null ? "Нет данных" : money({ amount, currency: "RUB" });
}

function HousingDetails({ data }: { data: HousingScenarios }) {
  const short = data.amount?.startsWith("-");
  const label = short
    ? "Не хватает"
    : data.amount && isZeroAmount(data.amount)
      ? "Хватит ровно на погашение"
      : "Останется после погашения";
  return (
    <div className={capitalStyles.propertyTiles}>
      <div>
        <span>Сохранить жильё · {data.as_of.split("-").reverse().join(".")}</span>
        <p>
          Ликвидный капитал <strong>{housingMoney(data.liquid_capital_net)}</strong>
        </p>
        <p>
          Остаток ипотеки <strong>{housingMoney(data.mortgage_balance)}</strong>
        </p>
        <p>
          Покрытие{" "}
          <strong>
            {data.mortgage_balance && isZeroAmount(data.mortgage_balance)
              ? "ипотека закрыта"
              : formatPercent(data.coverage_pct, { digits: 2 })}
          </strong>
        </p>
        {data.amount !== null ? (
          <>
            <span>{label}</span>
            <strong className={sheet.amount}>{housingMoney(data.amount.replace(/^-/, ""))}</strong>
          </>
        ) : (
          <small>Остаток после погашения неизвестен.</small>
        )}
        {data.status === "partial" && <small>Расчёт по неполному снимку капитала.</small>}
        {data.reason_codes.includes("mortgage_date_unconfirmed") && (
          <small>Подтверди остаток ипотеки на дату этого снимка.</small>
        )}
        {data.reason_codes.includes("mortgage_debt_overlap_unverified") && (
          <small>Проверь, не включена ли ипотека в прочие долги.</small>
        )}
        <small>
          Часть капитала может потребовать продажи бумаг, золота или закрытия вкладов. Сумма
          «Доступно сразу» учитывается отдельно.
        </small>
      </div>
      <div>
        <span>Продать по записанной оценке</span>
        <p>Оценка жилья − остаток ипотеки</p>
        <p>
          {housingMoney(data.estimated_value)} − {housingMoney(data.mortgage_balance)}
        </p>
        <span>От продажи после расчёта с банком</span>
        <strong className={sheet.amount}>{housingMoney(data.property_equity)}</strong>
        <small>
          До расходов по сделке и возможного налога. Точную сумму погашения уточни у банка.
        </small>
      </div>
      <div>
        <span>Общий чистый капитал</span>
        <strong className={sheet.amount}>{housingMoney(data.total_net_worth)}</strong>
        <small>
          Ликвидный капитал плюс стоимость жилья за вычетом ипотеки. При той же цене без издержек
          итог одинаков в обоих случаях.
        </small>
        {data.reason_codes.includes("duplicate_property_snapshot") && (
          <small>Проверь одноимённые объекты недвижимости.</small>
        )}
        {data.reason_codes.includes("property_equity_suspicious_jump") && (
          <small>Проверь резкое изменение оценки жилья.</small>
        )}
      </div>
    </div>
  );
}

function PropertyBlock({
  housing,
  capitalCoverage,
  mortgage,
  properties,
  ready,
  retry,
}: {
  mortgage: DashboardMortgage | null;
  housing?: HousingScenarios;
  capitalCoverage?: PortfolioSourceCoverage;
  properties: PropertySnapshot[];
  ready: boolean;
  retry: () => void;
}) {
  return (
    <SheetSection
      eyebrow="Отдельно от ликвидного капитала"
      id="capital-property-title"
      title="Недвижимость"
      help={
        <HelpTip label="Сравнение капитала и ипотеки">
          Недвижимость и ипотека не входят в ликвидный капитал. Положительная разница — капитала
          больше остатка ипотеки, отрицательная — меньше.
        </HelpTip>
      }
    >
      {!ready ? (
        <UiV2WidgetState retry={retry} />
      ) : housing ? (
        <HousingDetails data={housing} />
      ) : (
        <div className={capitalStyles.propertyTiles}>
          <div>
            <span>Стоимость недвижимости</span>
            {properties.map((property) => (
              <p key={property.id}>
                <span>{property.name}</span>
                <strong className={sheet.amount} title={money(property.estimated_value)}>
                  {whole(property.estimated_value)}
                </strong>
              </p>
            ))}
          </div>
          <div>
            <span>Остаток ипотеки по отчёту</span>
            <strong
              className={sheet.amount}
              title={mortgage ? money(mortgage.mortgage_balance) : undefined}
            >
              {whole(mortgage?.mortgage_balance)}
            </strong>
          </div>
          <div>
            <span>Покрытие ипотеки капиталом</span>
            <strong className={sheet.amount}>
              {mortgage && isZeroAmount(mortgage.mortgage_balance.amount)
                ? "ипотека закрыта"
                : formatPercent(mortgage?.coverage_pct, { digits: 1 })}
            </strong>
            <PortfolioCoverageNote coverage={capitalCoverage} />
            {mortgage?.gap && !isZeroAmount(mortgage.mortgage_balance.amount) ? (
              <small>
                <span>Разница: капитал − ипотека</span>{" "}
                <span data-tone={moneyTone(mortgage.gap)}>{wholeDelta(mortgage.gap)}</span>
              </small>
            ) : null}
          </div>
        </div>
      )}
    </SheetSection>
  );
}

export default function UiV2CapitalPage() {
  const [params, setParams] = useSearchParams();
  const filter = useMemo<HoldingFilter>(() => {
    const kind = params.get("holding_kind"),
      value = params.get("holding_value"),
      label = params.get("holding_label");
    if (
      ["holding_kind", "holding_value", "holding_label"].some(
        (key) => params.getAll(key).length !== 1,
      ) ||
      !value ||
      !label ||
      label.length > 80
    )
      return null;
    if (kind === "class" && /^[a-z_]+$/.test(value)) return { kind, value, label };
    if (kind === "risk_class" && isRiskAssetClass(value))
      return { kind, value, label: ASSET_CLASS_LABELS[value] };
    if (kind === "account" && (/^account:[1-9]\d*$/.test(value) || value === UNASSIGNED_CASH_KEY))
      return { kind, value, label };
    return null;
  }, [params]);

  const monthsQuery = useQuery({
    queryKey: queryKeys.months,
    queryFn: ({ signal }) => listMonths(signal),
  });
  const months = useMemo(() => sortReportingMonths(monthsQuery.data ?? []), [monthsQuery.data]);
  const latestClosed = latestClosedMonth(months);
  const month = selectedReport(months, params);
  const latest = month != null && month.id === latestClosed?.id;
  const closedId = month?.id ?? null;
  const closed = closedId !== null;
  const previous = months.find(
    (m) => m.status === "closed" && month && reportIndex(m) < reportIndex(month),
  );
  const previousClosedId = previous?.id ?? null;
  const location = useLocation();
  const { hash } = location;
  const showChange = hash === "#capital-change-title";
  const changeTab = showChange && isSectionEntry(location);
  const historicalChange = showChange && !latest;
  const comparisonQuery = useQuery({
    enabled: latest,
    queryKey: queryKeys.closedReportComparisonBasic,
    queryFn: ({ signal }) => getClosedReportComparison(signal, false),
  });
  const compositionQuery = useQuery({
    enabled: closed,
    queryKey: queryKeys.capitalComposition,
    queryFn: ({ signal }) => getCapitalComposition(signal),
  });
  const riskQuery = useQuery({
    enabled: closed,
    queryKey: queryKeys.riskAllocation(closedId, 5),
    queryFn: ({ signal }) => getRiskAllocation(closedId as number, 5, "v1", signal),
  });
  const dashboardQuery = useQuery({
    enabled: closed,
    queryKey: historicalChange ? queryKeys.dashboard(closedId) : queryKeys.dashboardBasic(closedId),
    queryFn: ({ signal }) => getDashboard(closedId as number, signal, historicalChange),
  });
  const cashQuery = useQuery({
    enabled: closed && !showChange,
    queryKey: queryKeys.cashBalances(closedId),
    queryFn: ({ signal }) => listCashBalances(closedId as number, signal),
  });
  const depositsQuery = useQuery({
    enabled: closed && !showChange,
    queryKey: queryKeys.deposits(closedId),
    queryFn: ({ signal }) => listDeposits(closedId as number, signal),
  });
  const positionsQuery = useQuery({
    enabled: closed && !showChange,
    queryKey: queryKeys.positions(closedId),
    queryFn: ({ signal }) => listPositions(closedId as number, undefined, signal),
  });
  const propertiesQuery = useQuery({
    enabled: closed && !showChange,
    queryKey: queryKeys.properties(closedId),
    queryFn: ({ signal }) => listProperties(closedId as number, signal),
  });
  const accountsQuery = useQuery({
    queryKey: queryKeys.accounts,
    queryFn: ({ signal }) => listAccounts(signal),
  });
  const instrumentsQuery = useQuery({
    enabled: !showChange,
    queryKey: queryKeys.instruments,
    queryFn: ({ signal }) => listInstruments({}, signal),
  });

  const monthsReady = isQueryReady(monthsQuery);
  const comparisonReady =
    latest &&
    isQueryReady(comparisonQuery) &&
    comparisonQuery.data?.comparison_basis === "latest_closed_to_previous_closed" &&
    comparisonQuery.data.current?.reporting_month_id === closedId &&
    (comparisonQuery.data.previous?.reporting_month_id ?? null) === previousClosedId;
  const history =
    compositionQuery.data?.points.filter((p) => month && reportIndex(p) <= reportIndex(month)) ??
    [];
  const snapshot = history.at(-1);
  const compositionReady =
    isQueryReady(compositionQuery) &&
    snapshot?.reporting_month_id === closedId &&
    snapshot.snapshot_date === month?.snapshot_date;
  const riskReady =
    isQueryReady(riskQuery) &&
    riskQuery.data?.reporting_month_id === closedId &&
    riskQuery.data.as_of_date === month?.snapshot_date;
  const dashboardReady =
    isQueryReady(dashboardQuery) && dashboardQuery.data?.month?.id === closedId;
  const accountsReady = isQueryReady(accountsQuery);
  const instrumentsReady = isQueryReady(instrumentsQuery);
  const capitalChangeQuery = useQuery({
    enabled: showChange && latest && monthsReady && comparisonReady,
    queryKey: queryKeys.closedReportComparison,
    queryFn: ({ signal }) => getClosedReportComparison(signal),
  });
  const change =
    comparisonReady &&
    isQueryReady(capitalChangeQuery) &&
    capitalChangeQuery.data?.comparison_basis === "latest_closed_to_previous_closed" &&
    capitalChangeQuery.data.current?.reporting_month_id === closedId &&
    (capitalChangeQuery.data.previous?.reporting_month_id ?? null) === previousClosedId &&
    capitalChangeQuery.data.capital_change?.reporting_month_id === closedId &&
    capitalChangeQuery.data.capital_change?.previous_reporting_month_id === previousClosedId
      ? capitalChangeQuery.data
      : undefined;
  const historical =
    historicalChange && dashboardReady ? dashboardQuery.data?.summary?.capital_change : null;
  const monthly =
    historical?.reporting_month_id === closedId &&
    historical.previous_reporting_month_id === previousClosedId
      ? historical
      : change?.capital_change;
  const loadingChange = historicalChange
    ? dashboardQuery.isFetching
    : comparisonQuery.isFetching || (comparisonReady && capitalChangeQuery.isFetching);
  const lastHash = useRef(hash);
  useEffect(() => {
    if (!monthsReady || (showChange && loadingChange)) return;
    if (showChange && !changeTab) {
      const heading = document.getElementById("capital-change-title");
      if (heading) {
        heading.tabIndex = -1;
        heading.focus({ preventScroll: true });
        heading.scrollIntoView?.({ block: "start" });
      }
    } else if (!hash && lastHash.current === "#capital-change-title") {
      document.getElementById("v2-main")?.scrollIntoView?.({ block: "start" });
    }
    lastHash.current = hash;
  }, [showChange, changeTab, loadingChange, hash, monthsReady]);

  const cashReady = isQueryReady(cashQuery) && rowsMatchMonth(cashQuery.data, closedId);
  const depositsReady = isQueryReady(depositsQuery) && rowsMatchMonth(depositsQuery.data, closedId);
  const positionsReady =
    isQueryReady(positionsQuery) && rowsMatchMonth(positionsQuery.data, closedId);
  const propertiesReady =
    isQueryReady(propertiesQuery) && rowsMatchMonth(propertiesQuery.data, closedId);

  const sources = [
    { title: "Счета", ready: accountsReady, query: accountsQuery },
    { title: "Справочник инструментов", ready: instrumentsReady, query: instrumentsQuery },
    { title: "Деньги", ready: cashReady, query: cashQuery },
    { title: "Вклады", ready: depositsReady, query: depositsQuery },
    { title: "Позиции", ready: positionsReady, query: positionsQuery },
  ];
  const comparison = comparisonReady ? comparisonQuery.data : undefined;
  const holdingRows = useMemo(
    () =>
      buildHoldingRows({
        accounts: accountsQuery.data ?? [],
        cash: accountsReady && cashReady ? (cashQuery.data ?? []) : [],
        deposits: accountsReady && depositsReady ? (depositsQuery.data ?? []) : [],
        instruments: instrumentsQuery.data ?? [],
        positions:
          accountsReady && instrumentsReady && positionsReady ? (positionsQuery.data ?? []) : [],
      }),
    [
      accountsQuery.data,
      accountsReady,
      cashReady,
      cashQuery.data,
      depositsReady,
      depositsQuery.data,
      instrumentsQuery.data,
      instrumentsReady,
      positionsQuery.data,
      positionsReady,
    ],
  );

  function resetFilter() {
    const next = new URLSearchParams(params);
    for (const key of ["holding_kind", "holding_label", "holding_value"]) next.delete(key);
    setParams(next, { replace: true, preventScrollReset: true });
  }
  let content: ReactNode;
  if (monthsQuery.isError) {
    content = (
      <UiV2WidgetState title="Не удалось загрузить" retry={() => void monthsQuery.refetch()} />
    );
  } else if (!monthsReady) {
    content = <UiV2Loading label="Проверяем последний закрытый отчёт…" />;
  } else if (!month && params.has("month")) {
    content = (
      <UiV2Notice title="Закрытый отчёт не найден">
        <Link to="/v2/reports">Все месяцы →</Link>
      </UiV2Notice>
    );
  } else if (!month) {
    content = (
      <UiV2Notice title="Закрой первый отчёт">
        <Link to="/v2/close">Закрой первый месяц →</Link>
      </UiV2Notice>
    );
  } else {
    const mortgage = dashboardReady ? (dashboardQuery.data?.mortgage ?? null) : null;
    const risk = riskReady ? riskQuery.data : undefined;
    const current = latest ? comparison?.current : compositionReady ? snapshot : null;
    content = (
      <div className={sheet.sheet}>
        {showChange ? (
          <PortfolioChange
            key={month.id}
            month={month}
            current={current}
            points={compositionReady ? history : []}
            risk={risk}
            comparison={change}
            previousId={previousClosedId}
            monthlyChange={monthly}
            failed={
              historicalChange
                ? dashboardQuery.isError
                : comparisonQuery.isError || capitalChangeQuery.isError
            }
            deltas={
              change?.asset_class_deltas ??
              (historicalChange && dashboardReady
                ? dashboardQuery.data?.asset_allocation_delta
                : undefined)
            }
            monthly={(basis) =>
              monthly && (
                <CapitalChange
                  current={month}
                  change={monthly}
                  basis={basis}
                  spending={change?.spending_context}
                />
              )
            }
            loading={loadingChange}
            retry={() =>
              void (
                historicalChange
                  ? dashboardQuery
                  : comparisonReady
                    ? capitalChangeQuery
                    : comparisonQuery
              ).refetch()
            }
          />
        ) : (
          <>
            <CapitalMetrics
              key={month.id}
              month={month}
              current={current}
              comparison={comparison}
              risk={risk}
              riskLoading={riskQuery.isFetching}
              depositsLoading={accountsQuery.isFetching || depositsQuery.isFetching}
              missingReserveDetails={!accountsReady || !depositsReady || !cashReady}
              positionsLoading={
                accountsQuery.isFetching || instrumentsQuery.isFetching || positionsQuery.isFetching
              }
              rows={holdingRows}
              loading={latest ? comparisonQuery.isFetching : compositionQuery.isFetching}
              retry={() => void (latest ? comparisonQuery : compositionQuery).refetch()}
            >
              <Composition
                snapshot={
                  <SnapshotAllocation
                    risk={risk}
                    coverage={current?.portfolio_source_coverage}
                    loading={riskQuery.isFetching}
                    retry={() => void riskQuery.refetch()}
                  />
                }
                assetClasses={compositionReady ? (compositionQuery.data?.asset_classes ?? []) : []}
                points={compositionReady ? history : []}
                ready={compositionReady}
                loading={compositionQuery.isFetching}
                retry={() => void compositionQuery.refetch()}
              />
            </CapitalMetrics>
            <HoldingsTable
              filter={filter}
              risk={risk}
              coverage={current?.portfolio_source_coverage}
              retryRisk={() => void riskQuery.refetch()}
              loading={riskQuery.isFetching || sources.some(({ query }) => query.isFetching)}
              errors={sources
                .filter(({ ready }) => !ready)
                .map(({ title, query }) => ({ title, retry: () => void query.refetch() }))}
              month={month}
              resetFilter={resetFilter}
              rows={holdingRows}
            />
            <div className={sheet.sectionActions}>
              <Link to={`/v2/close?month=${month.id}`}>Данные отчётного месяца →</Link>
              <Link to={`/v2/capital/allocation?month=${month.id}`}>
                Доли, выплаты и погашения →
              </Link>
            </div>
            {latest && accountsReady && (
              <CapitalDraftValuation months={months} accounts={accountsQuery.data ?? []} />
            )}
            {propertiesQuery.isError ||
            (propertiesReady && (propertiesQuery.data?.length ?? 0) > 0) ? (
              <PropertyBlock
                housing={dashboardReady ? dashboardQuery.data?.housing : undefined}
                mortgage={mortgage}
                capitalCoverage={
                  dashboardReady ? dashboardQuery.data?.kpis?.portfolio_source_coverage : undefined
                }
                properties={propertiesReady ? (propertiesQuery.data ?? []) : []}
                ready={propertiesReady}
                retry={() => void propertiesQuery.refetch()}
              />
            ) : null}
          </>
        )}
      </div>
    );
  }

  return (
    <UiV2Shell
      active="capital"
      busy={!monthsReady}
      loadMonthStatus={!monthsQuery.isPending}
      workingStatus={closedMonthStatus(months[0], monthsReady && !monthsQuery.isStale)}
      header={<PortfolioTitle month={monthsReady ? month : null} months={months} />}
    >
      {content}
      {monthsReady && accountsReady && !latestClosed ? (
        <CapitalDraftValuation months={months} accounts={accountsQuery.data ?? []} />
      ) : null}
    </UiV2Shell>
  );
}
