import { Segmented } from "../SelectionIndicator";
import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { StatementReturns, type StatementMonth } from "./StatementReturns";
import { PortfolioRates, type SelectedRates } from "./PortfolioRates";
import {
  portfolioMode,
  portfolioModes,
  savePortfolioSelection,
  savedPortfolioSelection,
  type PortfolioMode,
} from "./portfolioSelection";
import { Link, useLocation, useSearchParams } from "react-router";
import { apiRequest } from "../../api/client";
import { rememberInstrumentScroll } from "../instrumentScroll";
import sheet from "../ReportSheet.module.css";
import { UiV2Shell } from "../UiV2Shell";
import { UiV2Loading, UiV2WidgetState } from "../UiV2StateBlocks";
import { UiV2Tabs } from "../UiV2Tabs";
import { displayMetric, periodLabel, validDate, type Period } from "./model";
import { validIsin } from "./navigation";
import styles from "./AssetResult.module.css";
import { useReturnsInvalidated } from "./useReturnsInvalidated";

const classNames = {
  stock: "Акции",
  bond: "Облигации",
  deposit: "Вклады",
  gold: "Золото",
  other: "Прочее",
} as const;
const componentNames = {
  price: "Изменение цены",
  coupon: "Купоны",
  dividend: "Дивиденды",
  interest: "Полученные проценты",
  realized: "Результат продаж",
  unrealized: "Изменение стоимости остатка",
} as const;
type AssetClass = keyof typeof classNames;
const classes = Object.keys(classNames) as AssetClass[];
type Position = {
  id: string;
  label: string;
  scope: string;
  account_label: string;
  isin: string | null;
  amount_kopecks: string | null;
  partial: boolean;
  period: Period | null;
  components: { kind: keyof typeof componentNames; amount_kopecks: string | null }[];
};
type Result = {
  performance?: SelectedRates;
  statement_month?: StatementMonth | null;
  amount_kopecks: string | null;
  partial: boolean;
  period: Period | null;
  rate: string | null;
  rate_method: string | null;
  rate_period: Period | null;
  scopes: { id: string; label: string; account_id?: number | null }[];
  classes: { id: AssetClass; amount_kopecks: string | null; partial: boolean; items: Position[] }[];
};
const money = (value: string | null) =>
  displayMetric({ value, unit: "kopecks", estimate: false, method: "", reason_codes: [] }, true);

function accountChoices(scopes: Result["scopes"]) {
  const groups = new Map<string, { label: string; members: string[] }>();
  for (const scope of scopes) {
    const key = scope.account_id == null ? scope.id : "account:" + scope.account_id;
    const group = groups.get(key) ?? { label: scope.label, members: [] };
    group.members.push(scope.id);
    if (scope.id === key) group.label = scope.label;
    groups.set(key, group);
  }
  return Array.from(groups.values(), (group) => ({
    ...group,
    value: JSON.stringify(group.members.sort()),
    label: [...groups.values()].some((other) => other !== group && other.label === group.label)
      ? group.label +
        (group.members.every((id) => id.startsWith("source:")) ? " · бумаги" : " · учётный счёт")
      : group.label,
  }));
}

function PeriodPicker({
  start,
  end,
  apply,
}: {
  start: string;
  end: string;
  apply: (s: string, e: string) => void;
}) {
  const [from, setFrom] = useState(start),
    [to, setTo] = useState(end);
  return (
    <details className={styles.period}>
      <summary>
        {start && end && validDate(start) && validDate(end)
          ? periodLabel({ start, end })
          : "Вся история"}
      </summary>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          if (validDate(from) && validDate(to) && from < to) apply(from, to);
        }}
      >
        <label>
          Начальная оценка
          <input type="date" required value={from} onChange={(e) => setFrom(e.target.value)} />
        </label>
        <label>
          Конечная оценка
          <input type="date" required value={to} onChange={(e) => setTo(e.target.value)} />
        </label>
        <button type="submit" disabled={!validDate(from) || !validDate(to) || from >= to}>
          Применить
        </button>
        {(start || end) && (
          <button type="button" onClick={() => apply("", "")}>
            Вся история
          </button>
        )}
      </form>
    </details>
  );
}

function Item({ item, back }: { item: Position; back: string }) {
  const detail = new URLSearchParams({
    back,
    detail_scope: item.scope,
    detail_start: item.period?.start ?? "unavailable",
    detail_end: item.period?.end ?? "unavailable",
  });
  return (
    <div className={styles.item}>
      <div className={styles.line}>
        <strong>{item.label}</strong>
        <span>{money(item.amount_kopecks)}</span>
      </div>
      <div className={styles.meta}>
        {[
          item.account_label,
          item.period && periodLabel(item.period),
          item.partial && "Частичный результат",
        ]
          .filter(Boolean)
          .join(" · ")}
      </div>
      {item.components.length > 0 && (
        <dl className={styles.components}>
          {item.components.map((part) => (
            <div key={part.kind}>
              <dt>{componentNames[part.kind]}</dt>
              <dd>{money(part.amount_kopecks)}</dd>
            </div>
          ))}
        </dl>
      )}
      {item.isin && validIsin(item.isin) && (
        <Link
          to={`/v2/returns/instrument/${item.isin}?${detail}`}
          onClick={rememberInstrumentScroll}
        >
          Карточка бумаги и результат покупок →
        </Link>
      )}
    </div>
  );
}

export default function AssetResult() {
  const location = useLocation();
  const [params, setParams] = useSearchParams();
  const mode = portfolioMode(params);
  useEffect(() => savePortfolioSelection(params), [params]);
  const raw = params.getAll("asset_class");
  const chosen = classes.filter((c) => !raw.length || raw.includes(c));
  const scopes = params.getAll("scope").sort();
  const scope = scopes.length ? JSON.stringify(scopes) : "";
  const start = params.get("start") ?? "",
    end = params.get("end") ?? "";
  const validPeriod = (!start && !end) || (validDate(start) && validDate(end) && start < end);
  const filters = new URLSearchParams();
  if (mode === "broker") filters.set("mode", "broker");
  if (raw.length) for (const c of chosen) filters.append("asset_class", c);
  for (const member of scopes) filters.append("scope", member);
  if (start) filters.set("start", start);
  if (end) filters.set("end", end);
  const key = ["returns", "asset-result", filters.toString()];
  const query = useQuery({
    queryKey: key,
    queryFn: ({ signal }) => apiRequest<Result>("/api/returns/asset-result?" + filters, { signal }),
    enabled: chosen.length > 0 && validPeriod,
  });
  const invalidated = useReturnsInvalidated(key);
  const data = !invalidated && !query.isError ? query.data : undefined;
  // Relative lengths are presentation only; every displayed sum comes from the API.
  const largest = Math.max(
    0,
    ...(data?.classes.map((group) => Math.abs(Number(group.amount_kopecks))) ?? []),
  );
  const choices = accountChoices(data?.scopes ?? []);
  function change(values: Record<string, string[]>) {
    const next = new URLSearchParams(params);
    for (const [name, items] of Object.entries(values)) {
      next.delete(name);
      for (const v of items) next.append(name, v);
    }
    setParams(next);
  }
  function switchMode(nextMode: PortfolioMode) {
    const next = new URLSearchParams(params);
    if (nextMode === "custom" && mode !== "custom") {
      const saved = new URLSearchParams(savedPortfolioSelection(true));
      for (const key of ["asset_class", "scope"])
        for (const value of saved.getAll(key)) next.append(key, value);
    }
    next.set("mode", nextMode);
    if (nextMode !== "custom") {
      next.delete("asset_class");
      next.delete("scope");
    }
    setParams(next);
  }
  function toggle(c: AssetClass) {
    const next = classes.filter((k) => (k === c ? !chosen.includes(k) : chosen.includes(k)));
    change({ asset_class: next.length === classes.length ? [] : next.length ? next : ["none"] });
  }
  return (
    <UiV2Shell active="returns" showRefresh={false} header={<h1>Доходность</h1>}>
      <div className={sheet.sheet}>
        <UiV2Tabs
          label="Разделы доходности"
          tabs={[
            { label: "По счетам", to: "/v2/returns?view=overview", active: false },
            { label: "По составу", to: location.pathname + location.search, active: true },
            { label: "По месяцам", to: "/v2/returns/account", active: false },
          ]}
        />
        <section className={sheet.section}>
          <div className={styles.toolbar}>
            <h2>Результат портфеля</h2>
            <PeriodPicker
              key={start + "/" + end}
              start={start}
              end={end}
              apply={(a, b) => change({ start: a ? [a] : [], end: b ? [b] : [] })}
            />
          </div>
          <Segmented aria-label="Состав портфеля">
            {Object.entries(portfolioModes).map(([key, label]) => (
              <button
                key={key}
                type="button"
                aria-pressed={mode === key}
                onClick={() => switchMode(key as PortfolioMode)}
              >
                {label}
              </button>
            ))}
          </Segmented>
          {mode === "custom" && (
            <>
              <fieldset className={styles.filters}>
                <legend>Включить в расчёт</legend>
                {classes.map((c) => (
                  <label key={c}>
                    <input
                      type="checkbox"
                      checked={chosen.includes(c)}
                      onChange={() => toggle(c)}
                    />
                    {classNames[c]}
                  </label>
                ))}
              </fieldset>
              <label className={styles.account}>
                Счёт{" "}
                <select
                  value={scope}
                  onChange={(e) =>
                    change({
                      scope:
                        choices.find((option) => option.value === e.target.value)?.members ?? [],
                    })
                  }
                >
                  <option value="">Все счета</option>
                  {scope && !choices.some((s) => s.value === scope) && (
                    <option value={scope}>Выбранный счёт</option>
                  )}
                  {choices.map((s) => (
                    <option key={s.value} value={s.value}>
                      {s.label}
                    </option>
                  ))}
                </select>
              </label>
            </>
          )}
          {!chosen.length ? (
            <p>Выбери хотя бы один класс активов.</p>
          ) : !validPeriod ? (
            <p>Проверь границы периода. Начальная оценка должна быть раньше конечной.</p>
          ) : query.isError ? (
            <UiV2WidgetState retry={() => void query.refetch()} />
          ) : !data ? (
            <UiV2Loading label="Считаем результат портфеля…" />
          ) : (
            <>
              <div className={styles.total}>
                <span className={sheet.figureLabel}>
                  {data.performance?.pnl_kopecks != null
                    ? "Результат за расчётный период"
                    : data.partial
                      ? "Известная часть результата"
                      : "Результат выбранных активов"}
                </span>
                <strong className={sheet.hero}>
                  {money(data.performance?.pnl_kopecks ?? data.amount_kopecks)}
                </strong>
                {data.rate !== null &&
                  data.rate_method === "modified_dietz" &&
                  data.rate_period && (
                    <span>
                      {displayMetric({
                        value: data.rate,
                        unit: "fraction",
                        method: "",
                        reason_codes: [],
                        estimate: false,
                      })}{" "}
                      · Modified Dietz · {periodLabel(data.rate_period)}
                    </span>
                  )}
              </div>
              {data.performance && <PortfolioRates data={data.performance} scopes={data.scopes} />}
              {mode === "broker" && data.statement_month && (
                <StatementReturns month={data.statement_month} />
              )}
              {data.performance?.pnl_kopecks != null &&
                data.amount_kopecks != null &&
                (data.partial || data.performance.pnl_kopecks !== data.amount_kopecks) && (
                  <p className={styles.meta}>
                    По раскрытым позициям · {money(data.amount_kopecks)}. Даты указаны в деталях.
                  </p>
                )}
              {data.partial && data.performance?.pnl_kopecks == null && (
                <p className={sheet.gapNote}>
                  {data.amount_kopecks === null
                    ? "Для выбранного состава пока нет подтверждённого результата."
                    : "В сумму вошли подтверждённые результаты. Даты и состав — в деталях каждого актива."}
                </p>
              )}
              <div className={styles.groups}>
                {data.classes.map((group) => (
                  <details key={group.id}>
                    <summary>
                      <span>{classNames[group.id]}</span>
                      {group.partial && group.amount_kopecks !== null && (
                        <small className={styles.meta}>Частично</small>
                      )}
                      {group.amount_kopecks !== null && largest > 0 && (
                        <span aria-hidden="true" className={styles.bar}>
                          <i
                            data-loss={group.amount_kopecks.startsWith("-")}
                            style={{
                              width: `${(Math.abs(Number(group.amount_kopecks)) / largest) * 100}%`,
                            }}
                          />
                        </span>
                      )}
                      <strong>{money(group.amount_kopecks)}</strong>
                    </summary>
                    {group.items.length ? (
                      group.items.map((item) => (
                        <Item
                          key={item.scope + "/" + item.id}
                          item={item}
                          back={location.pathname + location.search}
                        />
                      ))
                    ) : (
                      <p className={styles.meta}>За этот период нет подтверждённых записей.</p>
                    )}
                  </details>
                ))}
              </div>
            </>
          )}
        </section>
      </div>
    </UiV2Shell>
  );
}
