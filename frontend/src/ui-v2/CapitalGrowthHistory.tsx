import { Segmented } from "./SelectionIndicator";
import { ChartTip, useChartSelection } from "../components/charts/ChartSelection";
import { useQuery } from "@tanstack/react-query";
import { useId } from "react";
import { Link, useSearchParams } from "react-router";

import {
  getCapitalGrowth,
  type CapitalGrowth,
  type Growth,
  type GrowthPeriod,
} from "../api/capitalGrowth";
import type { ClosedReportSnapshot, MoneyValue } from "../api/types";
import { formatDate, formatMonthKey, shortMonthLabel } from "../lib/format";
import { moneyToChartNumber } from "../lib/money";
import { queryKeys } from "../queryClient";
import styles from "./CapitalGrowthHistory.module.css";
import { monthReturnsPath } from "./returns/monthLink";
import { rubleAxisTick } from "./rubleAxis";
import home from "./UiV2Home.module.css";
import { isQueryReady, UiV2WidgetState } from "./UiV2StateBlocks";
import { moneyDeltaText as delta, moneyText as money, moneyTone as tone } from "./valueFormat";

const boundaries = {
  gap: "Есть пропуск между закрытыми месяцами.",
  not_month_end: "Нужны снимки на конец месяца.",
  missing_snapshot: "Нет оценки капитала на одну из дат.",
  first_snapshot: "Для сравнения нужны два соседних закрытых месяца.",
};

export const reasons: Record<string, string> = {
  capital_scope: "изменился состав счетов капитала",
  report_basis: "в отчётах менялся способ учёта расходов (вручную или по дневнику)",
  report_scope: "в закрытых отчётах изменился набор банковских выписок",
  diary_scope: "в дневнике изменился набор банковских выписок",
  partial_capital: "есть пропуски в остатках",
  expenses: "неполный период расходов",
  market: "не все брокерские счета оценены",
  market_estimate: "оценка по выпискам",
  gold: "неполная оценка золота",
  gold_estimate: "часть сделок с золотом оценена по цене за грамм",
  debt_scope: "изменился состав обязательств или не хватает второго остатка",
  offsetting_balances: "встречные суммы по счетам требуют сверки",
  transfer_review: "проверь назначение и привязку переводов по брокерским счетам и ИИС",
  passive_history: "часть выплат до начала учёта",
};

export const assetPartial = (g: Growth) =>
  g.limitations.some((reason) => ["market", "gold", "passive_history"].includes(reason));
export const reconciled = ({ amounts, limitations }: Growth) =>
  !limitations.length &&
  amounts.market != null &&
  amounts.gold != null &&
  amounts.valuation_difference != null &&
  tone(amounts.unexplained) === "neutral";
const key = (p: GrowthPeriod) => p.end_date.slice(0, 7);
function calendar(p: GrowthPeriod) {
  const [year, month] = key(p).split("-").map(Number);
  return { year, month };
}

type ChartItem = { period: GrowthPeriod; growth: Growth };

export function GrowthBars({
  items,
  active,
  select,
}: {
  items: ChartItem[];
  active?: string;
  select: (month?: string) => void;
}) {
  // Decimal strings remain authoritative. These coordinates only place the bars.
  const bars = items.map(({ growth, period }) => ({
    period,
    growth,
    values: [growth.amounts.personal_savings, growth.amounts.assets_known].map((v) =>
      moneyToChartNumber(v.amount),
    ),
  }));
  const cursor = useChartSelection(items.map((item) => key(item.period)));
  const hovered = items[cursor.active];
  const values = bars.flatMap((b) => b.values);
  const low = Math.min(0, ...values);
  const high = Math.max(0, ...values);
  const y = (v: number) => (high === low ? 50 : 100 * ((high - v) / (high - low)));
  const zero = y(0);
  const ticks = [high, 0, low].filter((v, i) => i === 1 || Math.abs(y(v) - zero) > 12);
  return (
    <div className={styles.scroll} data-chart-scroll="">
      <fieldset className={styles.plot} aria-label="Вклад по месяцам">
        <span className={styles.scale} aria-hidden="true">
          {ticks.map((v) => (
            <span key={v} style={{ top: `${y(v)}%` }}>
              {rubleAxisTick(v)}
            </span>
          ))}
        </span>
        {bars.map(({ period, growth, values }, i) => {
          const { year, month } = calendar(period);
          const selected = key(period) === active;
          const a = growth.amounts;
          const label = `${formatMonthKey(key(period))}. Накопления ${delta(a.personal_savings)}. Активы ${delta(a.assets_known)}${assetPartial(growth) ? ", известная часть" : ""}`;
          return (
            <button
              key={key(period)}
              type="button"
              aria-label={label}
              {...cursor.bind(i)}
              aria-pressed={selected}
              onClick={() => select(selected ? undefined : key(period))}
            >
              <span aria-hidden="true" data-chart-mark="" className={styles.canvas}>
                <span className={styles.zero} style={{ top: `${zero}%` }} />
                {values.map((v, j) => (
                  <i
                    key={j === 0 ? "personal" : "assets"}
                    className={j === 0 ? styles.personal : styles.assets}
                    data-partial={
                      j === 0 ? growth.limitations.includes("expenses") : assetPartial(growth)
                    }
                    style={{ top: `${Math.min(zero, y(v))}%`, height: `${Math.abs(y(v) - zero)}%` }}
                  />
                ))}
              </span>
              <span className={styles.month}>
                {shortMonthLabel(year, month, i === 0).replace(" ", "\n")}
              </span>
            </button>
          );
        })}
        {hovered && (
          <ChartTip id={cursor.id} x={(cursor.active + 0.5) / items.length} wide>
            <strong>{formatMonthKey(key(hovered.period))}</strong>
            Накопления {delta(hovered.growth.amounts.personal_savings)}
            <br />
            Активы {delta(hovered.growth.amounts.assets_known)}
            {assetPartial(hovered.growth) && " · известная часть"}
          </ChartTip>
        )}
      </fieldset>
    </div>
  );
}

export function HistoryDetail({
  period,
  growth,
  selected,
  reset,
}: {
  period: GrowthPeriod;
  growth: Growth;
  selected?: boolean;
  reset?: () => void;
}) {
  const a = growth.amounts;
  const limits = growth.limitations;
  const note = limits
    .map((k) => reasons[k])
    .filter(Boolean)
    .join(", ");
  function row(label: string, value: MoneyValue | null, category = false, signed = true) {
    return (
      <div data-total={category}>
        <dt>{label}</dt>
        <dd data-tone={category ? tone(value) : undefined}>
          {signed ? delta(value, "—") : money(value, "—")}
        </dd>
      </div>
    );
  }
  return (
    <div className={styles.breakdown} aria-live="polite">
      <div className={home.chartHead}>
        <strong>{selected ? formatMonthKey(key(period)) : "Итог за период"}</strong>
        {selected && (
          <button type="button" onClick={reset}>
            К итогу
          </button>
        )}
      </div>
      <dl>
        {row("Заработок", a.earned, false, false)}
        {tone(a.cashback) !== "neutral" && row("Кэшбэк", a.cashback, false, false)}
        {tone(a.other_income) !== "neutral" &&
          row("Прочие поступления", a.other_income, false, false)}
        {row("Минус расходы", a.expenses, false, false)}
        {row("Личные накопления", a.personal_savings, true)}
        {row(
          assetPartial(growth) ? "Активы · известная часть" : "Результат активов",
          a.assets_known,
          true,
        )}
        {row("Пассивный доход", a.passive_income)}
        {row("Брокерские и ИИС без выплат", a.market)}
        {row("Результат золота", a.gold)}
        {(!a.valuation_difference || tone(a.valuation_difference) !== "neutral") &&
          row("Разница оценки", a.valuation_difference)}
        {(tone(a.unexplained) !== "neutral" || limits.includes("unexplained")) &&
          row("Не объяснено", a.unexplained)}
        {row(
          limits.includes("partial_capital") ? "Изменение · известная часть" : "Изменение капитала",
          period.change,
          true,
        )}
      </dl>
      <p>
        {money(period.start)} → {money(period.end)}
      </p>
      {tone(a.debt_effect) !== "neutral" && (
        <p>Влияние долгов уже в остатках · {delta(a.debt_effect)}</p>
      )}
      {period.seen_only_at_start && (
        <p>Остатки только на начало · {money(period.seen_only_at_start)}</p>
      )}
      {period.seen_only_at_end && <p>Остатки только на конец · {money(period.seen_only_at_end)}</p>}
      {note && <p>Ограничения расчёта — {note}.</p>}
      {reconciled(growth) && <p>Суммы сходятся.</p>}
      {selected && (limits.includes("market") || limits.includes("market_estimate")) && (
        <Link className={home.link} to={monthReturnsPath(calendar(period), true)}>
          К выпискам за месяц →
        </Link>
      )}
    </div>
  );
}

function HistoryView({ data }: { data: CapitalGrowth }) {
  const [params, setParams] = useSearchParams();
  const selected = params.get("growthMonth");
  const size =
    params.get("growth") === "same" ? data.comparable_months : Number(params.get("growth"));
  const window = data.windows.find((w) => w.months === size) ?? data.windows.at(-1);
  if (!window) return <UiV2WidgetState title={boundaries[data.boundary]} />;
  const diary = !!window.diary && params.get("growthBasis") === "diary";
  const basis = diary ? "diary" : "report";
  const summary = window[basis];
  const items = data.points.slice(-window.months).flatMap((period) => {
    const growth = period[basis];
    return growth ? [{ period, growth }] : [];
  });
  if (!summary || items.length !== window.months)
    return <UiV2WidgetState title="Для этого периода не хватает данных." />;
  const current = items.find(({ period }) => key(period) === selected);
  function update(change: { months?: number; diary?: boolean; month?: string }) {
    const next = new URLSearchParams(params);
    if (change.months) next.set("growth", String(change.months));
    if (change.diary !== undefined) {
      if (change.diary) next.set("growthBasis", "diary");
      else next.delete("growthBasis");
    }
    if (change.month) next.set("growthMonth", change.month);
    else next.delete("growthMonth");
    setParams(next, { replace: true, preventScrollReset: true });
  }
  const same = data.comparable_months;
  return (
    <div className={styles.body}>
      <div className={styles.chart}>
        <div className={home.chartHead}>
          <strong>
            {formatDate(window.start_date)} → {formatDate(window.end_date)}
          </strong>
          {data.windows.length > 1 && (
            <Segmented aria-label="Период разбора накоплений">
              {data.windows.map((w) => (
                <button
                  type="button"
                  key={w.months}
                  aria-pressed={w.months === window.months}
                  onClick={() => update({ months: w.months, diary: diary && !!w.diary })}
                >
                  {w.months === same && same !== data.points.length
                    ? `Те же счета капитала · ${same} мес`
                    : w.months === data.points.length && ![6, 12].includes(w.months)
                      ? "Весь период"
                      : `${w.months} мес`}
                </button>
              ))}
            </Segmented>
          )}
        </div>
        <div className={styles.figures}>
          <div>
            <span>
              <i className={styles.personal} />
              Личные накопления
            </span>
            <strong>{delta(summary.amounts.personal_savings)}</strong>
          </div>
          <div>
            <span>
              <i className={styles.assets} />
              Активы{assetPartial(summary) && " · известная часть"}
            </span>
            <strong>{delta(summary.amounts.assets_known)}</strong>
          </div>
        </div>
        <GrowthBars
          items={items}
          active={current && key(current.period)}
          select={(month) => update({ month })}
        />
        <div className={home.chartHead}>
          <span className={home.note}>
            Выбери месяц для разбивки
            {items.some(
              (i) => assetPartial(i.growth) || i.growth.limitations.includes("expenses"),
            ) && " · штриховка показывает известную часть"}
          </span>
          {window.diary ? (
            <Segmented aria-label="Расходы в накоплениях">
              <button
                type="button"
                aria-pressed={!diary}
                onClick={() => update({ diary: false, month: selected ?? undefined })}
              >
                По отчётам
              </button>
              <button
                type="button"
                aria-pressed={diary}
                onClick={() => update({ diary: true, month: selected ?? undefined })}
              >
                По дневнику
              </button>
            </Segmented>
          ) : (
            <span className={home.note}>По закрытым отчётам</span>
          )}
        </div>
        {summary.first_ahead && (
          <p className={styles.lead}>
            {formatMonthKey(summary.first_ahead)} · результат активов впервые превысил личные
            накопления с начала периода.
          </p>
        )}
        {data.boundary !== "first_snapshot" && window.months === data.points.length && (
          <p className={home.note}>{boundaries[data.boundary]} Показана непрерывная часть.</p>
        )}
      </div>
      <HistoryDetail
        period={current?.period ?? window}
        growth={current?.growth ?? summary}
        selected={!!current}
        reset={() => update({})}
      />
    </div>
  );
}

export function CapitalGrowthHistory({ current }: { current: ClosedReportSnapshot }) {
  const [params, setParams] = useSearchParams();
  const open = params.has("growth");
  const panel = useId();
  const query = useQuery({
    queryKey: [...queryKeys.closedReportComparison, "growth-history", current.reporting_month_id],
    queryFn: ({ signal }) => getCapitalGrowth(current.reporting_month_id, signal),
    enabled: open,
    refetchOnMount: "always",
    staleTime: 0,
  });
  const data = isQueryReady(query) ? query.data : undefined;
  const last = data?.points.at(-1);
  const matches =
    data?.reporting_month_id === current.reporting_month_id &&
    (!last ||
      (last.end_date === current.snapshot_date &&
        last.end.amount === current.liquid_capital_net?.amount));
  function toggle() {
    const next = new URLSearchParams(params);
    if (open) {
      next.delete("growth");
      next.delete("growthBasis");
      next.delete("growthMonth");
    } else next.set("growth", "same");
    setParams(next, { replace: true, preventScrollReset: true });
  }
  return (
    <section className={styles.section} aria-label="Накопления за период">
      <button
        className={styles.toggle}
        type="button"
        aria-expanded={open}
        aria-controls={panel}
        onClick={toggle}
      >
        Накопления и результат активов <span aria-hidden="true">{open ? "−" : "+"}</span>
      </button>
      <div id={panel} hidden={!open}>
        {open &&
          (query.isFetching ? (
            <UiV2WidgetState title="Сверяем закрытые месяцы…" />
          ) : data && matches ? (
            <HistoryView data={data} />
          ) : (
            <UiV2WidgetState
              title={
                data ? "Отчёт изменился. Обнови главную страницу." : "Не удалось сверить месяцы"
              }
              retry={data ? undefined : () => void query.refetch()}
            />
          ))}
      </div>
    </section>
  );
}
