import { useQuery } from "@tanstack/react-query";
import { useEffect, useLayoutEffect, useRef } from "react";
import { Link, type LinkProps, useLocation, useNavigate, useSearchParams } from "react-router";
import { listDeposits } from "../../api/deposits";
import { listInstruments } from "../../api/instruments";
import type { InvestmentPosition, InvestmentWindow } from "../../api/investmentResults";
import { listPositions } from "../../api/positions";
import type { DepositSnapshot, PositionSnapshot, ReportingMonth } from "../../api/types";
import { SidePanel } from "../../components/ui/SidePanel";
import { formatDate, formatPercent, pluralRu } from "../../lib/format";
import { toKopecks } from "../../lib/money";
import { queryKeys } from "../../queryClient";
import { followInstrumentRow, rememberInstrumentScroll } from "../instrumentScroll";
import sheet from "../ReportSheet.module.css";
import { executionCheckNote, positionRateMetric, positionRatePeriod } from "../returns/cards";
import { type HoldingInstrument, holdingsQuery } from "../returns/holdings";
import { displayCompactRate, displayMetric, displayWhole, periodLabel } from "../returns/model";
import { validIsin } from "../returns/navigation";
import { useReturnsInvalidated } from "../returns/useReturnsInvalidated";
import { sectionEntry } from "../sectionEntry";
import { UiV2Loading } from "../UiV2StateBlocks";
import { moneyText } from "../valueFormat";
import { wholeMoneyText } from "../wholeMoney";
import { CreditRows } from "./IncomeSources";
import { InvestmentStatus } from "./InvestmentStatus";
import { classNames, colors, kopecks, resultLabel } from "./investmentPresentation";
import styles from "./Portfolio.module.css";
import { ResultControls } from "./ResultControls";
import { priceExplanation, ResultValue, shortPeriodWarning } from "./ResultFigures";
import { orderParams, pageForIndex, type ResultOrder, selectResults } from "./resultTable";

type Snapshot = {
  month: ReportingMonth;
  deposits: DepositSnapshot[];
  securities: PositionSnapshot[];
  instruments: Map<string, HoldingInstrument>;
};
type Holding = ReturnType<typeof observedHolding>;

function matchesAccount(account: HoldingInstrument["accounts"][number], item: InvestmentPosition) {
  return account.scope === item.scope && account.canonical_account_id === item.account_id;
}

function observedHolding(item: InvestmentPosition, snapshot: Snapshot) {
  const { month, deposits, securities, instruments } = snapshot;
  const security = item.isin ? instruments.get(item.isin) : null;
  const broker = security?.accounts.find((a) => matchesAccount(a, item));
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
    // Deposits use percentage points. XIRR is already a fraction.
    rateFraction: deposit ? `${deposit.annual_rate}e-2` : xirr?.value,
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
  cardLink,
}: {
  holding: Holding;
  account: string;
  cardLink: (isin: string, scope?: string) => LinkProps;
}) {
  const { item: p } = holding;
  const components = p.components;
  const check = executionCheckNote(p.totals.result.reason_codes);
  const partial = p.isin && p.totals.result.coverage === "partial";
  const booked = [
    ["Купоны", components.booked_coupons, components.observed_coupons],
    ["Дивиденды", components.booked_dividends, components.observed_dividends],
    ["Проценты", components.interest, undefined],
  ] as const;
  return (
    <div className={styles.lines}>
      <h3>
        {account} · {classNames[p.asset_class]}
        {p.closed && " · Позиция закрыта"}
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
          <dt>{resultLabel(p.totals, "Результат")}</dt>
          <dd>
            <ResultValue amount={p.totals.result} signed={!partial} />
          </dd>
        </div>
      </dl>
      <CreditRows position={p} />
      {check && <p>{check}</p>}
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
      {validIsin(p.isin) && (
        <Link {...cardLink(p.isin, p.scope)}>История владения и сделки на счёте →</Link>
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
  const section = useRef<HTMLElement>(null);
  useEffect(() => {
    if (location.hash === "#result-table" && !params.has("instrument")) {
      section.current?.focus({ preventScroll: true });
      section.current?.scrollIntoView?.({ block: "start" });
    }
  }, [location.hash, params]);
  const positions = window.positions ?? [];
  const hasSecurities = positions.some((p) => p.isin != null);
  const catalogue = useQuery({
    queryKey: queryKeys.instruments,
    queryFn: ({ signal }) => listInstruments({}, signal),
    enabled:
      !!params.get("q")?.trim() && positions.some((p) => p.instrument_id != null || p.isin != null),
  });
  const searching = catalogue.isEnabled && catalogue.isPending;
  const searchLimited = catalogue.isEnabled && catalogue.isError;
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
  const observed = useQuery({ ...holdingsQuery, enabled: hasSecurities });
  const stale = useReturnsInvalidated(holdingsQuery.queryKey);
  const extra = [securities, deposits, observed].filter((q) => q.isEnabled);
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
    instruments: new Map(
      !stale && observed.isSuccess ? observed.data.instruments.map((i) => [i.isin, i]) : [],
    ),
  };
  const byId = new Map(positions.map((p) => [p.id, p]));
  const rows = (window.instruments ?? []).map((group) => {
    const members = group.position_ids.map((id) => byId.get(id)).filter((p) => p !== undefined);
    const holdings = members.map((p) => observedHolding(p, snapshot));
    const first = holdings[0];
    const shared = holdings.length > 1;
    const source = shared && first?.item.isin ? snapshot.instruments.get(first.item.isin) : null;
    const aggregate =
      source?.accounts.length === members.length &&
      source.accounts.every(
        (a) =>
          a.valuation_date === month.snapshot_date &&
          members.some((m) => m.isin === source.isin && matchesAccount(a, m)),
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
      ? `${holdings.length} ${pluralRu(holdings.length, ["счёт", "счёта", "счетов"])}`
      : window.accounts?.find((a) => a.id === first?.item.account)?.label;
    const rateFraction = shared ? null : first?.rateFraction;
    return { group, holdings, first, shared, account, value, amount, rateFraction };
  });
  const table = selectResults(
    rows,
    params,
    catalogue.isEnabled && catalogue.isSuccess ? catalogue.data : [],
  );
  const { current, selected, order, ascending } = table;
  const navigate = useNavigate();
  const dependsOnQuote = order === "rate" || order === "value";
  const ordering = searching || (dependsOnQuote && loading);
  useLayoutEffect(() => {
    if (ordering || !dependsOnQuote) return;
    const path = location.pathname + location.search + location.hash;
    const next = followInstrumentRow(path, (id) =>
      pageForIndex(selected.findIndex(({ group }) => `result-row-${group.id}` === id)),
    );
    if (next) navigate(next, { replace: true, preventScrollReset: true });
  }, [ordering, dependsOnQuote, location, selected, navigate]);
  const focusId = current && `result-row-${current.group.id}`;
  function cardLink(isin: string, scope?: string): LinkProps {
    const list = new URLSearchParams(params);
    list.delete("instrument");
    // A deep link can open an instrument on a later page without specifying page.
    if (table.page > 1 || list.has("page")) list.set("page", String(table.page));
    const back = location.pathname + (list.size ? `?${list}` : "") + location.hash;
    const card = new URLSearchParams({
      back,
      result_start: window.period.start,
      result_end: window.period.end,
    });
    if (scope) card.set("detail_scope", scope);
    const to = `/v2/returns/instrument/${isin}?${card}`;
    return {
      to,
      ...sectionEntry(to),
      onClick: (event) => rememberInstrumentScroll(event, { path: back, focusId }),
    };
  }
  function heading(field: ResultOrder, title: string) {
    const active = field === order;
    const impact = field === "result" && order === "impact";
    return (
      <th
        scope="col"
        aria-sort={impact ? "other" : !active ? "none" : ascending ? "ascending" : "descending"}
      >
        <button
          type="button"
          className={styles.sort}
          title={impact ? "По влиянию · по модулю результата" : undefined}
          onClick={() => change(orderParams(field, active ? !ascending : undefined))}
        >
          {title}
          <span aria-hidden="true">{active ? (ascending ? "↑" : "↓") : "↕"}</span>
        </button>
      </th>
    );
  }
  const showRates = selected.some((r) => r.holdings.some((h) => h.rate));
  const showCost = selected.some((r) => r.value != null || r.holdings.some((h) => h.value != null));
  const showPayouts =
    window.totals.payouts.known_kopecks != null ||
    selected.some((r) => r.group.totals.payouts.known_kopecks != null);
  const datedDeposits =
    window.months > 1 && selected.some((r) => r.first?.item.asset_class === "deposit");
  const totals = [
    ...(table.totals
      ? [
          {
            label: `Итог выборки · ${table.total} ${pluralRu(table.total, ["строка", "строки", "строк"])}`,
            // Missing reports may limit the window even when every present row is complete.
            amounts: table.total === rows.length ? window.totals : table.totals,
          },
        ]
      : []),
    { label: "Итог периода", amounts: window.totals },
  ];
  const showRows = table.visible.map(({ group, holdings, first, shared, account, value }) => {
    if (!first) return null;
    const item = first.item;
    const date = item.asset_class === "deposit" ? item.period?.end : first.date;
    const rateSources = item.asset_class === "deposit" ? [deposits] : item.isin ? [observed] : [];
    const valueSources =
      item.asset_class !== "deposit" && holdings.some((h) => h.item.snapshot_id != null)
        ? [...rateSources, securities]
        : rateSources;
    return (
      <tr
        key={group.id}
        data-unrated={group.sign === "unknown" && !group.archived ? true : undefined}
      >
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
          {group.archived ? (
            <small>Архивная позиция</small>
          ) : (
            group.closed && <small>Позиция закрыта</small>
          )}
          {!shared && date && (item.asset_class === "deposit" || date !== month.snapshot_date) && (
            <small>
              {item.asset_class === "deposit" ? "Отчёт " : "Цена "}
              {formatDate(date)}
            </small>
          )}
        </th>
        <td>{account ?? "Счёт не определён"}</td>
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
        <td>
          {group.sign === "unknown" && group.totals.result.known_kopecks !== null ? (
            <>
              <ResultValue amount={group.totals.result} signed={false} compact />
              <small>
                {group.totals.price_change.known_kopecks === null
                  ? "Только выплаты"
                  : "Итог неизвестен"}
              </small>
            </>
          ) : group.sign === "unknown" ? (
            group.archived ? (
              "Вне периода"
            ) : (
              "Без оценки"
            )
          ) : (
            <ResultValue amount={group.totals.result} compact />
          )}
        </td>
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
      <section
        className={sheet.section}
        id="result-table"
        ref={section}
        tabIndex={-1}
        aria-busy={ordering}
        aria-label="Активы и выплаты"
      >
        <ResultControls table={table} change={change} searching={searching} />
        {searchLimited && (
          <div role="alert">
            Поиск по тикерам и названиям из справочника недоступен.{" "}
            <button
              type="button"
              className={styles.action}
              onClick={() => void catalogue.refetch()}
            >
              Повторить
            </button>
          </div>
        )}
        {!searching && table.total > 0 && (
          <InvestmentStatus
            amounts={[
              ...totals.map((t) => t.amounts),
              ...selected.map((r) => r.group.totals),
            ].flatMap((t) => [t.result, ...(showPayouts ? [t.payouts] : [])])}
          />
        )}
        {searching ? (
          <UiV2Loading label="Ищем в справочнике бумаг…" />
        ) : table.total === 0 ? (
          <div role="status">
            {rows.length
              ? searchLimited
                ? "В отчёте совпадений нет."
                : "Совпадений нет."
              : "Нет позиций за этот период."}{" "}
            {(table.active || params.has("account") || params.has("asset_class")) && (
              <button
                type="button"
                className={styles.action}
                onClick={() =>
                  change({
                    filter: null,
                    q: null,
                    page: null,
                    ...(!rows.length ? { account: null, asset_class: null } : {}),
                  })
                }
              >
                {rows.length ? "Сбросить поиск и фильтр" : "Показать все счета и активы"}
              </button>
            )}
          </div>
        ) : (
          <div className={styles.scroll}>
            <table className={styles.table} aria-label="Результат по инструментам">
              <thead>
                <tr>
                  {heading("name", "Актив")}
                  {heading("account", "Счёт")}
                  {showCost && heading("value", "Стоимость")}
                  {showPayouts && heading("payouts", "Выплаты")}
                  {heading("result", "Результат")}
                  {showRates && heading("rate", "Годовых")}
                </tr>
              </thead>
              <tbody>{showRows}</tbody>
              <tfoot>
                {totals.map(({ label, amounts }) => (
                  <tr key={label}>
                    <th scope="row">{label}</th>
                    <td />
                    {showCost && <td />}
                    {showPayouts && (
                      <td>
                        <ResultValue amount={amounts.payouts} signed={false} compact />
                      </td>
                    )}
                    <td>
                      <ResultValue amount={amounts.result} compact />
                    </td>
                    {showRates && <td />}
                  </tr>
                ))}
              </tfoot>
            </table>
          </div>
        )}
        {!searching && (showCost || showRates || datedDeposits) && (
          <small className={sheet.muted}>
            {datedDeposits && "По вкладам каждая запись на дату отчёта считается отдельно. "}
            {showCost && (
              <>
                Стоимость на {formatDate(month.snapshot_date)}, если у позиции не указана другая
                дата.{" "}
              </>
            )}
            {showRates &&
              "XIRR бумаги относится к истории владения, ставка вклада — к условиям договора. "}
            {selected.some((r) => r.first?.shortRate) && `${shortPeriodWarning} `}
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
        open={params.has("instrument") && !searching}
        fallbackFocusId={focusId}
        onClose={() =>
          change({ instrument: null, page: table.page > 1 ? String(table.page) : null })
        }
      >
        {current ? (
          <div className={styles.lines}>
            <strong>Выбранный период · {periodLabel(window.period)}</strong>
            {current.group.archived && (
              <p>
                Архивная позиция. На начало и конец периода её не было, за период не было операций и
                выплат.
              </p>
            )}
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
                    <dt>{resultLabel(current.group.totals, "Результат")}</dt>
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
                cardLink={cardLink}
              />
            ))}
            {current.first.item.asset_class !== "deposit" && <p>{priceExplanation()}</p>}
            {validIsin(current.first.item.isin) && (
              <Link {...cardLink(current.first.item.isin)}>
                Карточка бумаги · результат покупок и сделки за всю историю →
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
