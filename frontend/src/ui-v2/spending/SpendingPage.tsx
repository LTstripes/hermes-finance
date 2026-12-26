import { Segmented } from "../SelectionIndicator";
import { useQuery } from "@tanstack/react-query";
import { useEffect, useLayoutEffect, useRef } from "react";
import { Link, useLocation, useNavigationType, useSearchParams } from "react-router";
import { type ExpenseType, type SpendingMonth, spendingApi } from "../../api/spending";
import { Button, Select } from "../../components/ui";
import { formatMoneyDelta, formatMonthKey, formatPercent } from "../../lib/format";
import sheet from "../ReportSheet.module.css";
import { UiV2Shell } from "../UiV2Shell";
import {
  isQueryReady,
  UiV2Loading,
  UiV2Notice,
  UiV2Skeleton,
  UiV2WidgetState,
} from "../UiV2StateBlocks";
import { fromKopecks, toKopecks } from "../../lib/money";
import { comparisonFor, comparisonPercent } from "../spendingComparison";
import { MonthChange, MonthlyBreakdown } from "./MonthSummary";
import { ReserveCard } from "./ReserveCard";
import { CategoryTrendChart } from "./CategoryTrendChart";
import {
  Money,
  Section,
  sourceLabels,
  sources,
  spendingPath,
  TemplateButton,
  typeColors,
  typeLabels,
  types,
  validMonth,
} from "./common";
import { analysisPath, diaryPath, ExpenseHeader, ExpenseTabs, DiaryRulesLink } from "./ExpenseTabs";
import styles from "./Spending.module.css";
import { DailyChart, HistoryChart } from "./SpendingCharts";
import { Operations } from "./SpendingOperations";

function CategoryDetail({
  month,
  category,
  expenseType,
  selectMonth,
}: {
  month: string;
  category: number;
  expenseType?: ExpenseType;
  selectMonth: (month: string) => void;
}) {
  const history = useQuery({
    queryKey: ["spending", "category-history", category, month, expenseType],
    queryFn: ({ signal }) => spendingApi.history(month, 12, category, signal, expenseType),
  });
  return (
    <div className={styles.categoryDetail}>
      {history.isError ? (
        <UiV2WidgetState retry={() => void history.refetch()} />
      ) : history.data ? (
        <HistoryChart items={history.data.items} selected={month} selectMonth={selectMonth} mini />
      ) : (
        <UiV2Loading label="Загружаем историю категории" />
      )}
      <Operations month={month} category={category} expenseType={expenseType} inline />
      {category > 0 && <DiaryRulesLink month={month} category={category} />}
    </div>
  );
}

type Update = (values: Record<string, string | null>) => void;
function MonthCategories({
  data,
  params,
  update,
  selectMonth,
  showTrends,
}: {
  data: SpendingMonth;
  showTrends: () => void;
  params: URLSearchParams;
  update: Update;
  selectMonth: (month: string) => void;
}) {
  const type = types.find((item) => params.get("type") === item);
  const selected = params.get("category");
  const percent = params.get("delta") === "percent";
  // The category table uses the default sample, even when the chart can use a different account-matched period.
  const comparison = !!comparisonFor(data, data.comparison);
  const rows = type ? data.categories_by_type[type] : data.categories;
  const categories = rows.filter((category) => !category.amount.amount.startsWith("-"));
  const delta = (item: (typeof categories)[number]) =>
    item.average_3m && comparison
      ? toKopecks(item.amount.amount) - toKopecks(item.average_3m.amount)
      : null;
  const magnitude = (value: bigint) => (value < 0n ? -value : value);
  const max = categories.reduce((peak, item) => {
    const amount = magnitude(delta(item) ?? 0n);
    return amount > peak ? amount : peak;
  }, 1n);
  const refunds = rows.filter((category) => category.amount.amount.startsWith("-"));
  const total = type && data.total !== null ? data.by_type[type] : data.total;
  const selectedRefund = refunds.find((category) => String(category.id) === selected);
  const details = (id: number) => (
    <>
      <Link
        className={styles.sectionLink}
        to={`${analysisPath}?month=${data.month}&category=${id}${type ? `&type=${type}` : ""}`}
      >
        Разобрать покупки категории →
      </Link>
      <CategoryDetail
        month={data.month}
        category={id}
        expenseType={type}
        selectMonth={selectMonth}
      />
      <Button variant="ghost" onClick={() => update({ category: null })}>
        Свернуть
      </Button>
    </>
  );
  return (
    <Section
      title="Категории"
      actions={
        comparison && (
          <Segmented aria-label="Отклонение от среднего">
            <Button aria-pressed={!percent} onClick={() => update({ delta: null })}>
              ₽
            </Button>
            <Button aria-pressed={percent} onClick={() => update({ delta: "percent" })}>
              %
            </Button>
          </Segmented>
        )
      }
    >
      <div className={styles.actions}>
        <span className={sheet.muted}>Тип расходов</span>
        <Segmented aria-label="Тип расходов">
          <Button aria-pressed={!type} onClick={() => update({ type: null })}>
            Все
          </Button>
          {types.map((value) => (
            <Button
              key={value}
              aria-pressed={type === value}
              onClick={() => update({ type: value })}
            >
              {typeLabels[value]}
            </Button>
          ))}
        </Segmented>
      </div>
      {rows.length === 0 && (
        <UiV2WidgetState title={type ? "Трат этого типа нет" : "Трат в этом месяце нет"} />
      )}
      {categories.length > 0 && (
        <div className={styles.categories}>
          <div className={styles.category} data-comparison={comparison}>
            <span>Категория</span>
            <span>{formatMonthKey(data.month).split(" ")[0]}</span>
            <span>Доля</span>
            {comparison && <span>К среднему</span>}
          </div>
          {categories.map((category) => {
            const open = String(category.id) === selected;
            const difference = delta(category);
            const percentage = comparisonPercent(category);
            return (
              <div key={category.id}>
                <button
                  className={`${sheet.rowButton} ${sheet.pickable} ${styles.category}`}
                  type="button"
                  aria-expanded={open}
                  data-comparison={comparison}
                  onClick={() => update({ category: open ? null : String(category.id) })}
                >
                  <span className={styles.categoryName}>
                    <i
                      className={sheet.dot}
                      style={{
                        background: category.mixed_types
                          ? "var(--muted)"
                          : typeColors[category.type],
                      }}
                    />
                    <span>
                      {category.name}
                      {!type && (
                        <small className={sheet.muted}>
                          {category.mixed_types
                            ? "Разные типы"
                            : `Тип · ${typeLabels[category.type]}`}
                        </small>
                      )}
                    </span>
                  </span>
                  <Money value={category.amount} />
                  <span>{formatPercent(category.share_percent, { share: true })}</span>
                  {comparison && (
                    <span
                      className={styles.delta}
                      data-positive={
                        difference === null || difference === 0n ? undefined : difference > 0n
                      }
                    >
                      {difference !== null && (!percent || percentage !== null) && (
                        <i aria-hidden="true">
                          <i
                            style={{
                              width: `${(Number(magnitude(difference)) / Number(max)) * 100}%`,
                            }}
                          />
                        </i>
                      )}
                      {percent
                        ? formatPercent(percentage, { signed: true, empty: "Нет базы" })
                        : difference === null
                          ? "—"
                          : formatMoneyDelta(fromKopecks(difference))}
                    </span>
                  )}
                </button>
                {open && details(category.id)}
              </div>
            );
          })}
        </div>
      )}
      {refunds.length > 0 && (
        <div className={styles.summaryLine}>
          <span>Возвраты</span>
          <span>
            {refunds.map((category) => (
              <Button
                key={category.id}
                className={styles.refundItem}
                variant="ghost"
                size="sm"
                aria-expanded={selectedRefund?.id === category.id}
                onClick={() =>
                  update({
                    category: selectedRefund?.id === category.id ? null : String(category.id),
                  })
                }
              >
                <Money value={category.amount} /> {category.name}
              </Button>
            ))}
          </span>
        </div>
      )}
      {selectedRefund && details(selectedRefund.id)}
      {rows.length > 0 && (
        <div className={styles.summaryLine}>
          <strong>Итого</strong>
          <strong>
            <Money value={total} empty="Недоступно" />
          </strong>
        </div>
      )}
      <div className={styles.between}>
        <Link to={`${spendingPath}?month=${data.month}#spending-operations`}>Все операции →</Link>
        <button type="button" className={styles.actionLink} onClick={showTrends}>
          История категорий →
        </button>
      </div>
    </Section>
  );
}

async function allHistory(until: string, signal: AbortSignal) {
  let count = 24;
  let value = await spendingApi.history(until, count, undefined, signal);
  while (value.has_more && count < 1200) {
    count = Math.min(count * 2, 1200);
    value = await spendingApi.history(until, count, undefined, signal);
  }
  const first = value.items.findIndex((item) => item.loaded);
  return first < 0 ? value.items : value.items.slice(first);
}

export default function SpendingPage() {
  const [params, setParams] = useSearchParams();
  const location = useLocation();
  const navigation = useNavigationType();
  // A cached month can inherit the previous screen's scroll. Only reset on entry,
  // never on filter changes, Back or a link targeting the operations list.
  const startAtTop = useRef(navigation === "PUSH" && !location.search && !location.hash);
  useLayoutEffect(() => {
    if (startAtTop.current) window.scrollTo({ top: 0, behavior: "instant" });
  }, []);
  const requested = params.get("month");
  const invalid =
    requested !== null && (!validMonth(requested) || params.getAll("month").length !== 1);
  const all = params.get("range") === "all";
  const categoryTrends = params.get("view") === "categories";
  const daily = params.get("view") === "daily";
  const latest = useQuery({
    queryKey: ["spending", "latest"],
    queryFn: ({ signal }) => spendingApi.history(undefined, 12, undefined, signal),
    enabled: !invalid,
  });
  const last = latest.data?.items.at(-1);
  const month = requested ?? last?.month;
  const data = useQuery({
    queryKey: ["spending", "month", month],
    queryFn: ({ signal }) => spendingApi.month(month ?? "", signal),
    enabled: Boolean(month) && !invalid,
  });
  const until = last?.loaded && month && month > last.month ? last.month : month;
  const showLatestHistory = !all && last != null && until === last.month;
  const selectedHistory = useQuery({
    queryKey: ["spending", "history", until, all],
    queryFn: async ({ signal }) => {
      if (all) return { items: await allHistory(until ?? "", signal), has_more: true };
      return spendingApi.history(until, 12, undefined, signal);
    },
    enabled: Boolean(until && last?.loaded && !invalid && !showLatestHistory),
  });
  const history = showLatestHistory ? latest : selectedHistory;
  const hasAll = all || Boolean(history.data?.has_more);
  const busy = !invalid && !latest.isError && !data.isError && (!latest.data || !data.data);
  const update: Update = (values) => {
    const next = new URLSearchParams(params);
    for (const [key, value] of Object.entries(values)) {
      if (value === null) next.delete(key);
      else next.set(key, value);
    }
    if (location.hash === "#spending-operations" && !("operations" in values))
      next.set("operations", "all");
    setParams(next, { preventScrollReset: true });
  };
  const selectMonth = (value: string) => update({ month: value });
  const categoryParam = params.get("category");
  const category =
    categoryParam && /^-?\d+$/.test(categoryParam) && Number.isSafeInteger(Number(categoryParam))
      ? Number(categoryParam)
      : undefined;
  const source = sources.find((item) => item === params.get("source"));
  const categoryType = types.find((item) => item === params.get("type"));
  const result = data.data;
  const monthName = formatMonthKey(month);
  const status = (
    location.state as {
      spending?: { month: string; added: number; changed: number; removed: number };
    } | null
  )?.spending;
  const showOperations =
    location.hash === "#spending-operations" || !!source || params.get("operations") === "all";
  const operationsLocation =
    !busy &&
    !history.isLoading &&
    result &&
    result.month === month &&
    location.hash === "#spending-operations"
      ? location.key
      : null;
  useEffect(() => {
    if (operationsLocation) {
      const section = document.getElementById("spending-operations");
      section?.scrollIntoView({ block: "start" });
      section?.querySelector("a")?.focus({ preventScroll: true });
    }
  }, [operationsLocation]);
  const sample = result && comparisonFor(result);
  const historyView = result && month && (
    <div className={styles.chartCard} id="spending-chart">
      <div className={styles.between}>
        <h2>
          {categoryTrends
            ? "История категорий"
            : daily && result.loaded
              ? "С начала месяца"
              : "История расходов"}
        </h2>
        <div className={styles.actions}>
          {!daily && hasAll && (
            <Segmented aria-label="Период истории">
              <Button aria-pressed={!all} onClick={() => update({ range: null })}>
                12 мес
              </Button>
              <Button aria-pressed={all} onClick={() => update({ range: "all" })}>
                Всё
              </Button>
            </Segmented>
          )}
          <Segmented aria-label="Разбивка расходов">
            <Button
              aria-pressed={!categoryTrends && (!daily || !result.loaded)}
              onClick={() => update({ view: null })}
            >
              По месяцам
            </Button>
            {result.loaded && (
              <Button aria-pressed={daily} onClick={() => update({ view: "daily" })}>
                По дням
              </Button>
            )}
            {(categoryTrends || !result.loaded) && (
              <Button aria-pressed={categoryTrends} onClick={() => update({ view: "categories" })}>
                По категориям
              </Button>
            )}
          </Segmented>
        </div>
      </div>
      {daily && result.loaded ? (
        <DailyChart month={month} daily={result.daily} />
      ) : history.isError ? (
        <UiV2WidgetState retry={() => void history.refetch()} />
      ) : history.data && categoryTrends ? (
        <CategoryTrendChart
          key={category ?? "all"}
          items={history.data.items}
          selectMonth={selectMonth}
          initialCategory={category}
          source={source}
        />
      ) : history.data ? (
        <>
          <HistoryChart
            average={sample?.average_total}
            items={history.data.items}
            selected={month}
            selectMonth={selectMonth}
          />
          {sample && <MonthChange data={result} sample={sample} />}
        </>
      ) : (
        <UiV2Loading label="Загружаем историю расходов" />
      )}
    </div>
  );
  return (
    <UiV2Shell
      busy={busy}
      showRefresh={false}
      header={<ExpenseHeader month={invalid ? undefined : month} selectMonth={selectMonth} />}
    >
      <div className={sheet.sheet}>
        <ExpenseTabs month={invalid ? undefined : month} />
        {invalid ? (
          <>
            <UiV2WidgetState title="Такого месяца нет" />
            <Link className={styles.sectionLink} to={spendingPath}>
              К последнему месяцу
            </Link>
          </>
        ) : latest.isError || data.isError ? (
          <UiV2Notice
            title="Расходы временно недоступны"
            retry={() => void (latest.isError ? latest.refetch() : data.refetch())}
          >
            Не удалось получить данные. Загруженные выписки не потеряны.
          </UiV2Notice>
        ) : busy || !result || !month ? (
          <UiV2Skeleton label="Загружаем расходы" />
        ) : (
          <>
            {status?.month === month && isQueryReady(data) && (
              <p role="status">
                {monthName} обновлён: +{status.added} операции, изменено {status.changed}, удалено{" "}
                {status.removed}.
              </p>
            )}
            {result.loaded ? (
              <>
                <MonthlyBreakdown
                  key={month}
                  data={result}
                  categories={
                    <MonthCategories
                      data={result}
                      params={params}
                      update={update}
                      selectMonth={selectMonth}
                      showTrends={() => {
                        update({ view: "categories" });
                        document
                          .getElementById("spending-chart")
                          ?.scrollIntoView({ block: "start" });
                      }}
                    />
                  }
                >
                  {historyView}
                </MonthlyBreakdown>
                {showOperations && (
                  <Section
                    title="Операции"
                    eyebrow={monthName}
                    id="spending-operations"
                    actions={
                      <Button
                        variant="ghost"
                        onClick={() => update({ operations: null, source: null })}
                      >
                        Свернуть операции
                      </Button>
                    }
                  >
                    <div className={styles.filters}>
                      <Link to={diaryPath(analysisPath, month, params)}>К разбору →</Link>
                      <label className={sheet.select} htmlFor="spending-category-filter">
                        Категория{" "}
                        <Select
                          id="spending-category-filter"
                          value={category ?? ""}
                          onChange={(event) => update({ category: event.target.value || null })}
                        >
                          <option value="">Все</option>
                          {result.categories.map((item) => (
                            <option value={item.id} key={item.id}>
                              {item.name}
                            </option>
                          ))}
                        </Select>
                      </label>
                      <label className={sheet.select} htmlFor="spending-type-filter">
                        Тип расходов{" "}
                        <Select
                          id="spending-type-filter"
                          value={categoryType ?? ""}
                          onChange={(event) => update({ type: event.target.value || null })}
                        >
                          <option value="">Все</option>
                          {types.map((item) => (
                            <option value={item} key={item}>
                              {typeLabels[item]}
                            </option>
                          ))}
                        </Select>
                      </label>
                      <label className={sheet.select} htmlFor="spending-source-filter">
                        Источник{" "}
                        <Select
                          id="spending-source-filter"
                          value={source ?? ""}
                          onChange={(event) => update({ source: event.target.value || null })}
                        >
                          <option value="">Все</option>
                          {sources.map((item) => (
                            <option value={item} key={item}>
                              {sourceLabels[item]}
                            </option>
                          ))}
                        </Select>
                      </label>
                    </div>
                    <Operations
                      key={`${month}:${category}:${source}:${categoryType}`}
                      month={month}
                      category={category}
                      source={source}
                      expenseType={categoryType}
                    />
                  </Section>
                )}
              </>
            ) : (
              <>
                <UiV2Notice title={`${monthName}: файлы расходов не загружены`}>
                  Загрузи выписки Альфа-Банка (CSV) и Сбера (PDF) по одной. Добавь ручной файл
                  Markdown, если вёл его.
                </UiV2Notice>
                <div className={styles.actions}>
                  <TemplateButton month={month} />
                </div>
                <Section
                  title="Записи из отчёта месяца"
                  eyebrow={monthName}
                  id="spending-operations"
                >
                  <Operations key={month} month={month} source="month_entries" reportOnly />
                </Section>
                {last?.loaded && <section className={sheet.section}>{historyView}</section>}
                <ReserveCard key={month} month={month} />
              </>
            )}
          </>
        )}
      </div>
    </UiV2Shell>
  );
}
