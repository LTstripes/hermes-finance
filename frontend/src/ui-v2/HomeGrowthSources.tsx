import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { getClosedReportComparison } from "../api/analytics";
import type { ClosedReportComparison } from "../api/types";
import { HelpTip } from "../components/ui";
import { lastDayOfMonth } from "../lib/period";
import { capitalUnavailable } from "../lib/portfolioCoverage";
import { queryKeys } from "../queryClient";
import { reportIndex } from "./monthSelection";
import styles from "./UiV2Home.module.css";
import { isQueryReady } from "./UiV2StateBlocks";
import { moneyDeltaText, moneyTone, moneyWholeDeltaText as delta } from "./valueFormat";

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

export function HomeGrowthSources({
  comparison,
  growth,
}: {
  comparison: ClosedReportComparison;
  growth: NonNullable<ReturnType<typeof useHomeGrowthSources>>;
}) {
  const { query, adjacent, painted } = growth;
  if (!adjacent)
    return <p className={styles.note}>Для разбивки нужны снимки на конец двух соседних месяцев.</p>;
  if (!painted || query.isFetching)
    return (
      <p className={styles.note} role="status">
        Уточняем причины изменения…
      </p>
    );

  const full = isQueryReady(query) ? query.data : undefined;
  const change = full?.capital_change;
  const flow = change?.flow_breakdown;
  const sources = full?.growth_sources;
  if (
    !change ||
    full?.availability !== "available" ||
    full?.comparison_basis !== comparison.comparison_basis ||
    full.current?.reporting_month_id !== comparison.current?.reporting_month_id ||
    full.previous?.reporting_month_id !== comparison.previous?.reporting_month_id ||
    change.reporting_month_id !== comparison.current?.reporting_month_id ||
    change.previous_reporting_month_id !== comparison.previous?.reporting_month_id ||
    full.current?.snapshot_date !== comparison.current?.snapshot_date ||
    full.previous?.snapshot_date !== comparison.previous?.snapshot_date ||
    (flow &&
      (change.period_end !== comparison.current?.snapshot_date ||
        flow.start.amount !== comparison.previous?.liquid_capital_net?.amount ||
        flow.end.amount !== comparison.current?.liquid_capital_net?.amount))
  )
    return (
      <p className={styles.returnsRetry}>
        Разбивка временно недоступна.{" "}
        <button type="button" onClick={() => void query.refetch()}>
          Повторить
        </button>
      </p>
    );
  if (!sources || flow?.basis !== "monthly_flow_v1" || !flow.investment_valuation_difference)
    return <p className={styles.note}>Нет разбивки за месяц.</p>;

  const market = flow.investment_market_change;
  const gold = flow.physical_gold_revaluation;
  const basis = flow.investment_valuation_difference;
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

  return (
    <div className={styles.growth}>
      <dl>
        <dt>
          Накопления{" "}
          <HelpTip label="Как разделены накопления и инвестиции">
            Накопления — доходы без пассивных выплат минус внесённые расходы. Переводы между своими
            счетами не влияют на итог. Инвестиции включают учтённый пассивный доход, в том числе
            проценты по вкладам, изменение стоимости брокерских счетов без повторного учёта выплат и
            переоценку золота.
          </HelpTip>
        </dt>
        <dd
          title={moneyDeltaText(sources.personal_savings)}
          data-tone={moneyTone(sources.personal_savings)}
        >
          {delta(sources.personal_savings)}
        </dd>
        <dt>Инвестиции и пассивный доход</dt>
        <dd
          title={unknown ? undefined : moneyDeltaText(investments)}
          data-tone={moneyTone(investments)}
        >
          {unknown ? "—" : delta(investments)}
        </dd>
        {moneyTone(basis.known_subtotal) !== "neutral" ? (
          <>
            <dt>Разница оценки</dt>
            <dd title={moneyDeltaText(basis.known_subtotal)}>{delta(basis.known_subtotal)}</dd>
          </>
        ) : null}
        {moneyTone(flow.unexplained) !== "neutral" ? (
          <>
            <dt>Не объяснено</dt>
            <dd title={moneyDeltaText(flow.unexplained)}>{delta(flow.unexplained)}</dd>
          </>
        ) : null}
      </dl>
      {partial || estimate ? (
        <p className={styles.note}>
          {unknown
            ? "Результат инвестиций неизвестен"
            : partial
              ? "Известная часть результата инвестиций"
              : "Инвестиции по оценке из выписок"}
          {partial && estimate ? " · по оценке" : ""}.
          {missing.length ? ` Нет переоценки ${missing.join(" и ")}.` : ""}
        </p>
      ) : null}
    </div>
  );
}
