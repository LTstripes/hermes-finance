import { useQuery } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";
import { Link } from "react-router";
import { type FullAnalysis, readAnalysis } from "../../api/diaryAnalysis";
import type { SpendingComparison, SpendingMonth, SpendingOperation } from "../../api/spending";
import { SidePanel } from "../../components/ui/SidePanel";
import {
  formatMoney,
  formatMoneyDelta,
  formatMonthKey,
  formatPercent,
  pluralRu,
} from "../../lib/format";
import { fromKopecks, moneySharePercent, rub, toKopecks } from "../../lib/money";
import { MetricStrip } from "../MetricStrip";
import sheet from "../ReportSheet.module.css";
import { comparisonFor, comparisonNote, comparisonPercent } from "../spendingComparison";
import { spendingMonthForm } from "../uiV2Copy";
import { moneyText } from "../valueFormat";
import {
  BankCoverage,
  comparisonPeriod,
  coverageLabel,
  importPath,
  isNonzero,
  Money,
  shortDate,
  sourceLabels,
  sources,
  spendingPath,
  typeLabels,
  types,
} from "./common";
import { analysisPath, useDiaryContext } from "./ExpenseTabs";
import { PaymentRuleDialog } from "./PaymentRuleDialog";
import { ReserveCard } from "./ReserveCard";
import { ReviewLink } from "./ReviewProgress";
import styles from "./Spending.module.css";
import { operationForms } from "./SpendingOperations";

function totalChange(amount: string, sample: SpendingComparison) {
  return formatMoneyDelta(fromKopecks(toKopecks(amount) - toKopecks(sample.average_total.amount)));
}

export function MonthChange({ data, sample }: { data: SpendingMonth; sample: SpendingComparison }) {
  if (!data.total || !sample.category_changes) return null;
  return (
    <p className={styles.monthChange}>
      <span>
        Изменение итога <strong>{totalChange(data.total.amount, sample)}</strong> к среднему за{" "}
        {comparisonPeriod(sample.months)}
      </span>
      {sample.category_changes.length > 0 && (
        <span>
          {sample.category_changes.length === 1 ? "Изменилась одна категория" : "Главные изменения"}
          {sample.category_changes.map(({ id, name, delta }, index) => (
            <span key={id}>
              {index ? ", " : " · "}
              {name} <strong>{formatMoneyDelta(delta.amount)}</strong>
            </span>
          ))}
        </span>
      )}
    </p>
  );
}

function Sample({ data, sample }: { data: SpendingMonth; sample: SpendingComparison }) {
  return (
    <div className={styles.stack}>
      <div>
        Среднее за {comparisonPeriod(sample.months)}
        <strong className={styles.linkFact}>{moneyText(sample.average_total)}</strong>
      </div>
      {data.total && comparisonFor(data, sample) && (
        <div className={styles.between}>
          К среднему{" "}
          <strong>
            {totalChange(data.total.amount, sample)} ·{" "}
            {formatPercent(comparisonPercent(sample), { signed: true, empty: "нет базы для %" })}
          </strong>
        </div>
      )}
      {sample.months.map((item) => (
        <div key={item.month} className={styles.between}>
          <Link to={`${spendingPath}?month=${item.month}`}>{formatMonthKey(item.month)}</Link>
          <span>
            {item.statement_account_count}{" "}
            {pluralRu(item.statement_account_count, ["счёт", "счета", "счетов"])}
            {!item.same_accounts && " · другой состав"}
            {item.has_manual && " · ручной файл"}
          </span>
        </div>
      ))}
      {comparisonNote(data, sample) && (
        <p className={styles.coverageWarning}>{comparisonNote(data, sample)}</p>
      )}
    </div>
  );
}

function Components({ analysis }: { analysis: FullAnalysis }) {
  const { month, life } = analysis;
  return (
    <>
      <p>
        Регулярные расходы включают повторяющиеся платежи и подписки вне событий. Часть из них может
        быть обязательной.
      </p>
      {(
        [
          ["ordinary", "Регулярные"],
          ["events", "События"],
          ["one_off", "Разовые"],
          ["unknown", "Расходы без разметки"],
          ["known", "Все известные расходы"],
        ] as const
      ).map(([key, label]) => (
        <Link
          key={key}
          className={styles.between}
          to={`${analysisPath}?month=${month}&bucket=${key}`}
        >
          {label}
          <strong>{formatMoney(life[key])} ›</strong>
        </Link>
      ))}
      {life.known !== analysis.editor.coverage.total && (
        <p className={sheet.muted}>
          Здесь возвраты вычтены из расходов. В разборе возвраты без связи с покупкой этого месяца
          учитываются отдельно.
        </p>
      )}
    </>
  );
}

function SourceInfo({ data, onChoose }: { data: SpendingMonth; onChoose: () => void }) {
  const { month } = data;
  return (
    <>
      <p>{coverageLabel(data)}</p>
      <BankCoverage accounts={data.statement_coverage} />
      {!data.has_statement && <p>Банковские выписки не загружены.</p>}
      {!data.has_manual && <p>Ручной файл не загружен.</p>}
      {data.partial && (
        <p className={styles.coverageWarning}>
          Периоды выписок не подтверждают охват всего месяца.
        </p>
      )}
      {sources
        .filter((source) => isNonzero(data.by_source[source]))
        .map((source) => (
          <Link
            className={styles.between}
            key={source}
            onClick={onChoose}
            to={`${spendingPath}?month=${month}&source=${source}#spending-operations`}
          >
            {sourceLabels[source]} <strong>{moneyText(data.by_source[source])} ›</strong>
          </Link>
        ))}
      {data.cash.withdrawn && (
        <p>
          Снято наличными {moneyText(data.cash.withdrawn)}. Учтённые покупки наличными ·{" "}
          {moneyText(data.cash.recorded)}.
        </p>
      )}
      {!!data.entry_links.length && (
        <p>
          Подтверждённые связи с отчётом · {data.entry_links.length}. В итог вошли платежи по
          выписке один раз.
        </p>
      )}
      <Link to={`${analysisPath}?month=${month}#source-check`}>Сверка и пробелы в выписках →</Link>
    </>
  );
}

export function MonthlyBreakdown({
  data,
  children,
  categories,
}: {
  data: SpendingMonth;
  children: ReactNode;
  categories: ReactNode;
}) {
  const { month, by_type, open_exceptions, processing_count } = data;
  const state = useDiaryContext(month);
  const [detail, setDetail] = useState<
    | "Среднее и состав расходов"
    | "Регулярные расходы"
    | "Обязательные расходы"
    | "Источники месяца"
    | null
  >(null);
  const [purchase, setPurchase] = useState<SpendingOperation | null>(null);
  const query = useQuery({
    queryKey: ["spending", "analysis", month, null],
    queryFn: ({ signal }) => readAnalysis(month, null, signal),
    refetchOnMount: "always",
    gcTime: 0,
  });
  const analysis = !query.isError && query.data?.month === month ? query.data : null;
  const coverage = analysis?.editor.coverage;
  const incomplete =
    data.partial ||
    !data.has_statement ||
    !data.coverage.full ||
    !data.total ||
    !!open_exceptions.count ||
    !!processing_count ||
    !!analysis?.limits.length;
  const actual = data.total ?? data.known_subtotal;
  const mandatory = by_type.mandatory;
  const share =
    mandatory &&
    toKopecks(mandatory.amount) >= 0n &&
    data.total &&
    toKopecks(data.total.amount) > 0n
      ? moneySharePercent(mandatory.amount, data.total.amount)
      : null;
  const sample = comparisonFor(data);
  const percent = sample && comparisonPercent(sample);
  const review = `${analysisPath}?month=${month}`;
  const banks = new Set(data.statement_coverage?.map((item) => item.source)).size;
  const arrow = <span aria-hidden="true">›</span>;
  const split = [
    open_exceptions.excluded_count ? `вне итога — ${open_exceptions.excluded_count}` : "",
    open_exceptions.double_risk_count
      ? `с риском двойного учёта — ${open_exceptions.double_risk_count}`
      : "",
  ].filter(Boolean);
  return (
    <>
      <MetricStrip
        label="Расходы месяца"
        items={[
          {
            label: `Расходы в ${spendingMonthForm(month, "prepositional")}`,
            value: <Money value={actual} />,
            icon: arrow,
            note: incomplete ? (
              <span className={styles.badge}>Известная часть</span>
            ) : sample ? (
              <>
                <span className={styles.change} data-down={percent?.startsWith("-")}>
                  {formatPercent(percent, { signed: true, empty: "Нет базы для %" })}
                </span>{" "}
                к среднему за {sample.months.length} мес.
              </>
            ) : data.comparison ? (
              "Несопоставимые источники"
            ) : (
              "Нет полных месяцев для сравнения"
            ),
            onSelect: () => setDetail("Среднее и состав расходов"),
          },
          {
            label: "Регулярные",
            value: (
              <Money value={analysis?.life.ordinary != null ? rub(analysis.life.ordinary) : null} />
            ),
            icon: arrow,
            note: analysis ? (
              <>
                {analysis.life.unclassified_count > 0 ? (
                  <span className={styles.badge}>Неполная разметка</span>
                ) : incomplete ? (
                  <span className={styles.badge}>Известная часть</span>
                ) : null}
                Включая подписки
              </>
            ) : query.isError ? (
              "Разбор недоступен"
            ) : (
              "Загружаем разбор…"
            ),
            onSelect: () => setDetail("Регулярные расходы"),
          },
          {
            label: "Обязательные",
            value: <Money value={mandatory} />,
            icon: arrow,
            note: share
              ? `${formatPercent(share, { share: true })} ${incomplete ? "известных" : "всех"} трат`
              : "Доля не рассчитана",
            onSelect: () => setDetail("Обязательные расходы"),
          },
        ]}
      >
        {children}
      </MetricStrip>
      {coverage && <ReviewLink month={month} value={coverage} incomplete={incomplete} />}
      {query.isError && (
        <p role="alert">
          Разбор временно недоступен.{" "}
          <button type="button" className={styles.actionLink} onClick={() => void query.refetch()}>
            Повторить
          </button>
        </p>
      )}
      {(processing_count > 0 ||
        open_exceptions.count > 0 ||
        Boolean(data.reviewable_pending_count)) && (
        <div className={`${styles.actions} ${styles.warning}`}>
          {processing_count > 0 && (
            <p>
              В обработке {processing_count} {pluralRu(processing_count, operationForms)} на{" "}
              {moneyText(data.processing_total)}. Сумма может измениться.
            </p>
          )}
          {Boolean(data.reviewable_pending_count) && (
            <Link to={importPath(month, true)} state={state}>
              Проверить платежи в обработке →
            </Link>
          )}
          {open_exceptions.count > 0 && (
            <>
              <p>
                На проверке {open_exceptions.count}{" "}
                {pluralRu(open_exceptions.count, operationForms)}
                {split.length ? ` · ${split.join(", ")}` : ""}.
              </p>
              <Link to={importPath(month, true)} state={state}>
                Проверить исключения →
              </Link>
            </>
          )}
        </div>
      )}
      <div className={styles.monthColumns}>
        {categories}
        <div className={styles.stack}>
          {data.top_purchases.length > 0 && (
            <section className={sheet.section}>
              <h2>Крупные покупки</h2>
              <div>
                {data.top_purchases.slice(0, 3).map((item) => (
                  <button
                    type="button"
                    className={styles.between}
                    key={item.id}
                    onClick={() => setPurchase(item)}
                  >
                    <span>
                      {item.description}
                      <small>
                        {shortDate(item.date)} · {item.category_name}
                      </small>
                    </span>
                    <strong>
                      <Money value={item.amount} /> ›
                    </strong>
                  </button>
                ))}
              </div>
            </section>
          )}
          <ReserveCard month={month} />
          <button
            className={`${sheet.section} ${styles.sourceButton}`}
            type="button"
            onClick={() => setDetail("Источники месяца")}
          >
            {banks ? `${banks} ${pluralRu(banks, ["банк", "банка", "банков"])} · ` : ""}
            {data.has_statement
              ? `${data.statement_account_count} ${pluralRu(data.statement_account_count, ["счёт", "счета", "счетов"])} · ${data.coverage.full ? "полный месяц" : "частичный охват"}`
              : coverageLabel(data)}{" "}
            →
          </button>
        </div>
      </div>
      {purchase && (
        <PaymentRuleDialog
          purchase={{ month, source: purchase.source, id: purchase.id }}
          detached={[]}
          onClose={() => setPurchase(null)}
        />
      )}
      <SidePanel open={!!detail} title={detail ?? ""} onClose={() => setDetail(null)}>
        {detail === "Среднее и состав расходов" && (
          <>
            <div className={styles.between}>
              {formatMonthKey(month)}
              {incomplete && " · частично"}
              <strong>{moneyText(actual)}</strong>
            </div>
            {data.comparison ? (
              <>
                <p>
                  Для среднего берём до трёх прошлых месяцев с полными выписками и известным итогом.
                </p>
                <Sample data={data} sample={data.comparison} />
                {data.comparison.same_accounts && (
                  <>
                    <h3>С теми же счетами</h3>
                    <Sample data={data} sample={data.comparison.same_accounts} />
                  </>
                )}
              </>
            ) : (
              <p>
                {data.partial
                  ? "Частичный месяц со средним не сравнивается."
                  : "Для сравнения нужен полный прошлый месяц."}
              </p>
            )}
            {analysis && <Components analysis={analysis} />}
          </>
        )}
        {detail === "Регулярные расходы" &&
          (analysis ? (
            <Components analysis={analysis} />
          ) : (
            <Link to={review}>Перейти к разбору →</Link>
          ))}
        {detail === "Обязательные расходы" && (
          <>
            {data.categories_by_type.mandatory.map((item) => (
              <div key={item.id} className={styles.between}>
                {item.name}
                <strong>{moneyText(item.amount)}</strong>
              </div>
            ))}
            <h3>По типам</h3>
            {types.map((type) => (
              <Link
                key={type}
                className={styles.between}
                to={`${spendingPath}?month=${month}&type=${type}#spending-operations`}
                onClick={() => setDetail(null)}
              >
                {typeLabels[type]} <strong>{moneyText(by_type[type])} ›</strong>
              </Link>
            ))}
          </>
        )}
        {detail === "Источники месяца" && (
          <SourceInfo data={data} onChoose={() => setDetail(null)} />
        )}
      </SidePanel>
    </>
  );
}
