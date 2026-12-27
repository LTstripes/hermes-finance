import { useQuery } from "@tanstack/react-query";
import { Fragment, useEffect, useState, type ReactNode } from "react";
import { CapitalFlowCheck } from "./CapitalFlowCheck";
import { HomeCapitalStrip } from "./HomeCapitalStrip";
import { CapitalScope, HomeSavingsInputs } from "./CapitalContributions";
import { Link } from "react-router";
import { useDiaryBasis } from "./DiaryBasis";
import { goldGaps } from "./capitalPerformanceCopy";
import { monthPath, validMonth } from "./spending/common";

import { listAccounts } from "../api/accounts";
import { getClosedReportComparison } from "../api/analytics";
import type { CapitalChangeComponent, ClosedReportComparison } from "../api/types";
import { monthReturnsPath } from "./returns/monthLink";
import { HelpTip } from "../components/ui";
import { lastDayOfMonth } from "../lib/period";
import { capitalUnavailable } from "../lib/portfolioCoverage";
import { queryKeys } from "../queryClient";
import { reportIndex } from "./monthSelection";
import styles from "./UiV2Home.module.css";
import { isQueryReady } from "./UiV2StateBlocks";
import { moneyDeltaText as delta, moneyTone } from "./valueFormat";

/** Keep the observer on Home across Refresh, even while the hero is temporarily hidden. */
export function useHomeGrowthSources(comparison: ClosedReportComparison | undefined) {
  const current = comparison?.current;
  const previous = comparison?.previous;
  const comparable =
    !!current &&
    !!previous &&
    !!comparison.liquid_capital_net_delta &&
    !capitalUnavailable(current.portfolio_source_coverage) &&
    !capitalUnavailable(comparison.liquid_capital_net_delta_coverage);
  const adjacent =
    comparable &&
    reportIndex(current) - reportIndex(previous) === 1 &&
    [current, previous].every(
      (point) => point.snapshot_date === lastDayOfMonth(point.year, point.month),
    );
  const [painted, setPainted] = useState(false);
  useEffect(() => {
    if (!adjacent || painted) return;
    // Give the main figures a paint first. A quick departure starts no extra request.
    let frame = requestAnimationFrame(() => {
      frame = requestAnimationFrame(() => setPainted(true));
    });
    return () => cancelAnimationFrame(frame);
  }, [adjacent, painted]);
  const query = useQuery({
    enabled: adjacent && painted,
    queryKey: queryKeys.closedReportComparison,
    queryFn: ({ signal }) => getClosedReportComparison(signal),
  });
  return comparable ? { query, adjacent, painted } : null;
}

function InvestmentLinks({ month }: { month: { year: number; month: number } }) {
  return (
    <>
      <Link to={monthReturnsPath(month)} className={styles.link}>
        Доходность за этот месяц →
      </Link>
      {" · "}
      <Link to={monthReturnsPath(month, true)} className={styles.link}>
        Брокерские счета по выпискам →
      </Link>
    </>
  );
}

function InvestmentDetails({
  rows,
  month,
}: {
  rows: { label: string; item: CapitalChangeComponent["items"][number] }[];
  month: { year: number; month: number };
}) {
  const [open, setOpen] = useState(false);
  const accounts = useQuery({
    queryKey: queryKeys.accounts,
    queryFn: ({ signal }) => listAccounts(signal),
    enabled: open,
  });
  return (
    <details className={styles.growthDetails} onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary>Расчёт по счетам</summary>
      {open && (
        <>
          {rows.map(({ label, item }) => {
            const name = accounts.data?.find((a) => a.id === item.account_id)?.name;
            return (
              <p key={`${label}-${item.account_id}-${item.instrument_id}`}>
                <strong>
                  {name || (accounts.isLoading ? "Загружаем счёт…" : "Название недоступно")}
                </strong>
                {" · "}
                {label}
                {" · "}
                {item.amount
                  ? delta(item.amount)
                  : item.unavailable_hint ||
                    item.reason_codes.map((code) => goldGaps.get(code)).find(Boolean) ||
                    "Нет данных"}
                {item.amount &&
                  item.reason_codes.includes("capital_investment_source_estimate") &&
                  " · по оценке"}
              </p>
            );
          })}
          <InvestmentLinks month={month} />
        </>
      )}
    </details>
  );
}

export function HomeGrowthSources({
  comparison,
  growth,
}: {
  comparison: ClosedReportComparison;
  growth: NonNullable<ReturnType<typeof useHomeGrowthSources>>;
}) {
  const { query, adjacent, painted } = growth;
  const context = query.data?.spending_context;
  const diary =
    context && context.month === comparison.current?.snapshot_date.slice(0, 7) ? context : null;
  const { controls, adjusted } = useDiaryBasis(diary);
  if (!comparison.current) return null;
  const props = { current: comparison.current, previous: comparison.previous, comparison };
  const status = (message: ReactNode) => <HomeCapitalStrip {...props} message={message} />;
  if (!adjacent)
    return status(<span>Для разбивки нужны снимки на конец двух соседних месяцев.</span>);
  if (!painted || query.isFetching)
    return status(
      <p className={styles.note} role="status">
        Уточняем причины изменения…
      </p>,
    );

  const full = isQueryReady(query) ? query.data : undefined;
  const change = full?.capital_change;
  const flow = change?.flow_breakdown;
  const sources = full?.growth_sources;
  // A lifecycle change can remove the previous report and the bridge together.
  // Retrying only the full read would leave the compact comparison stale.
  if (
    full &&
    (full.availability !== "available" ||
      full.comparison_basis !== comparison.comparison_basis ||
      full.current?.reporting_month_id !== comparison.current?.reporting_month_id ||
      full.previous?.reporting_month_id !== comparison.previous?.reporting_month_id ||
      full.current?.snapshot_date !== comparison.current?.snapshot_date ||
      full.previous?.snapshot_date !== comparison.previous?.snapshot_date ||
      (change &&
        (change.reporting_month_id !== comparison.current?.reporting_month_id ||
          change.previous_reporting_month_id !== comparison.previous?.reporting_month_id)) ||
      (flow &&
        (change?.period_end !== comparison.current?.snapshot_date ||
          flow.start.amount !== comparison.previous?.liquid_capital_net?.amount ||
          flow.end.amount !== comparison.current?.liquid_capital_net?.amount)))
  )
    return status(
      <p className={styles.note}>Данные отчётов не совпадают. Нажми «Обновить» вверху страницы.</p>,
    );
  if (!full || !change)
    return status(
      <p className={styles.returnsRetry}>
        Разбивка временно недоступна.{" "}
        <button type="button" onClick={() => void query.refetch()}>
          Повторить
        </button>
      </p>,
    );
  if (!sources || flow?.basis !== "monthly_flow_v1" || !flow.investment_valuation_difference)
    return status(<span>Нет разбивки за месяц.</span>);

  const market = flow.investment_market_change;
  const gold = flow.physical_gold_revaluation;
  const basis = flow.investment_valuation_difference;
  const knownBasis =
    basis.amount ??
    (basis.items.some((item) => item.amount !== null) ? basis.known_subtotal : null);
  const savings = adjusted?.adjusted_personal_savings ?? sources.personal_savings;
  const residual = adjusted?.adjusted_unexplained ?? flow.unexplained;
  const passive = sources.passive_income_in_flow;
  const valuation = (component: CapitalChangeComponent) =>
    component.amount ??
    (component.items.some((item) => item.amount !== null) ? component.known_subtotal : null);
  const investments = sources.investment_and_passive_income_known_subtotal;
  const missing = [
    market.amount === null &&
      (market.items.some((item) => item.amount !== null)
        ? "части брокерских счетов"
        : "брокерских счетов"),
    gold.amount === null && "физического золота",
  ].filter(Boolean);
  const partial =
    missing.length > 0 || change.reason_codes.includes("capital_endpoint_coverage_partial");
  const unknown =
    partial &&
    moneyTone(investments) === "neutral" &&
    ![...market.items, ...gold.items].some((item) => item.amount !== null);
  const estimate = market.reason_codes.includes("capital_investment_source_estimate");
  const rows = [
    ...market.items.map((item) => ({ label: "рынок", item })),
    ...basis.items.map((item) => ({ label: "разница оценки", item })),
    ...gold.items.map((item) => ({ label: "золото", item })),
  ];

  return (
    <HomeCapitalStrip
      {...props}
      partial={partial}
      estimate={estimate}
      diary={!!adjusted}
      savings={savings}
      assets={unknown ? null : investments}
      residual={residual}
    >
      <div className={styles.growth}>
        {controls}
        {comparison.previous && comparison.liquid_capital_net_delta && (
          <HomeSavingsInputs
            current={comparison.current}
            previous={comparison.previous}
            change={comparison.liquid_capital_net_delta}
            savings={savings}
            assets={investments}
            residual={residual}
            diary={!!adjusted}
          />
        )}
        <dl aria-live="polite">
          <dt>
            Накопления{" "}
            <HelpTip label="Как разделены накопления и инвестиции">
              Личные накопления — доходы без пассивных выплат минус расходы. Переводы между своими
              счетами и откладывание денег не меняют капитал.
            </HelpTip>
          </dt>
          <dd data-tone={moneyTone(savings)}>{delta(savings)}</dd>
          {passive ? (
            <>
              <dt>От активов{partial && " · известная часть"}</dt>
              <dd data-tone={moneyTone(investments)}>{unknown ? "—" : delta(investments)}</dd>
              <dt className={styles.growthPart}>Учтённый пассивный доход</dt>
              <dd data-tone={moneyTone(passive)}>{delta(passive)}</dd>
              {[
                { label: "Золото за месяц", component: gold },
                { label: "Брокерские счета без выплат", component: market },
              ].map(({ label, component }) => {
                const value = valuation(component);
                if (component.amount && !component.items.length && moneyTone(value) === "neutral")
                  return null;
                return (
                  <Fragment key={label}>
                    <dt className={styles.growthPart}>
                      {label}
                      {!component.amount && value && " · известная часть"}
                    </dt>
                    <dd data-tone={moneyTone(value)}>{delta(value, "—")}</dd>
                  </Fragment>
                );
              })}
            </>
          ) : (
            <>
              <dt>Инвестиции и пассивный доход</dt>
              <dd data-tone={moneyTone(investments)}>{unknown ? "—" : delta(investments)}</dd>
            </>
          )}
          {basis.amount === null || moneyTone(basis.amount) !== "neutral" ? (
            <>
              <dt>
                Разница оценки
                {basis.amount === null && (knownBasis ? " · известная часть" : " · нет данных")}
              </dt>
              <dd>{delta(knownBasis, "—")}</dd>
            </>
          ) : null}
          {moneyTone(residual) !== "neutral" ? (
            <>
              <dt>Не объяснено</dt>
              <dd>{delta(residual)}</dd>
            </>
          ) : null}
          <dt className={styles.growthTotal}>
            Изменение капитала
            {change.reason_codes.includes("capital_endpoint_coverage_partial") &&
              " · известная часть"}
          </dt>
          <dd
            className={styles.growthTotal}
            data-tone={moneyTone(comparison.liquid_capital_net_delta)}
          >
            {delta(comparison.liquid_capital_net_delta, "—")}
          </dd>
        </dl>
        <CapitalScope />
        {diary && (adjusted || diary.status !== "available") ? (
          <p className={styles.note}>
            {adjusted
              ? `Разница расходов ${delta(adjusted.expense_delta)}. ${diary.partial ? "Неполный период. " : ""}Капитал прежний.`
              : diary.status === "pending"
                ? "В дневнике есть платежи в обработке."
                : "В дневнике есть спорные расходы."}{" "}
            {validMonth(diary.month) && (
              <Link className={styles.link} to={monthPath(diary.month)}>
                К расходам
              </Link>
            )}
          </p>
        ) : null}
        {partial || estimate ? (
          <p className={styles.note}>
            {passive && missing.length ? (
              `Переоценка ${missing.join(" и ")} учтена не полностью. Остаток может включать эту разницу.`
            ) : (
              <>
                {unknown
                  ? "Результат инвестиций неизвестен"
                  : partial
                    ? "Известная часть результата инвестиций"
                    : "Инвестиции по оценке из выписок"}
                {partial && estimate ? " · по оценке" : ""}.
                {missing.length ? ` Нет переоценки ${missing.join(" и ")}.` : ""}
              </>
            )}
          </p>
        ) : null}
        {flow.reconciliation ? (
          <CapitalFlowCheck check={flow.reconciliation}>
            {rows.length > 0 && full.current && <InvestmentLinks month={full.current} />}
          </CapitalFlowCheck>
        ) : (
          rows.length > 0 && full.current && <InvestmentDetails rows={rows} month={full.current} />
        )}
      </div>
    </HomeCapitalStrip>
  );
}
