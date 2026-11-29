import { capitalUnavailable } from "./portfolioCoverage";
import type { CapitalCompositionPoint } from "../api/types";
import { formatMonth } from "./format";
import { moneySharePercent, moneyToChartNumber, toKopecks } from "./money";
import { isContiguousMonth } from "./chartData";

export type CapitalCompositionDatum = {
  key: string;
  /** Canonical reporting month of this datum; null for a gap row. */
  reportingMonthId: number | null;
  year: number;
  month: number;
  label: string;
  shortLabel: string;
  isGap: boolean;
  amounts: Record<string, string | null>;
  shares: Record<string, string | null>;
  amountCoordinates: Record<string, number | null>;
  shareCoordinates: Record<string, number | null>;
  totalAmount: string | null;
  debtsAmount: string | null;
  netAmount: string | null;
  totalCoordinate: number | null;
  netCoordinate: number | null;
  totalShare: string | null;
  netShare: string | null;
};

function signedSharePercent(partAmount: string, totalAmount: string): string | null {
  const part = toKopecks(partAmount);
  const total = toKopecks(totalAmount);
  if (total <= 0n) return null;

  const negative = part < 0n;
  const absolutePart = negative ? -part : part;
  const scale = 10n;
  const numerator = absolutePart * 100n * scale;
  const quotient = numerator / total;
  const remainder = numerator % total;
  const rounded = remainder * 2n >= total ? quotient + 1n : quotient;
  const major = rounded / scale;
  const fraction = String(rounded % scale).padStart(1, "0");
  return `${negative ? "-" : ""}${major}.${fraction}`;
}

function createGap(index: number): CapitalCompositionDatum {
  return {
    key: `gap-${index}`,
    reportingMonthId: null,
    year: 0,
    month: 0,
    label: "",
    shortLabel: "",
    isGap: true,
    amounts: {},
    shares: {},
    amountCoordinates: {},
    shareCoordinates: {},
    totalAmount: null,
    debtsAmount: null,
    netAmount: null,
    totalCoordinate: null,
    netCoordinate: null,
    totalShare: null,
    netShare: null,
  };
}

/**
 * Adapt exact API money strings to chart data. Missing calendar months become
 * explicit null rows; no month or financial value is synthesized from neighbors.
 */
export function buildCapitalCompositionSeries(
  points: CapitalCompositionPoint[],
  assetClasses: string[],
): CapitalCompositionDatum[] {
  const data: CapitalCompositionDatum[] = [];
  let previous: { year: number; month: number } | null = null;

  for (const point of points) {
    if (previous != null && !isContiguousMonth(previous, point)) {
      data.push(createGap(data.length));
    }

    const allocation = new Map(
      point.allocation.map((item) => [item.asset_class, item.amount.amount]),
    );
    const unavailable = capitalUnavailable(point.portfolio_source_coverage);
    const totalAmount = unavailable ? null : (point.liquid_assets_total?.amount ?? null);
    const netAmount = unavailable ? null : (point.liquid_capital_net?.amount ?? null);
    const hasPositiveTotal = totalAmount !== null && toKopecks(totalAmount) > 0n;
    const amounts = Object.fromEntries(
      assetClasses.map((assetClass) => [
        assetClass,
        unavailable ? null : (allocation.get(assetClass) ?? "0.00"),
      ]),
    );
    const shares = Object.fromEntries(
      assetClasses.map((assetClass) => {
        const amount = amounts[assetClass];
        return [
          assetClass,
          hasPositiveTotal && amount !== null && totalAmount !== null
            ? moneySharePercent(amount, totalAmount, 1)
            : null,
        ];
      }),
    );

    data.push({
      key: `${point.year}-${String(point.month).padStart(2, "0")}`,
      reportingMonthId: point.reporting_month_id,
      year: point.year,
      month: point.month,
      label: formatMonth(point.year, point.month),
      shortLabel: `${point.month}/${point.year}`,
      isGap: false,
      amounts,
      shares,
      amountCoordinates: Object.fromEntries(
        assetClasses.map((assetClass) => [
          assetClass,
          amounts[assetClass] === null ? null : moneyToChartNumber(amounts[assetClass]),
        ]),
      ),
      shareCoordinates: Object.fromEntries(
        assetClasses.map((assetClass) => {
          const share = shares[assetClass];
          return [assetClass, share == null ? null : Number(share)];
        }),
      ),
      totalAmount,
      debtsAmount: unavailable ? null : point.included_debts.amount,
      netAmount,
      totalCoordinate: totalAmount === null ? null : moneyToChartNumber(totalAmount),
      netCoordinate: netAmount === null ? null : moneyToChartNumber(netAmount),
      totalShare: hasPositiveTotal ? "100.0" : null,
      netShare:
        hasPositiveTotal && netAmount !== null && totalAmount !== null
          ? signedSharePercent(netAmount, totalAmount)
          : null,
    });
    previous = { year: point.year, month: point.month };
  }

  return data;
}
