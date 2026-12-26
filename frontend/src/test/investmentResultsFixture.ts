import type {
  InvestmentAmount,
  InvestmentBreakdown,
  InvestmentInstrument,
  InvestmentMonths,
  InvestmentPosition,
  InvestmentResults,
  InvestmentSelection,
  InvestmentTotals,
  InvestmentWindow,
} from "../api/investmentResults";

// Synthetic 2031. Two accounts own the first ISIN. Values in kopecks.
// instrument, account, name, monthly result and payouts, annual result and payouts.
const samples = [
  [1, 1, "Север", "1900000", "1100000", "16000000", "11000000"],
  [1, 2, "Север", "600000", "400000", "13000000", "3500000"],
  [2, 1, "Восток", "1020000", "1020000", "14500000", "11500000"],
  [3, 1, "Запад", "-1580000", "600000", "-3500000", "2500000"],
  [4, 2, "Юг", "-880000", "0", "-1000000", "0"],
  [5, 2, "Центр", "200000", "0", "3500000", "0"],
] as const;

function totals(result: bigint | null, payouts: bigint | null): InvestmentTotals {
  function amount(value: bigint | null): InvestmentAmount {
    return {
      known_kopecks: value?.toString() ?? null,
      coverage: value === null ? "unavailable" : "complete",
      estimate: false,
      reason_codes: [],
    };
  }
  return {
    result: amount(result),
    payouts: amount(payouts),
    price_change: amount(result === null || payouts === null ? null : result - payouts),
  };
}

function known(value: InvestmentAmount) {
  if (value.known_kopecks === null) throw new Error("Expected a known synthetic amount");
  return value.known_kopecks;
}

function subtotal(rows: InvestmentPosition[]) {
  const sum = (key: keyof InvestmentTotals) =>
    rows.length ? rows.reduce((total, row) => total + BigInt(known(row.totals[key])), 0n) : null;
  return totals(sum("result"), sum("payouts"));
}

function sampleWindow(months: InvestmentMonths, selection: InvestmentSelection): InvestmentWindow {
  const monthForReport: Record<number, number> = { 88: 2, 89: 4, 90: 5, 91: 7, 12: 8 };
  const month =
    monthForReport[selection.reportingMonthId] ?? Math.min(selection.reportingMonthId, 11);
  const end = (offset: number) =>
    new Date(Date.UTC(2031, month - offset, 0)).toISOString().slice(0, 10);
  const period = { start: end(months), end: end(0) };
  const positions = samples
    .map<InvestmentPosition>(
      ([number, accountId, label, result, payouts, yearResult, yearPayouts]) => {
        const scope = `account:${accountId}`;
        const isin = `RU000SYN000${number}`;
        const received = months === 12 ? yearPayouts : payouts;
        const components =
          number % 2
            ? { observed_coupons: received, booked_coupons: received }
            : { observed_dividends: received, booked_dividends: received };
        return {
          id: `${scope}:${isin}`,
          label,
          isin,
          closed: false,
          asset_class: number % 2 ? "bond" : "stock",
          account: scope,
          scope,
          account_id: accountId,
          instrument_id: 100 + number,
          snapshot_id: null,
          period,
          valuation_date: period.end,
          price_date: period.end,
          method: "clean_instrument_return_v1",
          components,
          totals: totals(BigInt(months === 12 ? yearResult : result), BigInt(received)),
        };
      },
    )
    .filter(
      (row) =>
        (!selection.scopes?.length || selection.scopes.includes(row.scope)) &&
        (!selection.assetClasses?.length || selection.assetClasses.includes(row.asset_class)),
    );
  function group(
    key: (row: InvestmentPosition) => string,
    label: (row: InvestmentPosition) => string,
  ): InvestmentBreakdown[] {
    return Array.from(new Set(positions.map(key)), (id) => {
      const rows = positions.filter((row) => key(row) === id);
      return {
        id,
        label: label(rows[0]),
        position_ids: rows.map((row) => row.id),
        totals: subtotal(rows),
      };
    });
  }
  const instruments = group(
    (row) => `isin:${row.isin}`,
    (row) => row.label,
  ).map<InvestmentInstrument>((row) => {
    const value = BigInt(known(row.totals.result));
    return {
      ...row,
      sign: value > 0n ? "positive" : value < 0n ? "negative" : "zero",
      rank_eligible: true,
      closed: false,
    };
  });
  const signCounts = { positive: 0, negative: 0, zero: 0, unknown: 0 };
  for (const row of instruments) signCounts[row.sign]++;
  const classes = group(
    (row) => row.asset_class,
    (row) => row.asset_class,
  );
  const leaders = [1n, -1n].flatMap((sign) => {
    const value = (row: InvestmentBreakdown) => BigInt(known(row.totals.result)) * sign;
    return instruments
      .filter((row) => value(row) > 0n)
      .sort((a, b) => (value(a) > value(b) ? -1 : 1))
      .slice(0, 2)
      .map((row) => ({
        id: row.id,
        label: row.label,
        amount_kopecks: known(row.totals.result),
      }));
  });
  const others = instruments.filter((row) => !leaders.some((leader) => leader.id === row.id));
  return {
    months,
    period,
    totals: subtotal(positions),
    class_results: Object.fromEntries(classes.map((row) => [row.id, row.totals.result])),
    sign_counts: signCounts,
    leaders,
    missing_closed_months: months === 12 ? [end(11).slice(0, 7)] : [],
    reason_codes: [
      months === 1
        ? "portfolio_monthly_return_not_supported"
        : "portfolio_period_return_not_supported",
    ],
    others: {
      count: others.length,
      unranked_count: 0,
      amount_kopecks: others.length
        ? others.reduce((sum, row) => sum + BigInt(known(row.totals.result)), 0n).toString()
        : null,
    },
    ...(selection.view === "summary"
      ? {}
      : {
          positions,
          instruments,
          accounts: group(
            (row) => row.account,
            (row) => `Счёт ${row.account_id}`,
          ),
          classes,
        }),
  };
}

export function investmentResultsFixture(
  selection: InvestmentSelection = { reportingMonthId: 11 },
): InvestmentResults {
  const windows = (selection.months ?? [1, 12]).map((months) => sampleWindow(months, selection));
  return {
    contract_version: "investment_results_v1",
    reporting_month_id: selection.reportingMonthId,
    snapshot_date: `${windows[0].period.end.slice(0, 8)}28`,
    currency: "RUB",
    unit: "integer_kopecks",
    windows,
  };
}
