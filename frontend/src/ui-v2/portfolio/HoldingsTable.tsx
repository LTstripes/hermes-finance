import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { Link, useLocation, useSearchParams } from "react-router";
import {
  investmentResultsQuery,
  type InvestmentPosition,
  type InvestmentWindow,
} from "../../api/investmentResults";
import type { RiskAllocationResponse } from "../../api/riskAllocation";
import type { ReportingMonth } from "../../api/types";
import { formatDate, formatPercent } from "../../lib/format";
import { moneySharePercent, toKopecks } from "../../lib/money";
import { ASSET_CLASS_LABELS, unsupportedMetricReason } from "../../lib/riskSupportCopy";
import { Limits } from "../CapitalAllocationSheet";
import {
  filterHoldingRows,
  holdingContextLabel,
  holdingReturnsNavigation,
  rankedNonzeroHoldings,
  UNASSIGNED_CASH_KEY,
  type HoldingFilter,
  type HoldingRow,
} from "../capitalHoldings";
import sheet from "../ReportSheet.module.css";
import { useReturnsInvalidated } from "../returns/useReturnsInvalidated";
import { Segmented } from "../SelectionIndicator";
import { UiV2Loading, UiV2WidgetState } from "../UiV2StateBlocks";
import { moneyText } from "../valueFormat";
import { wholeMoneyText as whole } from "../wholeMoney";
import {
  classNames,
  colors,
  holdingMatch,
  instrumentFor,
  periodName,
  resultHref,
} from "./investmentPresentation";
import styles from "./Portfolio.module.css";
import { InvestmentStatus } from "./InvestmentStatus";
import { ResultValue } from "./ResultFigures";

type Mode = "account" | "risk_class";
type Row = { holding?: HoldingRow; result?: InvestmentPosition };
type Group = {
  key: string;
  label: string;
  rows: Row[];
  amount?: { amount: string; currency: string };
  share?: string | null;
};
const outside = "unallocated";
const riskKey = (value: string) => (value === "deposit" ? "deposits" : value);
const groupKey = (item: InvestmentPosition, mode: Mode) =>
  mode === "account" ? item.account : riskKey(item.asset_class);
function groupsFor(
  risk: RiskAllocationResponse | undefined,
  mode: Mode,
  visible: HoldingRow[],
  windows: InvestmentWindow[],
  filter: HoldingFilter,
) {
  const metric = mode === "account" ? risk?.allocation_by_account : risk?.allocation_by_asset_class;
  const unsupported = metric
    ? unsupportedMetricReason(metric.support.status, metric.support.reason_codes)
    : null;
  const groups: Group[] = !unsupported
    ? (metric?.items ?? [])
        .filter((item) => toKopecks(item.amount.amount) !== 0n)
        .map((item) => ({
          key: item.key,
          label:
            mode === "account"
              ? item.key === UNASSIGNED_CASH_KEY
                ? "Деньги без привязки к счёту"
                : item.label
              : (ASSET_CLASS_LABELS[item.key] ?? item.label),
          amount: item.amount,
          share: item.share_pct,
          rows: filterHoldingRows(visible, { kind: mode, value: item.key, label: item.label }).map(
            (holding) => ({ holding }),
          ),
        }))
    : [];
  const assigned = new Set(groups.flatMap((g) => g.rows.map((r) => r.holding?.key)));
  const other = visible.filter((r) => !assigned.has(r.key));
  // A sold instrument or an earlier placement can contribute without a closing balance.
  // Do not infer continuity from matching deposit or account names.
  const byId = new Map<string, InvestmentPosition>();
  for (const w of windows) for (const p of w.positions ?? []) byId.set(p.id, p);
  if (!filter && !unsupported)
    for (const position of byId.values()) {
      const key = groupKey(position, mode);
      let group = groups.find((g) => g.key === key);
      if (!group) {
        const label =
          mode === "account"
            ? windows.flatMap((w) => w.accounts ?? []).find((g) => g.id === key)?.label
            : classNames[position.asset_class];
        group = { key, label: label ?? "Счёт не определён", rows: [] };
        groups.push(group);
      }
      const matches = group.rows.filter(
        (row) => row.holding && holdingMatch(row.holding, position),
      );
      if (matches.length === 1 && !matches[0].result) matches[0].result = position;
      else group.rows.push({ result: position });
    }
  if (other.length)
    groups.push({
      key: outside,
      label: "Остальные строки · вне распределения",
      rows: other.map((holding) => ({ holding })),
    });
  return { groups, metric, unsupported };
}
function remainingPositions(count: number): string {
  const form = new Intl.PluralRules("ru").select(count);
  return `ещё ${count} ${form === "one" ? "позиция" : form === "few" ? "позиции" : "позиций"}`;
}
function groupFor(window: InvestmentWindow, mode: Mode, key: string) {
  return mode === "account"
    ? window.accounts?.find((g) => g.id === key)
    : window.classes?.find((g) => riskKey(g.id) === key);
}
function ResultCell({
  window,
  month,
  group,
  mode,
  row,
}: {
  window?: InvestmentWindow;
  month: ReportingMonth;
  group?: Group;
  mode: Mode;
  row?: Row;
}) {
  if (!window) return <td>—</td>;
  const category = group ? groupFor(window, mode, group.key) : undefined;
  const position =
    row && category
      ? window.positions?.find(
          (p) =>
            category.position_ids.includes(p.id) &&
            (row.result ? row.result.id === p.id : row.holding && holdingMatch(row.holding, p)),
        )
      : null;
  const amount = row
    ? position?.totals.result
    : group
      ? category?.totals.result
      : window.totals.result;
  const instrument = position && instrumentFor(position, window);
  const extra: Record<string, string> = {};
  if (position) extra.account = position.account;
  else if (category) extra[mode === "account" ? "account" : "asset_class"] = category.id;
  if (instrument) extra.instrument = instrument.id;
  const label = periodName(month, window.months);
  return (
    <td>
      {amount?.known_kopecks != null ? (
        <Link
          className={styles.resultLink}
          to={resultHref(month.id, window.months, extra)}
          title={`Открыть доходность · ${label}`}
        >
          <ResultValue amount={amount} compact />
        </Link>
      ) : (
        "—"
      )}
    </td>
  );
}

export function HoldingsTable({
  filter,
  month,
  resetFilter,
  rows,
  loading,
  errors,
  risk,
  retryRisk,
}: {
  filter: HoldingFilter;
  month: ReportingMonth;
  resetFilter: () => void;
  rows: HoldingRow[];
  loading: boolean;
  errors: { title: string; retry: () => void }[];
  risk?: RiskAllocationResponse;
  retryRisk: () => void;
}) {
  const location = useLocation();
  const [params, setParams] = useSearchParams();
  const mode: Mode =
    params.get("by") === "account" || (!params.has("by") && filter?.kind === "account")
      ? "account"
      : "risk_class";
  const options = investmentResultsQuery({ reportingMonthId: month.id });
  const query = useQuery(options);
  const stale = useReturnsInvalidated(options.queryKey);
  const section = (children: ReactNode) => (
    <section
      className={sheet.section}
      data-testid="capital-panel-capital-holdings-title"
      aria-labelledby="capital-holdings-title"
    >
      {children}
    </section>
  );
  const heading = <h2 id="capital-holdings-title">Счета и позиции</h2>;
  // Both snapshot rows and investment-only rows determine the groups and their actions.
  if (loading || query.isFetching)
    return section(
      <>
        <div className={sheet.sectionHead}>{heading}</div>
        <UiV2Loading label="Загружаем счета и позиции…" />
      </>,
    );
  const windows =
    query.isSuccess && !stale && query.data.snapshot_date === month.snapshot_date
      ? query.data.windows
      : [];
  const visible = rankedNonzeroHoldings(filterHoldingRows(rows, filter));
  const { groups, metric, unsupported } = groupsFor(risk, mode, visible, windows, filter);
  const denominator = unsupported ? null : metric?.denominator;
  const amounts = (group?: Group, row?: Row) =>
    ([1, 12] as const).map((count) => (
      <ResultCell
        key={count}
        window={windows.find((w) => w.months === count)}
        group={group}
        mode={mode}
        month={month}
        row={row}
      />
    ));
  const grouping = (value: Mode) => {
    const next = new URLSearchParams(params);
    next.set("by", value);
    next.delete("open");
    next.delete("more");
    setParams(next, { replace: true, preventScrollReset: true });
  };
  const toggle = (name: string, value: string) => {
    const next = new URLSearchParams(params);
    if (next.getAll(name).includes(value)) next.delete(name, value);
    else next.append(name, value);
    setParams(next, { replace: true, preventScrollReset: true });
  };
  return section(
    <>
      <div className={sheet.sectionHead}>
        {heading}
        <Segmented aria-label="Группировка позиций">
          <button
            type="button"
            aria-pressed={mode === "risk_class"}
            onClick={() => grouping("risk_class")}
          >
            По классам
          </button>
          <button
            type="button"
            aria-pressed={mode === "account"}
            onClick={() => grouping("account")}
          >
            По счетам
          </button>
        </Segmented>
      </div>
      {windows.length > 0 && groups.length > 0 && (
        <InvestmentStatus
          amounts={windows.flatMap((w) => [
            w.totals.result,
            ...(mode === "account" ? (w.accounts ?? []) : (w.classes ?? [])).map(
              (g) => g.totals.result,
            ),
            ...(w.positions ?? []).map((p) => p.totals.result),
          ])}
        />
      )}
      {filter && (
        <div className={styles.toolbar}>
          <span>Фильтр: {filter.label}</span>
          <button type="button" className={styles.action} onClick={resetFilter}>
            Сбросить
          </button>
        </div>
      )}
      {!risk ? (
        <UiV2WidgetState retry={retryRisk} />
      ) : unsupported ? (
        <UiV2WidgetState title={unsupported} />
      ) : null}
      {errors.map(({ title, retry }) => (
        <div key={title}>
          <h3>{title}</h3>
          <UiV2WidgetState retry={retry} />
        </div>
      ))}
      {!groups.length && !errors.length && risk && windows.length ? (
        <p>{filter ? "В фильтре нет строк." : "В закрытом отчёте нет строк капитала."}</p>
      ) : (
        <div className={styles.scroll}>
          <table className={styles.table} aria-label="Счета и позиции">
            <thead>
              <tr>
                <th scope="col">{mode === "account" ? "Счёт" : "Класс"}</th>
                <th scope="col">Стоимость</th>
                <th scope="col">Доля</th>
                <th scope="col">Результат за {periodName(month, 1).toLocaleLowerCase("ru")}</th>
                <th scope="col">За 12 мес.</th>
              </tr>
            </thead>
            {groups.map((group) => {
              const open =
                params.getAll("open").includes(group.key) !== Boolean(filter && group.rows.length);
              const more = params.getAll("more").includes(group.key);
              const asset = group.key === "deposits" ? "deposit" : group.key;
              const color =
                mode === "account"
                  ? "var(--accent)"
                  : asset === "cash"
                    ? "var(--c-cash)"
                    : (colors[asset as keyof typeof colors] ?? "var(--muted)");
              const back = location.pathname + location.search + location.hash;
              return (
                <tbody key={mode + group.key} data-testid="capital-holding-group">
                  <tr
                    className={styles.group}
                    data-testid={
                      mode === "account"
                        ? `capital-bucket-${group.key}`
                        : `capital-class-${group.key}`
                    }
                  >
                    <th scope="row">
                      <button
                        type="button"
                        className={styles.open}
                        aria-expanded={open}
                        disabled={!group.rows.length}
                        onClick={() => toggle("open", group.key)}
                      >
                        <span aria-hidden="true">
                          {group.rows.length ? (open ? "⌄ " : "› ") : ""}
                        </span>
                        <i style={{ backgroundColor: color }} />
                        {group.label}
                      </button>
                    </th>
                    <td title={group.amount ? moneyText(group.amount) : undefined}>
                      {whole(group.amount, "—")}
                    </td>
                    <td>
                      {group.share != null && (
                        <span className={styles.track}>
                          <i
                            style={{
                              width: `${Math.min(100, Math.max(0, Number(group.share)))}%`,
                              backgroundColor: color,
                            }}
                          />
                        </span>
                      )}
                      {formatPercent(group.share, { digits: 1, share: true })}
                    </td>
                    {amounts(group)}
                  </tr>
                  {(more ? group.rows : group.rows.slice(0, 3)).map((row) => {
                    const r = row.holding;
                    const target = r ? holdingReturnsNavigation(r, back) : null;
                    const share =
                      r?.includeInCapital &&
                      denominator &&
                      toKopecks(denominator.amount) > 0n &&
                      toKopecks(r.amount.amount) >= 0n &&
                      r.amount.currency === denominator.currency
                        ? moneySharePercent(r.amount.amount, denominator.amount)
                        : null;
                    const item = row.result;
                    const account = item
                      ? windows.flatMap((w) => w.accounts ?? []).find((g) => g.id === item.account)
                          ?.label
                      : null;
                    return (
                      <tr
                        className={styles.subrow}
                        key={r?.key ?? item?.id}
                        data-included={r?.includeInCapital}
                        data-testid={r ? `capital-holding-${r.key}` : undefined}
                        hidden={!open}
                      >
                        <th scope="row">
                          {r ? (
                            <>
                              {target?.href ? (
                                <Link to={target.href}>{r.name}</Link>
                              ) : (
                                <span title={target?.reason ?? undefined}>{r.name}</span>
                              )}
                              <small>
                                {holdingContextLabel(r)}
                                {r.name === "Без названия" && r.isin ? ` · ${r.isin}` : ""}
                                {(mode === "risk_class" || group.key === outside) && r.accountName
                                  ? ` · ${r.accountName}`
                                  : ""}
                              </small>
                              {!r.includeInCapital && <small>не входит в ликвидный капитал</small>}
                            </>
                          ) : (
                            <>
                              {item?.label}
                              <small>
                                {mode === "risk_class" && account ? `${account} · ` : ""}
                                {item?.period ? formatDate(item.period.end) : "Без оценки в снимке"}
                              </small>
                            </>
                          )}
                        </th>
                        <td title={r ? moneyText(r.amount) : undefined}>{whole(r?.amount, "—")}</td>
                        <td>{formatPercent(share, { digits: 1, share: true })}</td>
                        {amounts(group, row)}
                      </tr>
                    );
                  })}
                  {open && group.rows.length > 3 && (
                    <tr>
                      <td colSpan={5}>
                        <button
                          type="button"
                          className={styles.action}
                          onClick={() => toggle("more", group.key)}
                        >
                          {more ? "Свернуть" : remainingPositions(group.rows.length - 3)}
                        </button>
                      </td>
                    </tr>
                  )}
                </tbody>
              );
            })}
            <tfoot>
              <tr>
                <th scope="row">Итого</th>
                <td title={denominator ? moneyText(denominator) : undefined}>
                  {whole(denominator, "—")}
                </td>
                <td>{denominator && toKopecks(denominator.amount) > 0n ? "100%" : "—"}</td>
                {amounts()}
              </tr>
            </tfoot>
          </table>
        </div>
      )}
      {!windows.length && (
        <UiV2WidgetState
          title="Результаты инвестиций недоступны"
          retry={() => void query.refetch()}
        />
      )}
      {metric && !unsupported && (
        <Limits
          metric={{
            ...metric,
            support: {
              ...metric.support,
              reason_codes: metric.support.reason_codes.filter(
                (r) => mode !== "account" || r !== "cash_not_account_linked",
              ),
            },
          }}
          title={mode === "account" ? "По счетам" : "По классам активов"}
        />
      )}
      <div className={styles.footer}>
        <span>
          Стоимость и доли по ликвидным активам до вычета долгов. Результат включает выплаты, в том
          числе по закрытым позициям.
        </span>
        <Link to={resultHref(month.id, 12)}>К доходности →</Link>
      </div>
    </>,
  );
}
