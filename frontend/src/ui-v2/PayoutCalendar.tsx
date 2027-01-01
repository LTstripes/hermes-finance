import { useQuery } from "@tanstack/react-query";
import { Link, useLocation, useNavigate, useSearchParams } from "react-router";
import { getCashFlowLadder } from "../api/cashFlowLadder";
import { getRiskAllocation, type RiskConcentrationMetric } from "../api/riskAllocation";
import { DepositEstimates } from "./DepositEstimates";
import { IncomeColumns } from "./IncomeColumns";
import {
  eventStatus,
  localDay,
  incompleteMonth,
  payoutEvidence,
  periodInfo,
  type PayoutSelection,
} from "./payoutPeriod";
import { queryKeys } from "../queryClient";
import { EarlierPayments, PayoutDates } from "./PayoutPeriodControls";
import { isQueryReady, UiV2WidgetState, UiV2Loading } from "./UiV2StateBlocks";
import { moneyText } from "./valueFormat";
import { validIsin } from "./returns/navigation";
import type { PayoutCalendarMonth, PayoutCalendarItem, PayoutCalendarScope } from "../api/payouts";
import type { Instrument, MoneyValue, ReportingMonth } from "../api/types";
import {
  formatDate,
  formatMoney,
  formatMonth,
  shortMonthLabel,
  formatPercent,
} from "../lib/format";
import { ComparisonDetails } from "./PayoutComparison";
import styles from "./UiV2PayoutForecast.module.css";
import { wholeMoneyText } from "./wholeMoney";
import { hasDepositSnapshots, noDepositSnapshots, interestNote } from "./incomeForecast";

// Aggregate authoritative calendar buckets exactly, keeping currencies separate.
export function calendarTotal(values: MoneyValue[], round = false): string {
  const totals = new Map<string, bigint>();
  for (const value of values) {
    if (!/^-?\d+\.\d{2}$/.test(value.amount)) return "Не определён";
    totals.set(
      value.currency,
      (totals.get(value.currency) ?? 0n) + BigInt(value.amount.replace(".", "")),
    );
  }
  if (!totals.size) return formatMoney("0.00");
  return [...totals]
    .map(([currency, minor]) => {
      const absolute = minor < 0n ? -minor : minor;
      const amount = `${minor < 0n ? "-" : ""}${absolute / 100n}.${String(absolute % 100n).padStart(2, "0")}`;
      if (round && totals.size === 1 && currency === "RUB")
        return wholeMoneyText({ amount, currency });
      return formatMoney(amount, { currency: currency === "RUB" ? "₽" : currency });
    })
    .join(" · ");
}

function payoutKindLabel(kind: string): string {
  const labels: Record<string, string> = {
    coupon: "Купон",
    dividend: "Дивиденд",
    redemption: "Возврат номинала",
    interest: "Проценты",
    other: "Другая выплата",
  };
  return labels[kind] ?? "Другая выплата";
}

function payoutCountLabel(count: number) {
  if (count % 100 >= 11 && count % 100 <= 14) return "выплат";
  return count % 10 === 1 ? "выплата" : count % 10 >= 2 && count % 10 <= 4 ? "выплаты" : "выплат";
}

function keyOf(row: { year: number; month: number }) {
  return `${row.year}-${String(row.month).padStart(2, "0")}`;
}

function InstrumentName({
  instrument,
  accountId,
  fallback,
}: {
  instrument?: Instrument;
  accountId: number | null;
  fallback: string;
}) {
  const location = useLocation();
  const back = location.pathname + location.search + location.hash;
  const params = new URLSearchParams({ back });
  if (accountId != null) params.set("capital_account", String(accountId));
  const name = instrument
    ? instrument.short_name === undefined
      ? instrument.name
      : (instrument.short_name ?? "Без названия")
    : fallback;
  return instrument?.isin && validIsin(instrument.isin) ? (
    <Link
      to={`/v2/returns/instrument/${encodeURIComponent(instrument.isin)}?${params}`}
      title={instrument.name}
    >
      {name}
    </Link>
  ) : (
    <strong>{name}</strong>
  );
}

function Concentration({
  metric,
  title,
  instrumentById,
}: {
  metric: RiskConcentrationMetric;
  title: string;
  instrumentById: ReadonlyMap<number, Instrument>;
}) {
  const known = metric.support.status === "supported";
  if (!metric.items.length && known) return null;
  return (
    <section className={styles.leaders}>
      <h3>{title}</h3>
      {known ? (
        <>
          <p>
            Топ-{metric.top_n} · {metric.is_approximate && "≈ "}
            {wholeMoneyText(metric.top_amount)}
            {" из "}
            {wholeMoneyText(metric.denominator)} ·{" "}
            {formatPercent(metric.top_share_pct, { digits: 1, empty: "—" })}
          </p>
          {metric.items.map((item) => (
            <div className={styles.rank} key={item.key}>
              <div>
                <InstrumentName
                  instrument={
                    item.instrument_id != null ? instrumentById.get(item.instrument_id) : undefined
                  }
                  accountId={item.account_id}
                  fallback={item.short_name ?? item.label}
                />
                <small>
                  {item.account_name}
                  {item.event_count != null && ` · событий ${item.event_count}`}
                </small>
              </div>
              <div>
                {item.is_approximate && "≈ "}
                {wholeMoneyText(item.amount)}
                <small>{formatPercent(item.share_pct, { digits: 1, empty: "—" })}</small>
              </div>
            </div>
          ))}
        </>
      ) : (
        <p className="muted">Нет подтверждённой базы для сравнения.</p>
      )}
      {metric.excluded.length > 0 && (
        <p className="muted">Не вошло в расчёт · {metric.excluded.length}</p>
      )}
    </section>
  );
}

function PaymentRows({
  items,
  instrumentById,
  label,
  scope,
}: {
  items: PayoutCalendarItem[];
  instrumentById: ReadonlyMap<number, Instrument>;
  label: string;
  scope?: PayoutCalendarScope;
}) {
  return (
    <table className={styles.payments} aria-label={label}>
      <thead>
        <tr>
          <th scope="col">Дата</th>
          <th scope="col">Бумага / счёт</th>
          <th scope="col">Вид</th>
          <th scope="col">Сумма</th>
        </tr>
      </thead>
      <tbody>
        {[...items]
          .sort((a, b) => a.expected_date.localeCompare(b.expected_date))
          .map((item) => (
            <tr key={`${item.source_kind}-${item.source_id}-${item.expected_date}`}>
              <td>{formatDate(item.expected_date)}</td>
              <td>
                <InstrumentName
                  instrument={instrumentById.get(item.instrument_id)}
                  accountId={item.account_id}
                  fallback={item.short_name ?? "Без названия"}
                />
                <small>{item.account_name}</small>
                <small
                  title={
                    item.source_as_of_date
                      ? `Источник от ${formatDate(item.source_as_of_date)}`
                      : undefined
                  }
                >
                  {eventStatus(item, localDay())}
                </small>
              </td>
              <td>
                {payoutKindLabel(item.flow_type)}
                {item.flow_type === "redemption" ? <small>возврат капитала, не доход</small> : null}
              </td>
              <td
                className={styles.paymentAmount}
                title={calendarTotal([item.expected_net_amount])}
              >
                <span className={styles.amount}>
                  {item.is_approximate ? "≈ " : ""}
                  {wholeMoneyText(item.expected_net_amount)}
                </span>
                {scope && (item.flow_type === "coupon" || item.flow_type === "dividend") && (
                  <ComparisonDetails
                    kind={item.flow_type}
                    data={
                      item.flow_type === "coupon"
                        ? item.payout_comparison
                        : item.dividend_comparison
                    }
                    scope={scope}
                    comparisonKey={item.comparison_key}
                  />
                )}
              </td>
            </tr>
          ))}
      </tbody>
    </table>
  );
}

export function PayoutCalendar({
  selection,
  calendar,
  instrumentById,
  month,
  revision,
  current,
  version,
}: {
  selection: PayoutSelection;
  calendar: PayoutCalendarMonth[];
  instrumentById: ReadonlyMap<number, Instrument>;
  month: ReportingMonth;
  revision: number;
  current: boolean;
  version: string;
}) {
  const [params] = useSearchParams();
  const location = useLocation();
  const navigate = useNavigate();
  const short = selection.range !== 12;
  const key = params.get("payoutMonth");
  function show(next: string) {
    const query = new URLSearchParams(params);
    query.set("payoutMonth", next);
    navigate(
      { search: query.toString(), hash: location.hash },
      { replace: true, preventScrollReset: true },
    );
  }
  const ladderQuery = useQuery({
    // The revision is local to this mount. A write must retire all older
    // revisions and anchors, including those reused after another entry.
    queryKey: [...queryKeys.cashFlowLadder(month.id), current, selection.from, version, revision],
    queryFn: ({ signal }) => getCashFlowLadder(month.id, signal, current, selection.from, version),
    staleTime: 0,
  });
  const risk = useQuery({
    queryKey: [...queryKeys.riskAllocation(month.id, 5, version), revision],
    queryFn: ({ signal }) => getRiskAllocation(month.id, 5, version, signal),
    staleTime: 0,
  });
  const allocation =
    isQueryReady(risk) &&
    risk.data?.reporting_month_id === month.id &&
    risk.data?.as_of_date === month.snapshot_date
      ? risk.data
      : null;
  const ladder =
    isQueryReady(ladderQuery) &&
    ladderQuery.data?.as_of_date === month.snapshot_date &&
    ladderQuery.data.forecast_version === version &&
    (!ladderQuery.data.period || ladderQuery.data.period.from_date === selection.from)
      ? ladderQuery.data
      : null;
  const info = ladder && periodInfo(ladder, selection.range);
  const window = info?.window;
  const waiting = ladderQuery.isPending || ladderQuery.isFetching;
  // The calendar is sparse. The ladder supplies the complete 12-month axis
  // and estimates. Do not invent event dates, or add an estimate to dated interest.
  const calendarByKey = new Map(calendar.map((entry) => [keyOf(entry), entry]));
  const estimateKeys = new Set(ladder?.months.map(keyOf));
  // A year from a snapshot in the middle of a month can span 13 calendar
  // months. Keep the final dated bucket without extending the estimate.
  const edge = calendar.filter((row) => !estimateKeys.has(keyOf(row)));
  const periods = [...(ladder?.months ?? []), ...edge].sort((a, b) =>
    keyOf(a).localeCompare(keyOf(b)),
  );
  const hasSnapshots = hasDepositSnapshots(ladder);
  const hasInterest = calendar.some((entry) =>
    entry.items.some((item) => item.flow_type === "interest"),
  );
  const broader =
    hasInterest || calendar.some((entry) => entry.items.some((item) => item.flow_type === "other"));
  const selected = key
    ? periods.find((row) => keyOf(row) === key)
    : (periods.find((row) => calendarByKey.get(keyOf(row))?.items.length) ?? periods[0]);
  const selectedEntry = selected && calendarByKey.get(keyOf(selected));
  const selectedLabel = selected ? formatMonth(selected.year, selected.month) : "";
  const label = short ? `за ${selection.range} дней` : selectedLabel;
  const dated = short
    ? window
      ? calendar
          .flatMap((row) => row.items)
          .filter(
            (item) => item.expected_date >= window.from_date && item.expected_date < window.to_date,
          )
      : []
    : (selectedEntry?.items ?? []);
  const passive = dated.filter((item) => item.flow_type !== "redemption");
  const principal = dated.filter((item) => item.flow_type === "redemption");
  const estimate = short
    ? window?.deposit_interest_estimate
    : selected && "deposit_interest" in selected
      ? selected.deposit_interest
      : undefined;
  const amount = short ? window?.passive_income : selectedEntry?.passive_net;
  const repayment = short ? window?.redemption_principal : selectedEntry?.redemption;
  const partial = short
    ? (info?.unresolved ??
      calendar.some(
        (entry) =>
          entry.actual_attribution_coverage === "unknown" &&
          window &&
          keyOf(entry) >= window.from_date.slice(0, 7) &&
          keyOf(entry) <= (info?.last ?? window.to_date).slice(0, 7),
      ))
    : selectedEntry?.actual_attribution_coverage === "unknown";
  const estimates = hasSnapshots && !!ladder?.months.length;
  const columns = periods.map((row) => {
    const title = formatMonth(row.year, row.month);
    const entry = calendarByKey.get(keyOf(row));
    const monthEvidence = ladder?.forecast?.months.find((bucket) => bucket.month === keyOf(row));
    const deposit =
      "deposit_interest" in row && monthEvidence?.deposit_estimate !== null
        ? row.deposit_interest
        : null;
    const evidence = payoutEvidence(
      entry?.items ?? [],
      entry?.actual_attribution_coverage === "unknown" || incompleteMonth(ladder, keyOf(row)),
    );
    const paid = monthEvidence
      ? monthEvidence.dated_income === null
        ? null
        : { amount: monthEvidence.dated_income, currency: "RUB" }
      : evidence.income
        ? entry?.passive_net
        : null;
    return {
      key: keyOf(row),
      label: title,
      tick: shortMonthLabel(row.year, row.month, false),
      values: [paid?.amount ?? null, deposit?.amount ?? null],
      content: (
        <>
          <b>{title}</b>
          <strong>{paid ? `≈ ${moneyText(paid)} по датам` : "Нет датированных выплат"}</strong>
          {deposit && estimates && <span>Вклады без даты · ≈ {moneyText(deposit)}</span>}
          {evidence.principal && entry && (
            <span>Возврат капитала · {moneyText(entry.redemption)}</span>
          )}
          {entry?.actual_attribution_coverage === "unknown" && <span>Известная часть</span>}
        </>
      ),
    };
  });
  const deposits =
    !hasSnapshots || (!short && ladder?.forecast?.totals.deposit_estimate === null)
      ? undefined
      : short
        ? window?.deposit_interest_estimate && [window.deposit_interest_estimate]
        : ladder?.months.map((row) => row.deposit_interest);
  const datedIncome = window
    ? [window.passive_income]
    : broader
      ? calendar.map((entry) => entry.passive_net)
      : calendar.flatMap((entry) => [entry.coupon, entry.dividend]);
  const redemptions = window
    ? [window.redemption_principal]
    : calendar.map((entry) => entry.redemption);
  const evidence = short
    ? payoutEvidence(dated, !!partial || !!info?.incomplete)
    : payoutEvidence(
        calendar.flatMap((entry) => entry.items),
        !!info?.incomplete ||
          calendar.some((entry) => entry.actual_attribution_coverage === "unknown"),
      );
  if (info?.annual) {
    evidence.income = info.annual.totals.dated_income !== null;
    evidence.principal = info.annual.totals.principal !== null;
  }
  const selectedIncome = short
    ? evidence.income
    : payoutEvidence(dated, partial || !!(selected && incompleteMonth(ladder, keyOf(selected))))
        .income;
  const separateEstimate = window?.deposit_estimates?.some((row) => !row.included_in_forecast);
  const range = ladder?.months;
  const coverage = range?.length
    ? formatMonth(range[0].year, range[0].month) +
      " – " +
      formatMonth(range[range.length - 1].year, range[range.length - 1].month)
    : null;
  return (
    <div className={styles.calendar}>
      {ladder && <PayoutDates selection={selection} ladder={ladder} />}
      <dl className={styles.totals}>
        {(!short || window) && (
          <div>
            <dt>{short || broader ? "Доход по датам" : "Прогноз дохода · купоны и дивиденды"}</dt>
            <dd title={evidence.income ? calendarTotal(datedIncome) : undefined}>
              {info?.annual?.status === "confirmed_empty"
                ? "0 ₽"
                : evidence.income
                  ? `≈ ${calendarTotal(datedIncome, true)}`
                  : "—"}
            </dd>
          </div>
        )}
        {ladder && (
          <div>
            <dt>
              {separateEstimate ? "Вклады · добавлено к прогнозу" : "Вклады · оценка без даты"}
            </dt>
            <dd title={deposits?.length ? calendarTotal(deposits) : undefined}>
              {deposits?.length ? `≈ ${calendarTotal(deposits, true)}` : "—"}
            </dd>
          </div>
        )}
        {(!short || window) && (
          <div>
            <dt>Возврат номинала · не доход</dt>
            <dd title={evidence.principal ? calendarTotal(redemptions) : undefined}>
              {evidence.principal ? calendarTotal(redemptions, true) : "—"}
            </dd>
          </div>
        )}
      </dl>
      {separateEstimate && (
        <p className="muted tiny">
          Для счетов с процентами по датам оценку повторно не прибавляем.
        </p>
      )}
      {short &&
        window &&
        info?.income &&
        window.deposit_estimates?.some((row) => row.included_in_forecast) && (
          <div className={styles.rank}>
            <strong>
              {evidence.income ? "Прогноз дохода" : "Только оценка процентов по вкладам"}
            </strong>
            <strong title={moneyText(info.income)}>≈ {wholeMoneyText(info.income)}</strong>
          </div>
        )}
      {ladder && !hasSnapshots && (
        <p className="muted tiny">
          {info && info.from < ladder.as_of_date
            ? "Снимок позже начала периода. Оценка процентов недоступна."
            : noDepositSnapshots}
        </p>
      )}
      {!short && coverage && estimates && (
        <p className="muted tiny">Оценка по вкладам · {coverage} · при неизменных условиях</p>
      )}
      {!short && hasInterest && estimates && <p className="muted tiny">{interestNote}</p>}
      {!short && estimates && edge.length > 0 && (
        <p className="muted tiny">
          За пределами оценки по вкладам показаны только выплаты с датой.
        </p>
      )}
      <div className={styles.heading}>
        <h3>{selection.report || selection.historical ? "План выплат" : "Ожидаемые выплаты"}</h3>
      </div>
      {!short && !waiting && columns.length > 0 && (
        <IncomeColumns
          label="Прогноз выплат по месяцам"
          grouped={hasInterest}
          columns={columns}
          layers={
            estimates
              ? [
                  ["Доход по датам", "var(--c-bond)"],
                  ["Проценты без даты · оценка", "var(--c-dep)"],
                ]
              : [["Доход по датам, без возврата капитала", "var(--c-bond)"]]
          }
          selected={selected && keyOf(selected)}
          onSelect={(index) => show(columns[index].key)}
        />
      )}
      <div className={styles.calendarGrid}>
        <section>
          {!short && periods.length > 0 && (
            <label className={styles.period}>
              Месяц выплат
              <select
                value={selected ? keyOf(selected) : ""}
                onChange={(event) => show(event.target.value)}
              >
                {!selected && <option value="">Выбери месяц</option>}
                {periods.map((entry) => (
                  <option key={keyOf(entry)} value={keyOf(entry)}>
                    {formatMonth(entry.year, entry.month)}
                  </option>
                ))}
              </select>
            </label>
          )}
          {!ladder &&
            (waiting ? (
              <UiV2Loading label="Уточняем проценты и выплаты…" />
            ) : (
              <UiV2WidgetState
                title="Оценка процентов и прогноз по дням недоступны"
                retry={() => void ladderQuery.refetch()}
              />
            ))}
          {(short ? !!window : !!selected) ? (
            <>
              <div className={styles.rank}>
                <span>
                  По датам · {passive.length} {payoutCountLabel(passive.length)}
                </span>
                {amount && selectedIncome && <strong>≈ {wholeMoneyText(amount, "—")}</strong>}
              </div>
              {partial && (
                <p className="muted tiny">Полнота неизвестна. Показаны только известные выплаты.</p>
              )}
              {passive.length ? (
                <PaymentRows
                  key={revision}
                  label={`Выплаты ${label}`}
                  items={passive}
                  instrumentById={instrumentById}
                  scope={{
                    monthId: month.id,
                    forecastVersion: version,
                    current,
                    fromDate: selection.report ? undefined : selection.from,
                  }}
                />
              ) : (
                <p className="muted">Нет сохранённых выплат.</p>
              )}
              {hasSnapshots && estimate && !/^-?0(?:\.0+)?$/.test(estimate.amount) && (
                <div className={styles.rank}>
                  <span>
                    Проценты по вкладам
                    <small>
                      Оценка без точной даты
                      {!short &&
                        passive.some((item) => item.flow_type === "interest") &&
                        " · показана отдельно от датированных процентов"}
                    </small>
                  </span>
                  <strong>≈ {wholeMoneyText(estimate)}</strong>
                </div>
              )}
              {short && window && <DepositEstimates upcoming={window} />}
              {principal.length > 0 && (
                <>
                  <div className={styles.rank}>
                    <h3>Возврат капитала</h3>
                    <strong>{wholeMoneyText(repayment)}</strong>
                  </div>
                  <PaymentRows
                    label={`Возврат капитала ${label}`}
                    items={principal}
                    instrumentById={instrumentById}
                  />
                </>
              )}
            </>
          ) : (
            !short &&
            ladder && (
              <p>
                {calendar.length
                  ? "Выбранного месяца нет в календаре."
                  : "На этом горизонте нет сохранённых выплат."}
              </p>
            )
          )}
          {ladder && <EarlierPayments ladder={ladder} today={selection.today} />}
        </section>
        {allocation?.payout_concentration && allocation.redemption_concentration ? (
          <aside>
            <h3>Концентрация выплат</h3>
            <p className="muted tiny">
              За 12 месяцев ·{" "}
              {month.status === "closed" ? "прогноз при закрытии" : "прогноз отчёта"} · без оценок
              по вкладам
            </p>
            <Concentration
              metric={allocation.payout_concentration}
              title="Крупнейшие плательщики"
              instrumentById={instrumentById}
            />
            <Concentration
              metric={allocation.redemption_concentration}
              title="Крупнейшие погашения"
              instrumentById={instrumentById}
            />
          </aside>
        ) : risk.isFetching ? (
          <UiV2Loading label="Проверяем концентрацию…" />
        ) : (
          <UiV2WidgetState
            title="Концентрация выплат недоступна"
            retry={() => void risk.refetch()}
          />
        )}
      </div>
    </div>
  );
}
