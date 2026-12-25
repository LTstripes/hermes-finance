import { Segmented } from "../SelectionIndicator";
import { useQuery } from "@tanstack/react-query";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Link, useLocation, useNavigationType, useSearchParams } from "react-router";
import {
  type ExpenseType,
  type SpendingComparison,
  type SpendingMonth,
  spendingApi,
} from "../../api/spending";
import { Button, HelpTip, Select, Table, Td } from "../../components/ui";
import { formatMonthKey, formatPercent, pluralRu } from "../../lib/format";
import sheet from "../ReportSheet.module.css";
import { UiV2Shell } from "../UiV2Shell";
import {
  isQueryReady,
  UiV2Loading,
  UiV2Notice,
  UiV2Skeleton,
  UiV2WidgetState,
} from "../UiV2StateBlocks";
import { spendingComparisonNote, spendingMonthForm } from "../uiV2Copy";
import { moneyText } from "../valueFormat";
import { CategoryTrendChart } from "./CategoryTrendChart";
import {
  BankCoverage,
  comparisonPeriod,
  coverageLabel,
  currentMonth,
  importPath,
  isNonzero,
  Money,
  MonthSelect,
  Section,
  shiftMonth,
  shortDate,
  signedPercent,
  sourceLabels,
  sources,
  spendingPath,
  TemplateButton,
  typeColors,
  typeLabels,
  types,
  UploadLink,
  validMonth,
} from "./common";
import { ExpenseTabs } from "./ExpenseTabs";
import styles from "./Spending.module.css";
import { coordinate, DailyChart, HistoryChart } from "./SpendingCharts";
import { Operations, operationForms } from "./SpendingOperations";

function comparisonNote(data: SpendingMonth, sample: SpendingComparison) {
  const accounts = sample.months.some((m) => !m.same_accounts);
  const entries = data.included_sources.includes("expense_entries");
  const differentEntries = sample.months.some(
    (m) => m.included_sources.includes("expense_entries") !== entries,
  );
  return [
    accounts &&
      (data.has_statement
        ? "Состав счетов в выписках различается."
        : "В этом месяце нет банковской выписки."),
    differentEntries && "Записи отчёта входят не во все итоги.",
    spendingComparisonNote(data.has_manual, sample.months),
  ]
    .filter(Boolean)
    .join(" ");
}

function MonthFigures({ data }: { data: SpendingMonth }) {
  const { comparison, month, cash, open_exceptions: exceptions } = data;
  const location = useLocation();
  const note = comparison && comparisonNote(data, comparison);
  const matching = comparison?.same_accounts;
  const split = [
    exceptions.excluded_count ? `вне итога — ${exceptions.excluded_count}` : "",
    exceptions.double_risk_count ? `с риском двойного учёта — ${exceptions.double_risk_count}` : "",
  ].filter(Boolean);
  return (
    <section className={sheet.section}>
      <div className={sheet.figures}>
        <div className={sheet.figure}>
          <strong className={sheet.hero}>
            <Money value={data.total} empty="Недоступно" />
          </strong>
          <span className={sheet.figureLabel}>
            Расходы за {spendingMonthForm(month, "accusative")}
          </span>
        </div>
        {comparison && !data.partial ? (
          <>
            <div className={sheet.figure}>
              <strong className={sheet.figureValue}>
                <Money value={comparison.average_total} />
              </strong>
              <span className={sheet.figureLabel}>
                Среднее за {comparisonPeriod(comparison.months)}
                <HelpTip label="Период среднего">
                  Учитываются до трёх последних полных месяцев с известным итогом.
                  {comparison.months.map((item) => (
                    <span className={styles.linkFact} key={item.month}>
                      {formatMonthKey(item.month)} · {item.statement_account_count}{" "}
                      {pluralRu(item.statement_account_count, ["счёт", "счета", "счетов"])}
                      {!item.same_accounts && " · другой состав"}
                    </span>
                  ))}
                </HelpTip>
              </span>
            </div>
            {comparison.delta_percent !== null && (
              <div className={sheet.figure}>
                <strong className={`${sheet.delta} ${styles.neutralDelta}`}>
                  {signedPercent(comparison.delta_percent)}
                </strong>
                <span className={sheet.figureLabel}>к среднему</span>
              </div>
            )}
          </>
        ) : (
          <p className={sheet.muted}>
            {data.partial
              ? "Частичный месяц со средним не сравнивается"
              : "Сравнивать пока не с чем: нужен хотя бы один полный прошлый месяц"}
          </p>
        )}
      </div>
      {note && (
        <div className={sheet.gapNote}>
          {note}
          {matching && (
            <details key={month} className={styles.sameAccounts}>
              <summary>Сравнить с месяцами с теми же счетами</summary>
              Среднее за {comparisonPeriod(matching.months)} ·{" "}
              <Money value={matching.average_total} />
              {matching.delta_percent !== null &&
                ` · ${signedPercent(matching.delta_percent)} к среднему`}
              . {comparisonNote(data, matching)}
            </details>
          )}
        </div>
      )}
      <div className={`${sheet.figureDetail} ${styles.sources}`}>
        <span className={styles.status}>
          <span
            className={sheet.chip}
            data-coverage={
              data.partial ? "partial" : data.has_manual && data.has_statement ? "both" : "single"
            }
          >
            {coverageLabel(data)}
          </span>
          {data.has_statement && (
            <span>
              В выписке {data.statement_account_count}{" "}
              {pluralRu(data.statement_account_count, ["счёт", "счета", "счетов"])}
            </span>
          )}
          <HelpTip label="Что входит в итог">
            {data.partial &&
              "Выписка покрывает часть месяца. Можно загрузить выписку за остальные дни. "}
            {data.has_manual
              ? "Ручной файл учитывает расходы, внесённые тобой. "
              : "Ручной файл не загружен. "}
            {!data.has_statement && "Банковская выписка не загружена. "}
            Записи отчёта входят в итог отдельно, пока не связаны с покупками.
          </HelpTip>
        </span>
        <BankCoverage accounts={data.statement_coverage} />
        {sources
          .filter((source) => isNonzero(data.by_source[source]))
          .map((source, index) => {
            const params = new URLSearchParams(location.search);
            params.set("month", month);
            params.set("source", source);
            return (
              <span key={source}>
                {index > 0 && <span aria-hidden="true">· </span>}
                <Link to={{ search: params.toString(), hash: "#spending-operations" }}>
                  {sourceLabels[source]} <Money value={data.by_source[source]} />
                </Link>
              </span>
            );
          })}
        {data.processing_count > 0 && (
          <span>
            В обработке {data.processing_count} {pluralRu(data.processing_count, operationForms)} на{" "}
            <span className="num">{moneyText(data.processing_total)}</span>{" "}
            <HelpTip label="Операции в обработке">
              Эти операции уже учтены. После проводки сумма может измениться.
            </HelpTip>
          </span>
        )}
        {cash.withdrawn && (
          <span>
            Снято наличными <Money value={cash.withdrawn} />{" "}
            <HelpTip label="Наличные">
              Снятие денег не входит в расходы. В ручном файле записано наличных покупок на{" "}
              <Money value={cash.recorded} />.
            </HelpTip>
          </span>
        )}
        {data.entry_links.length > 0 && (
          <span>
            Связи с отчётом · {data.entry_links.length}{" "}
            <HelpTip label="Связи с записями месяца">
              {data.entry_links.map((link) => (
                <span className={styles.linkFact} key={link.expense_entry_id}>
                  {link.entry_category} · в отчёте <Money value={link.month_amount} />, в выписке{" "}
                  <Money value={link.diary_amount} />
                </span>
              ))}
            </HelpTip>
          </span>
        )}
      </div>
      {exceptions.count > 0 && (
        <div className={`${styles.actions} ${styles.warning}`}>
          <p>
            На проверке {exceptions.count} {pluralRu(exceptions.count, operationForms)}
            {split.length ? `: ${split.join(", ")}` : ""}.
          </p>
          <Link className="btn btn--secondary" to={importPath(month, true)}>
            Разобрать
          </Link>
        </div>
      )}
    </section>
  );
}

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
      {category > 0 && (
        <Link
          className={styles.sectionLink}
          to={`${spendingPath}/rules?month=${month}#category-${category}`}
        >
          Изменить категорию
        </Link>
      )}
    </div>
  );
}

type Update = (values: Record<string, string | null>) => void;
function MonthCategories({
  data,
  params,
  update,
  selectMonth,
}: {
  data: SpendingMonth;
  params: URLSearchParams;
  update: Update;
  selectMonth: (month: string) => void;
}) {
  const type = types.find((item) => params.get("type") === item);
  const selected = params.get("category");
  const comparison = data.comparison != null && !data.partial;
  const rows = type ? data.categories_by_type[type] : data.categories;
  const categories = rows.filter((category) => !category.amount.amount.startsWith("-"));
  const max = Math.max(coordinate(categories[0]?.amount) ?? 0, 0.01);
  const refunds = rows.filter((category) => category.amount.amount.startsWith("-"));
  const total = type && data.total !== null ? data.by_type[type] : data.total;
  const selectedRefund = refunds.find((category) => String(category.id) === selected);
  const details = (id: number) => (
    <>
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
      eyebrow={formatMonthKey(data.month)}
      actions={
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
      }
    >
      {rows.length === 0 && (
        <UiV2WidgetState title={type ? "Трат этого типа нет" : "Трат в этом месяце нет"} />
      )}
      <div className={styles.categories}>
        {categories.map((category) => {
          const open = String(category.id) === selected;
          const average = coordinate(category.average_3m);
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
                      background: category.mixed_types ? "var(--muted)" : typeColors[category.type],
                    }}
                  />
                  {category.name}
                </span>
                <span className={styles.categoryTrack} aria-hidden="true">
                  <span style={{ width: `${((coordinate(category.amount) ?? 0) / max) * 100}%` }} />
                  {average !== null && (
                    <i style={{ left: `${Math.max(0, Math.min(100, (average / max) * 100))}%` }} />
                  )}
                </span>
                <Money value={category.amount} />
                <span>{formatPercent(category.share_percent, { share: true })}</span>
                {comparison && (
                  <span>
                    {category.is_new ? "новая" : signedPercent(category.delta_percent, true)}
                  </span>
                )}
              </button>
              {open && details(category.id)}
            </div>
          );
        })}
      </div>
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
  const [all, setAll] = useState(false);
  const [categoryTrends, setCategoryTrends] = useState(false);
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
      document.getElementById("spending-operations")?.scrollIntoView({ block: "start" });
    }
  }, [operationsLocation]);
  return (
    <UiV2Shell
      busy={busy}
      showRefresh={false}
      header={
        <div className={`${styles.actions} ${styles.screenHeader}`}>
          <h1>Расходы</h1>
          {month && !invalid && (
            <>
              <fieldset className={styles.monthControl} aria-label="Выбор месяца">
                <Button
                  variant="ghost"
                  aria-label="Предыдущий месяц"
                  disabled={month <= "1000-01"}
                  onClick={() => selectMonth(shiftMonth(month, -1))}
                >
                  ‹
                </Button>
                <MonthSelect month={month} onChange={selectMonth} />
                <Button
                  variant="ghost"
                  aria-label="Следующий месяц"
                  disabled={month >= currentMonth()}
                  onClick={() => selectMonth(shiftMonth(month, 1))}
                >
                  ›
                </Button>
              </fieldset>
              <UploadLink month={month} />
            </>
          )}
        </div>
      }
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
              <MonthFigures data={result} />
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
              </>
            )}
            {(last?.loaded || result.loaded) && (
              <>
                <Section
                  title="Расходы по месяцам"
                  eyebrow="История"
                  actions={
                    <div className={styles.actions}>
                      <Segmented aria-label="Разбивка расходов">
                        <Button
                          aria-pressed={!categoryTrends}
                          onClick={() => setCategoryTrends(false)}
                        >
                          По типам
                        </Button>
                        <Button
                          aria-pressed={categoryTrends}
                          onClick={() => setCategoryTrends(true)}
                        >
                          По категориям
                        </Button>
                      </Segmented>
                      <Segmented aria-label="Период истории">
                        <Button aria-pressed={!all} onClick={() => setAll(false)}>
                          12 мес
                        </Button>
                        {hasAll && (
                          <Button aria-pressed={all} onClick={() => setAll(true)}>
                            Всё
                          </Button>
                        )}
                      </Segmented>
                    </div>
                  }
                >
                  {history.isError ? (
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
                    <HistoryChart
                      items={history.data.items}
                      selected={month}
                      selectMonth={selectMonth}
                    />
                  ) : (
                    <UiV2Loading label="Загружаем историю расходов" />
                  )}
                </Section>
                {result.loaded && (
                  <>
                    <MonthCategories
                      data={result}
                      params={params}
                      update={update}
                      selectMonth={selectMonth}
                    />
                    <div className={`${sheet.columns} ${styles.purchaseColumns}`}>
                      {result.top_purchases.length > 0 && (
                        <Section title="Крупнейшие покупки" eyebrow={monthName}>
                          <Table aria-label="Крупнейшие покупки">
                            <tbody>
                              {result.top_purchases.map((item) => (
                                <tr key={item.id}>
                                  <Td>{shortDate(item.date)}</Td>
                                  <Td>{item.description}</Td>
                                  <Td>{item.category_name}</Td>
                                  <Td numeric>
                                    <Money value={item.amount} />
                                  </Td>
                                </tr>
                              ))}
                            </tbody>
                          </Table>
                        </Section>
                      )}
                      <Section title="Расходы по дням" eyebrow={monthName}>
                        <DailyChart month={month} daily={result.daily} />
                      </Section>
                    </div>
                    <Section title="Операции" eyebrow={monthName} id="spending-operations">
                      <div className={styles.filters}>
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
                  </>
                )}
              </>
            )}
          </>
        )}
      </div>
    </UiV2Shell>
  );
}
