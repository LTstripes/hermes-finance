import { useQuery } from "@tanstack/react-query";
import { Link, useLocation, useSearchParams } from "react-router";
import { listDeposits } from "../../api/deposits";
import type { InvestmentPosition, InvestmentWindow } from "../../api/investmentResults";
import { listPositions } from "../../api/positions";
import type { DepositSnapshot, PositionSnapshot, ReportingMonth } from "../../api/types";
import { SidePanel } from "../../components/ui/SidePanel";
import { formatDate, formatPercent } from "../../lib/format";
import { toKopecks } from "../../lib/money";
import { queryKeys } from "../../queryClient";
import sheet from "../ReportSheet.module.css";
import { positionRateMetric, positionRatePeriod } from "../returns/cards";
import {
  compareDecimal,
  displayCompactRate,
  displayMetric,
  displayWhole,
  periodLabel,
} from "../returns/model";
import { validIsin } from "../returns/navigation";
import { overviewQuery, type Overall } from "../returns/overall";
import { useReturnsInvalidated } from "../returns/useReturnsInvalidated";
import { UiV2Loading } from "../UiV2StateBlocks";
import { moneyText } from "../valueFormat";
import { wholeMoneyText } from "../wholeMoney";
import { classNames, colors, kopecks } from "./investmentPresentation";
import styles from "./Portfolio.module.css";
import { InvestmentStatus } from "./InvestmentStatus";
import { priceExplanation, ResultValue, shortPeriodWarning } from "./ResultFigures";

type Snapshot = {
  month: ReportingMonth;
  deposits: DepositSnapshot[];
  securities: PositionSnapshot[];
  overall?: Overall;
};
type Holding = ReturnType<typeof observedHolding>;

function observedHolding(item: InvestmentPosition, snapshot: Snapshot) {
  const { month, deposits, securities, overall } = snapshot;
  const security = item.isin ? overall?.instruments.find((i) => i.isin === item.isin) : null;
  const broker = security?.accounts.find((a) => a.scope === item.scope);
  // Current prices and account rates can have a different history. Never borrow a later date.
  const observed =
    broker?.valuation_date && broker.valuation_date <= month.snapshot_date ? broker : null;
  const deposit =
    item.asset_class === "deposit"
      ? deposits.find(
          (d) =>
            d.id === item.snapshot_id &&
            d.reporting_month_id === month.id &&
            d.account_id === item.account_id,
        )
      : null;
  const position =
    item.asset_class !== "deposit" && item.snapshot_id != null
      ? securities.find(
          (p) =>
            p.id === item.snapshot_id &&
            p.reporting_month_id === month.id &&
            p.account_id === item.account_id &&
            p.instrument_id === item.instrument_id,
        )
      : null;
  const value = deposit?.balance ?? position?.market_value;
  const date = deposit ? month.snapshot_date : (position?.price_date ?? observed?.valuation_date);
  const current = observed?.current_value?.unit === "kopecks" ? observed.current_value : null;
  const xirr =
    broker?.xirr?.value != null && broker.xirr.end_date <= month.snapshot_date ? broker.xirr : null;
  const amount = value?.currency === "RUB" ? toKopecks(value.amount).toString() : current?.value;
  return {
    item,
    amount,
    value: value ? wholeMoneyText(value) : current ? displayWhole(current) : null,
    exact: value ? moneyText(value) : current ? displayMetric(current) : null,
    date,
    rate: deposit
      ? formatPercent(deposit.annual_rate)
      : xirr
        ? displayCompactRate(positionRateMetric(xirr), false)
        : null,
    rateNote: deposit
      ? "Ставка вклада, годовых"
      : xirr
        ? `XIRR годовых · ${positionRatePeriod(xirr) ?? "по истории владения"}`
        : null,
    shortRate:
      !deposit &&
      xirr &&
      (xirr.holding_days != null
        ? xirr.holding_days < 365
        : xirr.start_date != null &&
          Date.parse(xirr.end_date) - Date.parse(xirr.start_date) < 365 * 86400000),
    rateKind: deposit ? "вклад" : "XIRR",
  };
}

function exclusionReason(codes: string[]) {
  const notes = [];
  if (codes.includes("instrument_result_date_mismatch"))
    notes.push("Даты расчёта не совпадают с границами выбранного периода.");
  if (codes.includes("snapshot_account_already_covered_by_source"))
    notes.push("Данные этого счёта уже учтены по выписке.");
  else if (
    codes.includes("canonical_snapshot_overlap_unproven") ||
    codes.includes("source_snapshot_overlap_unproven")
  )
    notes.push("Данные по счёту могут пересекаться с уже учтёнными.");
  return notes.join(" ");
}

function HoldingDetail({
  holding,
  account,
  back,
}: {
  holding: Holding;
  account: string;
  back: string;
}) {
  const { item: p } = holding;
  const components = p.components;
  const security = validIsin(p.isin);
  const params = new URLSearchParams({ back, detail_scope: p.scope });
  const booked = [
    ["Купоны", components.booked_coupons, components.observed_coupons],
    ["Дивиденды", components.booked_dividends, components.observed_dividends],
    ["Проценты", components.interest, undefined],
  ] as const;
  return (
    <div className={styles.lines}>
      <h3>
        {account} · {classNames[p.asset_class]}
      </h3>
      {p.period && <span>{periodLabel(p.period)}</span>}
      <dl className={styles.facts}>
        {holding.exact && (
          <div>
            <dt>Стоимость {holding.date && `на ${formatDate(holding.date)}`}</dt>
            <dd>{holding.exact}</dd>
          </div>
        )}
        {holding.rate && (
          <div>
            <dt>
              {holding.rateNote}
              {holding.shortRate && <small>{shortPeriodWarning}</small>}
            </dt>
            <dd>{holding.rate}</dd>
          </div>
        )}
        {booked.map(([label, value, observed]) =>
          (value == null && observed == null) ||
          (((label === "Купоны" && p.asset_class === "stock") ||
            (label === "Дивиденды" && p.asset_class === "bond")) &&
            value === "0" &&
            observed === "0") ? null : (
            <div key={label}>
              <dt>
                {label}
                {observed != null && observed !== value && (
                  <small>В результате {kopecks(observed, false, true)}</small>
                )}
              </dt>
              <dd>{kopecks(value, false, true)}</dd>
            </div>
          ),
        )}
        {p.totals.price_change.coverage !== "not_applicable" && (
          <div>
            <dt>Изменение цены</dt>
            <dd>
              <ResultValue amount={p.totals.price_change} />
            </dd>
          </div>
        )}
        <div>
          <dt>Результат</dt>
          <dd>
            <ResultValue amount={p.totals.result} />
          </dd>
        </div>
      </dl>
      {p.excluded_result && (
        <p>
          Сумма {kopecks(p.excluded_result.amount_kopecks, true, true)} исключена из итога.{" "}
          {exclusionReason(p.excluded_result.reason_codes)}
        </p>
      )}
      {p.asset_class === "gold" && (
        <>
          {p.valuation_date && <span>Оценка результата на {formatDate(p.valuation_date)}</span>}
          {p.price_date && <span>Цена в отчёте на {formatDate(p.price_date)}</span>}
          {p.account_id && p.instrument_id && (
            <Link
              to={`/v2/returns?${new URLSearchParams({ capital_account: String(p.account_id), gold_instrument: String(p.instrument_id) })}#returns-gold`}
            >
              История покупок и продаж →
            </Link>
          )}
        </>
      )}
      {security && (
        <Link to={`/v2/returns/instrument/${p.isin}?${params}`}>
          История владения и сделки на счёте →
        </Link>
      )}
    </div>
  );
}

export function ResultInstruments({
  window,
  month,
  change,
}: {
  window: InvestmentWindow;
  month: ReportingMonth;
  change: (values: Record<string, string | null>) => void;
}) {
  const [params] = useSearchParams();
  const location = useLocation();
  const back = location.pathname + location.search + location.hash;
  const positions = window.positions ?? [];
  const hasSecurities = positions.some((p) => p.isin != null);
  const deposits = useQuery({
    queryKey: queryKeys.deposits(month.id),
    queryFn: ({ signal }) => listDeposits(month.id, signal),
    enabled: positions.some((p) => p.asset_class === "deposit"),
  });
  const securities = useQuery({
    queryKey: queryKeys.positions(month.id),
    queryFn: ({ signal }) => listPositions(month.id, undefined, signal),
    enabled: positions.some((p) => p.asset_class !== "deposit" && p.snapshot_id != null),
  });
  const overall = useQuery({ ...overviewQuery, enabled: hasSecurities });
  const stale = useReturnsInvalidated(overviewQuery.queryKey);
  const extra = [securities, deposits, overall].filter((q) => q.isEnabled);
  const loading = extra.some((q) => q.isPending || q.isFetching);
  const missing = (sources: typeof extra) =>
    sources.some((q) => q.isPending || q.isFetching)
      ? "…"
      : sources.some((q) => q.isError)
        ? "Ошибка"
        : "—";
  const snapshot: Snapshot = {
    month,
    deposits: deposits.isSuccess ? deposits.data : [],
    securities: securities.isSuccess ? securities.data : [],
    overall: !stale && overall.isSuccess ? overall.data : undefined,
  };
  const rows = (window.instruments ?? []).map((group) => {
    const members = positions.filter((p) => group.position_ids.includes(p.id));
    const holdings = members.map((p) => observedHolding(p, snapshot));
    const first = holdings[0];
    const shared = holdings.length > 1;
    const source =
      shared && first?.item.isin
        ? snapshot.overall?.instruments.find((i) => i.isin === first.item.isin)
        : null;
    const aggregate =
      source?.accounts.length === members.length &&
      source.accounts.every(
        (a) => a.valuation_date === month.snapshot_date && members.some((m) => m.scope === a.scope),
      )
        ? source.aggregate?.current_value
        : null;
    const value = shared
      ? aggregate?.value != null
        ? kopecks(aggregate.value, false)
        : null
      : first?.value;
    const amount = shared ? aggregate?.value : first?.amount;
    const account = shared
      ? `${holdings.length} счёта`
      : (window.accounts?.find((a) => a.id === first?.item.account)?.label ?? "Счёт не определён");
    return { group, holdings, first, shared, account, value, amount };
  });
  const sort = params.get("order") ?? "result";
  const ascending = params.get("asc") === "1";
  const key = (row: (typeof rows)[number]) =>
    sort === "value"
      ? row.amount
      : sort === "payouts"
        ? row.group.totals.payouts.known_kopecks
        : row.group.totals.result.known_kopecks;
  rows.sort((a, b) => {
    const x = key(a),
      y = key(b);
    const byName = a.group.label.localeCompare(b.group.label, "ru");
    if (sort === "name") return byName * (ascending ? 1 : -1);
    if (x == null || y == null) return x == null && y == null ? byName : x == null ? 1 : -1;
    return compareDecimal(x, y) * (ascending ? 1 : -1) || byName;
  });
  const current = rows.find((r) => r.group.id === params.get("instrument"));
  const showRates = rows.some((r) => r.holdings.some((h) => h.rate));
  const showCost = rows.some((r) => r.value != null || r.holdings.some((h) => h.value != null));
  const showPayouts = rows.some((r) => r.group.totals.payouts.known_kopecks != null);
  const showResults = rows.some((r) => r.group.totals.result.known_kopecks != null);
  const showRows = rows.map(({ group, holdings, first, shared, account, value }) => {
    if (!first) return null;
    const item = first.item;
    const date = item.asset_class === "deposit" ? item.period?.end : first.date;
    const rateSources = item.asset_class === "deposit" ? [deposits] : item.isin ? [overall] : [];
    const valueSources =
      item.asset_class !== "deposit" && holdings.some((h) => h.item.snapshot_id != null)
        ? [...rateSources, securities]
        : rateSources;
    return (
      <tr key={group.id}>
        <th scope="row">
          <button
            className={styles.open}
            id={`result-row-${group.id}`}
            type="button"
            onClick={() => change({ instrument: group.id })}
          >
            <i style={{ backgroundColor: colors[item.asset_class] }} />
            {group.label} ›
          </button>
          {!shared && date && (item.asset_class === "deposit" || date !== month.snapshot_date) && (
            <small>
              {item.asset_class === "deposit" ? "Отчёт " : "Цена "}
              {formatDate(date)}
            </small>
          )}
        </th>
        <td>{account}</td>
        {showCost && (
          <td title={shared ? undefined : (first.exact ?? undefined)}>
            {value ??
              (shared && holdings.some((h) => h.value) ? "По счетам" : missing(valueSources))}
          </td>
        )}
        {showPayouts && (
          <td>
            <ResultValue amount={group.totals.payouts} signed={false} compact />
          </td>
        )}
        {showResults && (
          <td>
            <ResultValue amount={group.totals.result} compact />
          </td>
        )}
        {showRates && (
          <td>
            {shared ? (
              <button
                type="button"
                className={styles.action}
                onClick={() => change({ instrument: group.id })}
              >
                По счетам
              </button>
            ) : first.rate ? (
              <span title={first.rateNote ?? undefined}>
                {first.rate}
                <small>
                  {first.rateKind}
                  {first.shortRate && " · короткий период"}
                </small>
              </span>
            ) : (
              missing(rateSources)
            )}
          </td>
        )}
      </tr>
    );
  });
  return (
    <>
      <section className={sheet.section}>
        <div className={sheet.sectionHead}>
          <h2>Активы и выплаты</h2>
          <div className={styles.toolbar}>
            <select
              value={sort}
              aria-label="Сортировать по"
              onChange={(e) =>
                change({ order: e.target.value, asc: e.target.value === "name" ? "1" : null })
              }
            >
              <option value="result">По результату</option>
              <option value="value">По стоимости</option>
              <option value="payouts">По выплатам</option>
              <option value="name">По названию</option>
            </select>
            <button
              type="button"
              className="btn btn--sm"
              aria-label="Изменить направление сортировки"
              onClick={() => change({ asc: ascending ? null : "1" })}
            >
              {ascending ? "↑" : "↓"}
            </button>
          </div>
        </div>
        {rows.length > 0 && (
          <InvestmentStatus
            amounts={[window.totals, ...rows.map((r) => r.group.totals)].flatMap((t) => [
              ...(showResults ? [t.result] : []),
              ...(showPayouts ? [t.payouts] : []),
            ])}
          />
        )}
        {rows.length === 0 ? (
          <p>Нет позиций за этот период.</p>
        ) : (
          <div className={styles.scroll}>
            <table className={styles.table} aria-label="Результат по инструментам">
              <thead>
                <tr>
                  <th scope="col">Актив</th>
                  <th scope="col">Счёт</th>
                  {showCost && <th scope="col">Стоимость</th>}
                  {showPayouts && <th scope="col">Выплаты</th>}
                  {showResults && <th scope="col">Результат</th>}
                  {showRates && <th scope="col">Годовых</th>}
                </tr>
              </thead>
              <tbody>{showRows}</tbody>
              {(showPayouts || showResults) && (
                <tfoot>
                  <tr>
                    <th scope="row">Итого</th>
                    <td />
                    {showCost && <td />}
                    {showPayouts && (
                      <td>
                        <ResultValue amount={window.totals.payouts} signed={false} compact />
                      </td>
                    )}
                    {showResults && (
                      <td>
                        <ResultValue amount={window.totals.result} compact />
                      </td>
                    )}
                    {showRates && <td />}
                  </tr>
                </tfoot>
              )}
            </table>
          </div>
        )}
        {(showCost || showRates) && (
          <small className={sheet.muted}>
            {showCost && (
              <>
                Стоимость на {formatDate(month.snapshot_date)}, если у позиции не указана другая
                дата.{" "}
              </>
            )}
            {showRates &&
              "XIRR бумаги относится к истории владения, ставка вклада — к условиям договора. "}
            {rows.some((r) => r.first?.shortRate) && `${shortPeriodWarning} `}
          </small>
        )}
        {loading && <UiV2Loading label="Загружаем стоимость и ставки…" />}
        {extra.some((q) => q.isError) && (
          <button
            type="button"
            className={styles.action}
            onClick={() =>
              extra.forEach((q) => {
                if (q.isError) void q.refetch();
              })
            }
          >
            Не удалось загрузить часть оценок или ставок. Повторить
          </button>
        )}
      </section>
      <SidePanel
        title={current?.group.label ?? "Позиция недоступна"}
        open={params.has("instrument")}
        fallbackFocusId={current && `result-row-${current.group.id}`}
        onClose={() => change({ instrument: null })}
      >
        {current ? (
          <div className={styles.lines}>
            <strong>{periodLabel(window.period)}</strong>
            {current.shared && (
              <>
                <h3>Вместе по счетам</h3>
                <dl className={styles.facts}>
                  <div>
                    <dt>Выплаты</dt>
                    <dd>
                      <ResultValue amount={current.group.totals.payouts} signed={false} />
                    </dd>
                  </div>
                  <div>
                    <dt>Изменение цены</dt>
                    <dd>
                      <ResultValue amount={current.group.totals.price_change} />
                    </dd>
                  </div>
                  <div>
                    <dt>Результат</dt>
                    <dd>
                      <ResultValue amount={current.group.totals.result} />
                    </dd>
                  </div>
                </dl>
              </>
            )}
            {current.holdings.map((h) => (
              <HoldingDetail
                key={h.item.id}
                holding={h}
                account={
                  window.accounts?.find((a) => a.id === h.item.account)?.label ??
                  "Счёт не определён"
                }
                back={back}
              />
            ))}
            {current.first.item.asset_class !== "deposit" && <p>{priceExplanation()}</p>}
            {validIsin(current.first.item.isin) && (
              <Link
                to={`/v2/returns/instrument/${current.first.item.isin}?${new URLSearchParams({ back })}`}
              >
                Карточка бумаги и сделки →
              </Link>
            )}
          </div>
        ) : (
          <p>В выбранном составе и периоде этой позиции нет.</p>
        )}
      </SidePanel>
    </>
  );
}
