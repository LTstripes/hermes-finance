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

// 27 positive contributions. The largest ("Север") moves between pages when order flips.
export function pagedResults(year: InvestmentWindow) {
  if (year.months !== 12 || !year.instruments || !year.positions) return;
  const position = year.positions[2];
  const group = year.instruments[1];
  for (let i = 10; i < 34; i++) {
    const isin = `RU000SYN00${i}`;
    const label = `Акция ${i}`;
    const id = `${position.scope}:${isin}`;
    year.positions.push({ ...position, label, id, isin, instrument_id: 100 + i });
    year.instruments.push({ ...group, id: `isin:${isin}`, label, position_ids: [id] });
  }
  year.sign_counts.positive += 24;
  year.totals = subtotal(year.positions);
}

// Six annual contributions, seven account positions. Both deposits have the same name.
export function mixedResults(w: InvestmentWindow, noLeaders = false) {
  if (w.months !== 12 || !w.instruments || !w.positions) return;
  const [north, east, west] = w.instruments;
  const [first, second, unknown, loss] = w.positions;
  const amount = (
    known_kopecks: string | null,
    coverage: InvestmentAmount["coverage"] = "complete",
    estimate = false,
  ): InvestmentAmount => ({ known_kopecks, coverage, estimate, reason_codes: [] });
  const missing = amount(null, "unavailable");
  const na = amount(null, "not_applicable");
  const goldResult = amount("-40000098", "partial", true);
  const gold: InvestmentPosition = {
    ...first,
    id: "gold:1:501",
    label: "Золото",
    isin: null,
    asset_class: "gold",
    instrument_id: 501,
    closed: null,
    method: "clean_gold_history",
    components: {},
    totals: { result: goldResult, payouts: na, price_change: goldResult },
  };
  function deposit(
    snapshot_id: number,
    start: string,
    end: string,
    interest: string,
  ): InvestmentPosition {
    return {
      ...first,
      id: `deposit:${snapshot_id}`,
      label: "Вклад",
      isin: null,
      asset_class: "deposit",
      instrument_id: null,
      snapshot_id,
      closed: null,
      method: "deposit_received_interest",
      period: { start, end },
      components: { interest },
      totals: { result: amount(interest), payouts: amount(interest), price_change: na },
    };
  }
  const end = (offset: number) => {
    const date = new Date(w.period.end);
    date.setUTCMonth(date.getUTCMonth() - offset + 1, 0);
    return date.toISOString().slice(0, 10);
  };
  const previousDeposit = deposit(71, end(2), end(1), "50001");
  const currentDeposit = deposit(72, end(1), end(0), "0");
  const noResult = { result: missing, payouts: missing, price_change: missing };
  w.positions = [
    first,
    second,
    { ...unknown, totals: noResult },
    { ...loss, closed: true },
    gold,
    previousDeposit,
    currentDeposit,
  ];
  const single = (p: InvestmentPosition) => ({
    id: p.id,
    position_ids: [p.id],
    label: p.label,
    closed: p.closed,
    totals: p.totals,
    rank_eligible: false,
  });
  w.instruments = [
    north,
    { ...east, rank_eligible: false, sign: "unknown", totals: noResult },
    { ...west, closed: true },
    { ...single(gold), sign: "negative" },
    { ...single(previousDeposit), sign: "positive" },
    { ...single(currentDeposit), sign: "zero" },
  ];
  w.sign_counts = { positive: 2, negative: 2, zero: 1, unknown: 1 };
  if (noLeaders) {
    for (const row of [north, west, first, second, loss]) row.totals.result.coverage = "partial";
    for (const row of w.instruments) row.rank_eligible = false;
  }
  const bond = totals(25500000n, 17000000n);
  if (noLeaders) bond.result.coverage = "partial";
  const byClass: Record<string, InvestmentTotals> = {
    stock: noResult,
    bond,
    gold: gold.totals,
    deposit: previousDeposit.totals,
  };
  const positions = w.positions;
  w.classes = Object.entries(byClass).map(([id, totals]) => ({
    id,
    label: id,
    position_ids: positions.filter((p) => p.asset_class === id).map((p) => p.id),
    totals,
  }));
  w.class_results = Object.fromEntries(w.classes.map((c) => [c.id, c.totals.result]));
  w.accounts = w.accounts?.map((account) => ({
    ...account,
    position_ids: positions.filter((p) => p.account === account.id).map((p) => p.id),
    totals:
      account.id === second.account
        ? second.totals
        : {
            result: amount("-27450097", "partial", true),
            payouts: amount("13550001", "partial"),
            price_change: amount("-41000098", "partial", true),
          },
  }));
  w.leaders = noLeaders ? [] : w.leaders.filter(({ id }) => id === north.id || id === west.id);
  w.others = noLeaders
    ? { count: 5, unranked_count: 5, amount_kopecks: "-14450097" }
    : { count: 3, unranked_count: 3, amount_kopecks: "-39950097" };
  w.totals = {
    result: amount("-14450097", "partial", true),
    payouts: amount("17050001", "partial"),
    price_change: amount("-31500098", "partial", true),
  };
}

/** Leave the existing missing valuation alongside a confirmed out-of-period security. */
export function mixedWithArchive(w: InvestmentWindow, noLeaders = false) {
  mixedResults(w, noLeaders);
  if (w.months !== 12 || !w.instruments || !w.positions) return;
  const missing = w.instruments[1];
  const source = w.positions[2];
  const isin = "RU000SYN0008";
  const label = "Маяк";
  const id = `${source.scope}:${isin}`;
  w.positions.push({
    ...source,
    label,
    id,
    isin,
    instrument_id: 108,
    closed: true,
    components: {},
  });
  w.instruments.push({
    ...missing,
    id: `isin:${isin}`,
    label,
    position_ids: [id],
    closed: true,
    archived: true,
  });
  for (const group of [...(w.accounts ?? []), ...(w.classes ?? [])]) {
    if (group.position_ids.includes(source.id)) group.position_ids.push(id);
  }
  w.sign_counts.unknown++;
  w.archived_counts = { positive: 0, negative: 0, zero: 0, unknown: 1 };
}
