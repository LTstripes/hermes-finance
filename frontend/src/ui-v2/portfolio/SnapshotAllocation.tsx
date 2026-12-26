import { useSearchParams } from "react-router";
import type { RiskAllocationResponse } from "../../api/riskAllocation";
import type { PortfolioSourceCoverage } from "../../api/types";
import { useChartSelection } from "../../components/charts/ChartSelection";
import { formatDate, formatPercent } from "../../lib/format";
import { toKopecks } from "../../lib/money";
import { ASSET_CLASS_LABELS, unsupportedMetricReason } from "../../lib/riskSupportCopy";
import { RISK_CLASS_COLORS } from "../CapitalAllocationSheet";
import { allocationBasis } from "../capitalHoldings";
import sheet from "../ReportSheet.module.css";
import styles from "../UiV2Capital.module.css";
import { UiV2Loading, UiV2WidgetState } from "../UiV2StateBlocks";
import { moneyText } from "../valueFormat";
import { wholeMoneyText as whole } from "../wholeMoney";

export function SnapshotAllocation({
  risk,
  coverage,
  loading,
  retry,
}: {
  risk?: RiskAllocationResponse;
  coverage?: PortfolioSourceCoverage;
  loading: boolean;
  retry: () => void;
}) {
  if (loading) return <UiV2Loading label="Загружаем состав на дату…" />;
  if (!risk) return <UiV2WidgetState retry={retry} />;
  const { support } = risk.allocation_by_asset_class;
  const unsupported = unsupportedMetricReason(support.status, support.reason_codes);
  if (unsupported) return <UiV2WidgetState title={unsupported} />;
  return <AllocationLegend risk={risk} coverage={coverage} />;
}

function AllocationLegend({
  risk,
  coverage,
}: {
  risk: RiskAllocationResponse;
  coverage?: PortfolioSourceCoverage;
}) {
  const [params, setParams] = useSearchParams();
  const metric = risk.allocation_by_asset_class;
  const { denominator } = metric;
  const { positive, partial, covered } = allocationBasis(
    metric,
    risk.portfolio_source_coverage,
    coverage,
  );
  const items = metric.items.filter((item) => toKopecks(item.amount.amount) !== 0n);
  const { bind, active, id, dismiss } = useChartSelection(items.map((item) => item.key));
  const ring =
    covered &&
    denominator &&
    metric.covered_amount &&
    toKopecks(metric.covered_amount.amount) === toKopecks(denominator.amount) &&
    metric.unallocated_amount &&
    toKopecks(metric.unallocated_amount.amount) === 0n &&
    items.every((i) => i.key !== "unknown_asset_class" && i.share_pct != null);
  const label = (key: string) => ASSET_CLASS_LABELS[key] ?? "Прочее";
  const selected = params.get("holding_kind") === "risk_class" ? params.get("holding_value") : null;
  const current = items[active] ?? items.find((i) => i.key === selected);
  function showPositions(key: string) {
    const next = new URLSearchParams(params);
    next.set("holding_kind", "risk_class");
    next.set("holding_label", label(key));
    next.set("holding_value", key);
    next.delete("open");
    next.delete("more");
    setParams(next, { preventScrollReset: true });
    const heading = document.getElementById("capital-holdings-title");
    heading?.focus({ preventScroll: true });
    heading?.scrollIntoView?.({ block: "start" });
  }
  // Use exact amounts for the arc boundaries, never rescale rounded percentages.
  let offset = 0;
  return (
    <div className={styles.snapshot} data-testid="capital-snapshot">
      {ring && (
        <div className={styles.ring}>
          <svg aria-hidden="true" viewBox="0 0 200 200" fill="none">
            {items.map(({ key, amount }, index) => {
              const length =
                (100 * Number(toKopecks(amount.amount))) / Number(toKopecks(denominator.amount));
              const start = offset;
              offset += length;
              return (
                <circle
                  key={key}
                  cx="100"
                  cy="100"
                  r="84"
                  pathLength="100"
                  data-chart-mark=""
                  stroke={RISK_CLASS_COLORS[key] ?? "var(--faint)"}
                  strokeDasharray={`${length} 100`}
                  strokeDashoffset={-start}
                  opacity={current && current.key !== key ? 0.47 : 1}
                  strokeWidth={current?.key === key ? 30 : 25}
                  onPointerEnter={bind(index).onPointerEnter}
                  onPointerLeave={dismiss}
                  onPointerUp={(event) => {
                    if (event.button === 0) showPositions(key);
                  }}
                />
              );
            })}
          </svg>
          <div className={styles.ringCaption} id={id}>
            {current ? (
              <>
                <span>{label(current.key)}</span>
                <strong>{formatPercent(current.share_pct, { digits: 1, share: true })}</strong>
              </>
            ) : (
              <>
                <span>Снимок на</span>
                <strong>{formatDate(risk.as_of_date)}</strong>
              </>
            )}
          </div>
        </div>
      )}
      <div className={styles.allocation}>
        <div className={styles.basis}>
          <span>
            {partial ? "Известные ликвидные активы" : "Ликвидные активы"} до вычета долгов ·{" "}
            {formatDate(risk.as_of_date)}
          </span>
          <strong title={denominator ? moneyText(denominator) : undefined}>
            {whole(denominator, "—")}
          </strong>
        </div>
        {!ring && (
          <p className={sheet.gapNote}>
            {partial
              ? "Нет данных по части счетов. Полная база долей неизвестна."
              : !denominator
                ? "Нет суммы для расчёта долей."
                : !positive
                  ? "При нулевой или отрицательной сумме доли не определены."
                  : "Распределение по классам неполное. Доли показаны от всех ликвидных активов."}
          </p>
        )}
        {items.length > 0 && (
          <fieldset className={styles.legend} aria-label="Показать позиции по классу">
            {items.map(({ key, amount, share_pct }, index) => (
              <button
                type="button"
                key={key}
                {...bind(index)}
                aria-describedby={ring && active === index ? id : undefined}
                aria-pressed={selected === key}
                onClick={() => showPositions(key)}
              >
                <i
                  aria-hidden="true"
                  style={{ background: RISK_CLASS_COLORS[key] ?? "var(--faint)" }}
                />
                <span>{label(key)}</span>
                <strong title={moneyText(amount)}>{whole(amount)}</strong>
                <span>
                  {formatPercent(positive && !partial ? share_pct : null, {
                    digits: 1,
                    share: true,
                  })}
                </span>
                <span aria-hidden="true">›</span>
              </button>
            ))}
          </fieldset>
        )}
      </div>
    </div>
  );
}
