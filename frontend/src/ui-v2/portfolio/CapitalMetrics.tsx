import { useQuery } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";
import { Link } from "react-router";
import { getSavingsAtDate } from "../../api/incomeRoutes";
import type { RiskAllocationResponse } from "../../api/riskAllocation";
import type {
  CapitalCompositionPoint,
  ClosedReportComparison,
  PortfolioSourceCoverage,
  ReportingMonth,
} from "../../api/types";
import { MissingAccountNames, PortfolioCoverageNote } from "../../components/PortfolioCoverageNote";
import { SidePanel } from "../../components/ui/SidePanel";
import { formatDate, formatMonth, formatPercent } from "../../lib/format";
import { toKopecks } from "../../lib/money";
import { capitalUnavailable } from "../../lib/portfolioCoverage";
import { unsupportedMetricReason } from "../../lib/riskSupportCopy";
import { availableReserve, savedKopecks, type SavingRecord } from "../availableReserve";
import { TopPositions } from "../CapitalAllocationSheet";
import { allocationBasis, holdingReturnsNavigation, type HoldingRow } from "../capitalHoldings";
import { MetricStrip } from "../MetricStrip";
import sheet from "../ReportSheet.module.css";
import { isQueryReady, UiV2Loading, UiV2WidgetState } from "../UiV2StateBlocks";
import { moneyText, moneyTone } from "../valueFormat";
import { wholeMoneyText as whole, wholeMoneyDeltaText as delta } from "../wholeMoney";
import { kopecks } from "./investmentPresentation";
import styles from "./Portfolio.module.css";

const dative = [
  "январю",
  "февралю",
  "марту",
  "апрелю",
  "маю",
  "июню",
  "июлю",
  "августу",
  "сентябрю",
  "октябрю",
  "ноябрю",
  "декабрю",
];

function excludedReason(row: SavingRecord) {
  if (row.state === "multiple") return "На счёте несколько вкладов, условия не сопоставлены";
  if (row.state === "check_rollover") return "Нужно подтвердить продление вклада";
  if (row.state === "redeemed") return "Договор погашен, условия остатка неизвестны";
  if (row.purpose === "unknown") return "Назначение не подтверждено";
  if (row.access === "unknown") return "Доступность денег не подтверждена";
  if (row.purpose === "goal") return "Отложено на цель";
  if (row.access !== "immediate") return "Доступ к деньгам ограничен";
  if (row.purpose === "obligation") return "На дату снимка не подтверждена сумма обязательства";
  return "Свободный остаток не подтверждён";
}

const savedMoney = (value: string | number | null | undefined) =>
  kopecks(savedKopecks(value)?.toString(), false, true);

function incomplete(coverage?: PortfolioSourceCoverage | null) {
  return (
    coverage != null &&
    (coverage.status !== "complete" ||
      coverage.source_account_financial_coverage?.status === "partial")
  );
}

export function CapitalMetrics({
  month,
  current,
  comparison,
  loading,
  retry,
  risk,
  riskLoading,
  depositsLoading,
  missingReserveDetails,
  positionsLoading,
  rows,
  children,
}: {
  month: ReportingMonth;
  current?: CapitalCompositionPoint | null;
  comparison?: ClosedReportComparison;
  loading: boolean;
  retry: () => void;
  risk?: RiskAllocationResponse;
  riskLoading: boolean;
  depositsLoading: boolean;
  missingReserveDetails: boolean;
  positionsLoading: boolean;
  rows: HoldingRow[];
  children: ReactNode;
}) {
  const [panel, setPanel] = useState<"capital" | "reserve" | "largest" | null>(null);
  const savings = useQuery({
    queryKey: ["income-reserve", month.id],
    queryFn: ({ signal }) => getSavingsAtDate(month.id, signal),
    retry: false,
  });
  const savingsReady = isQueryReady(savings) && savings.data?.as_of === month.snapshot_date;
  const reserve = availableReserve(savingsReady ? savings.data : undefined);
  const depositName = (row: SavingRecord) =>
    rows.find(
      (r) =>
        r.kind === "deposit" &&
        r.key === `deposit-${row.deposit_id}` &&
        r.accountId === row.account_id,
    )?.name ?? "Сбережения без названия";
  const parts = reserve.items;
  const cash = rows.filter((r) => r.kind === "cash");
  const top = risk?.top_positions;
  const reason = top ? unsupportedMetricReason(top.support.status, top.support.reason_codes) : null;
  const first = reason ? null : top?.items[0];
  const basis =
    risk &&
    allocationBasis(
      risk.allocation_by_asset_class,
      risk.portfolio_source_coverage,
      current?.portfolio_source_coverage,
    );
  const showTopShares = !!(
    basis?.positive &&
    !basis.partial &&
    top?.denominator &&
    toKopecks(top.denominator.amount) > 0n
  );
  const difference = comparison?.liquid_capital_net_delta;
  const previous = comparison?.previous;
  const unavailable = capitalUnavailable(current?.portfolio_source_coverage);
  const showDelta =
    difference != null &&
    previous &&
    !unavailable &&
    !capitalUnavailable(comparison?.liquid_capital_net_delta_coverage);
  const partial = incomplete(current?.portfolio_source_coverage);
  const previousCoverage = previous?.portfolio_source_coverage;
  const partialChange =
    showDelta &&
    (incomplete(previousCoverage) ||
      (!partial && incomplete(comparison?.liquid_capital_net_delta_coverage)));
  const datedLater =
    current?.portfolio_source_coverage?.reason_codes.includes("future_dated_valuation");
  const details = (name: NonNullable<typeof panel>, enabled: boolean) =>
    enabled ? { icon: <span aria-hidden="true">›</span>, onSelect: () => setPanel(name) } : {};
  const pendingNames = depositsLoading && (parts.length > 0 || reserve.excluded.length > 0);
  return (
    <>
      <MetricStrip
        label="Главные показатели капитала"
        items={[
          {
            label: "Ликвидный капитал",
            ...details("capital", !!current),
            value: current ? (
              <span
                data-testid="capital-net"
                title={unavailable ? undefined : moneyText(current.liquid_capital_net)}
              >
                {unavailable ? "—" : whole(current.liquid_capital_net, "—")}
              </span>
            ) : loading ? (
              "…"
            ) : (
              "—"
            ),
            note: (
              <>
                {partial && <span className={styles.badge}>Известная часть</span>}
                {showDelta ? (
                  <>
                    <span className={styles.numeric} data-tone={moneyTone(difference)}>
                      {delta(difference)}
                    </span>{" "}
                    к {dative[previous.month - 1]} {previous.year}
                  </>
                ) : (
                  "Активы за вычетом долгов"
                )}
              </>
            ),
          },
          {
            label: "Доступно сразу",
            ...details("reserve", savingsReady && !pendingNames),
            value: savings.isFetching ? "…" : kopecks(reserve.known?.toString(), false),
            note: savings.isFetching ? (
              "Загружаем резерв…"
            ) : !savingsReady ? (
              <>
                <span role="alert">Не удалось загрузить резерв</span>
                <button
                  type="button"
                  className={styles.action}
                  onClick={() => void savings.refetch()}
                >
                  Повторить
                </button>
              </>
            ) : pendingNames ? (
              "Загружаем состав резерва…"
            ) : (
              <>
                {reserve.partial && reserve.known != null && (
                  <span className={styles.badge}>Частично</span>
                )}
                {reserve.known == null
                  ? "Нет подтверждённого остатка"
                  : parts.length > 0 && parts.length <= 2
                    ? parts.map((p) => depositName(p.row)).join(" · ")
                    : "Свободный резерв после обязательств"}
              </>
            ),
          },
          {
            label: "Крупнейшая позиция",
            ...details("largest", !!risk && !positionsLoading),
            value: riskLoading ? (
              "…"
            ) : !first ? (
              "—"
            ) : showTopShares ? (
              formatPercent(first.share_pct, { digits: 1, share: true })
            ) : (
              <span title={moneyText(first.amount)}>{whole(first.amount)}</span>
            ),
            note: (
              <span data-testid="capital-top-summary">
                {riskLoading ? (
                  "Загружаем позиции…"
                ) : !risk ? (
                  "Рейтинг временно недоступен"
                ) : first && top ? (
                  <>
                    {basis?.partial && <span className={styles.badge}>Известная часть</span>}{" "}
                    {first.short_name ?? first.label} ·{" "}
                    {showTopShares
                      ? `топ-${top.top_n} занимают ${formatPercent(top.top_share_pct, { digits: 1, share: true })} ликвидных активов`
                      : "доли неизвестны"}
                    . Без вкладов и денег в рейтинге.
                  </>
                ) : (
                  (reason ?? "Нет данных о позициях")
                )}
              </span>
            ),
          },
        ]}
      >
        {!current &&
          (loading ? (
            <UiV2Loading label="Загружаем показатели…" />
          ) : (
            <UiV2WidgetState retry={retry} />
          ))}
        {current && (partial || partialChange || datedLater) && (
          <details className={styles.coverage}>
            <summary>
              {unavailable
                ? "Недостаточно данных о капитале"
                : partial
                  ? showDelta
                    ? "Капитал и изменение известны частично"
                    : "Капитал известен частично"
                  : partialChange
                    ? "Изменение известно частично"
                    : "Уточнение даты оценки"}
            </summary>
            <PortfolioCoverageNote coverage={current.portfolio_source_coverage} month={current} />
            {partialChange && previous && (
              <p className={sheet.gapNote} data-testid="capital-delta-partial">
                {partial
                  ? `Изменение посчитано по известным записям: не хватает данных в отчётах за ${formatMonth(current.year, current.month)} и ${formatMonth(previous.year, previous.month)}`
                  : `Изменение посчитано по известным записям: в отчёте за ${formatMonth(previous.year, previous.month)} не хватает данных`}
                {previousCoverage?.reason_codes.includes("active_account_snapshot_missing") && (
                  <>
                    {", "}
                    {previousCoverage.missing_account_ids.length > 1
                      ? "нет снимков счетов"
                      : "нет снимка счёта"}
                    <MissingAccountNames ids={previousCoverage.missing_account_ids} />
                  </>
                )}
                .
              </p>
            )}
          </details>
        )}
        {children}
      </MetricStrip>
      <SidePanel
        open={panel !== null}
        title={
          panel === "capital"
            ? "Ликвидный капитал"
            : panel === "reserve"
              ? "Доступно сразу"
              : "Крупнейшие позиции"
        }
        onClose={() => setPanel(null)}
      >
        <div className={styles.lines}>
          <strong>Снимок на {formatDate(month.snapshot_date)}</strong>
          {panel === "capital" && current && (
            <>
              <dl className={styles.facts}>
                <div>
                  <dt>Ликвидные активы</dt>
                  <dd data-testid="capital-assets" title={moneyText(current.liquid_assets_total)}>
                    {whole(current.liquid_assets_total, "—")}
                  </dd>
                </div>
                <div>
                  <dt>Включённые обязательства</dt>
                  <dd data-testid="capital-debts" title={moneyText(current.included_debts)}>
                    −{whole(current.included_debts)}
                  </dd>
                </div>
                <div>
                  <dt>Ликвидный капитал</dt>
                  <dd>{unavailable ? "—" : whole(current.liquid_capital_net, "—")}</dd>
                </div>
              </dl>
              <p>
                Ликвидные активы минус включённые обязательства = ликвидный капитал. Жильё и ипотека
                в ликвидный капитал не входят.
              </p>
              <Link to={`/v2/capital?month=${month.id}#capital-change-title`}>
                Объяснить изменение →
              </Link>
            </>
          )}
          {panel === "reserve" &&
            !savingsReady &&
            (savings.isFetching ? (
              <UiV2Loading label="Загружаем резерв…" />
            ) : (
              <UiV2WidgetState retry={() => void savings.refetch()} />
            ))}
          {panel === "reserve" && savingsReady && (
            <>
              <p>
                Учитываются сбережения со свободным доступом за вычетом подтверждённых обязательств.
              </p>
              {missingReserveDetails && <p>Список счетов и денежных остатков пока неполный.</p>}
              <dl className={styles.facts}>
                {parts.map(({ row, obligation, amount }) => (
                  <div key={row.deposit_id}>
                    <dt>
                      {depositName(row)}
                      <small>
                        {obligation ? (
                          <>
                            Остаток {savedMoney(row.balance_kopecks)} ·{" "}
                            {row.obligation_kopecks != null
                              ? `обязательство ${savedMoney(row.obligation_kopecks)}`
                              : "учтено после обязательств"}
                          </>
                        ) : (
                          "Свободный резерв"
                        )}
                      </small>
                    </dt>
                    <dd>{kopecks(amount.toString(), false, true)}</dd>
                  </div>
                ))}
                <div>
                  <dt>
                    {reserve.known == null
                      ? "Нет подтверждённого остатка"
                      : reserve.partial
                        ? "Известная часть"
                        : "Доступно"}
                  </dt>
                  <dd>{kopecks(reserve.known?.toString(), false, true)}</dd>
                </div>
              </dl>
              {(reserve.excluded.length > 0 || cash.length > 0) && (
                <>
                  <h3>Не вошло в резерв</h3>
                  <dl className={styles.facts}>
                    {reserve.excluded.map((row) => (
                      <div key={row.deposit_id}>
                        <dt>
                          {depositName(row)}
                          <small>{excludedReason(row)}</small>
                        </dt>
                        <dd>{savedMoney(row.balance_kopecks)}</dd>
                      </div>
                    ))}
                    {cash.map((row) => (
                      <div key={row.key}>
                        <dt>
                          {row.name}
                          <small>Денежный остаток вне сбережений</small>
                        </dt>
                        <dd>{moneyText(row.amount)}</dd>
                      </div>
                    ))}
                  </dl>
                </>
              )}
              <p>
                Стоимость инвестиций в резерв не входит. Недвижимость и ипотека учитываются
                отдельно.
              </p>
              <Link to={`/v2/close?month=${month.id}&panel=assets`}>Проверить активы →</Link>
            </>
          )}
          {panel === "largest" && (
            <>
              <p>
                Рейтинг исключает вклады и деньги.{" "}
                {showTopShares
                  ? "Доля каждой позиции показана от всех ликвидных активов до вычета долгов."
                  : basis?.partial
                    ? "Полная база долей неизвестна. Показаны суммы по подтверждённым счетам."
                    : "Нет суммы для расчёта долей."}
              </p>
              <TopPositions
                metric={top}
                showShares={showTopShares}
                renderLabel={(item) => {
                  const row = rows.find(
                    (r) =>
                      r.kind === "position" &&
                      r.key === `position-${item.position_id}` &&
                      r.accountId === item.account_id &&
                      r.instrumentId === item.instrument_id,
                  );
                  const href = row
                    ? holdingReturnsNavigation(row, `/v2/capital?month=${month.id}`).href
                    : null;
                  return href ? (
                    <Link to={href}>{row?.name}</Link>
                  ) : (
                    (item.short_name ?? item.label)
                  );
                }}
              />
              <Link to={`/v2/capital/allocation?month=${month.id}`}>
                Доли, выплаты и погашения →
              </Link>
            </>
          )}
        </div>
      </SidePanel>
    </>
  );
}
