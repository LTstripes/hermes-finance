import { useQuery } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router";
import {
  type Analysis,
  type Amount,
  type Evidence,
  type Fact,
  readAnalysis,
} from "../../api/diaryAnalysis";
import { Select } from "../../components/ui";
import { formatMoney, formatMonthKey } from "../../lib/format";
import sheet from "../ReportSheet.module.css";
import { UiV2Shell } from "../UiV2Shell";
import { UiV2Notice, UiV2Skeleton, UiV2WidgetState } from "../UiV2StateBlocks";
import {
  currentMonth,
  monthPath,
  MonthSelect,
  rangeText,
  Section,
  shortDate,
  validMonth,
} from "./common";
import { ExpenseTabs } from "./ExpenseTabs";
import styles from "./Spending.module.css";

const reasons: Record<string, string> = {
  no_upload: "Дневник не загружен",
  no_statement: "Нет банковских выписок",
  partial_statement: "Выписки покрывают часть месяца",
  unresolved: "Остались вопросы по операциям",
  pending: "Есть операции в обработке",
  no_previous_data: "Нет данных за второй месяц",
  previous_incomplete: "Второй месяц неполный или требует проверки",
  different_accounts: "Состав счетов различается",
  different_additions: "Различаются источники ручных дополнений",
  same_month: "Выбери другой месяц для сравнения",
  tax_history_gap: "Для расчёта налога с начала года не хватает данных",
  tax_difference: "Удержание отличается от расчётного налога",
  net_difference: "Выплата отличается от расчётной суммы",
  components_differ: "Начисление за вычетом удержаний отличается от выплаты",
  different_payment_month: "Часть выплат относится к другому месяцу начисления",
  payment_date_unverified: "Для сверки с выпиской не хватает дат выплат",
  bank_difference: "Зачисления по выписке отличаются от известных выплат по дате",
};
const methods = {
  cash: "Наличные",
  alfa: "Альфа вручную",
  sber: "Сбер вручную",
  other: "Оплата не указана",
  report: "Записи отчёта",
};
const states = {
  missing: "Нет записей",
  zero: "Подтверждённый ноль",
  recorded: "По записям",
  partial: "Частичная сумма",
  ambiguous_zero: "Ноль без подтверждения",
};
export function amount(value: Amount) {
  return formatMoney(value, { currency: "₽", empty: "—" });
}

function Figure({ label, fact }: { label: string; fact: Fact }) {
  return (
    <div className={sheet.figure}>
      <strong className={sheet.figureValue}>{amount(fact.amount)}</strong>
      <span className={sheet.figureLabel}>{label}</span>
      <span className={sheet.muted}>{states[fact.state]}</span>
    </div>
  );
}

export function Income({ data }: { data: Evidence }) {
  if (![data.gross, data.active, data.dated, data.bank_salary].some((f) => f.amount !== null))
    return <p className={sheet.muted}>Нет записей о зарплате и других активных доходах.</p>;
  return (
    <Section title="Зарплата и другие активные доходы">
      <div className={sheet.figures}>
        <Figure label="Начислено по отчёту" fact={data.gross} />
        <Figure label="Удержано по отчёту" fact={data.withheld} />
        <Figure label="На руки по отчёту" fact={data.net} />
        <Figure label="Активные доходы, включая зарплату" fact={data.active} />
      </div>
      <div className={styles.sources}>
        <span>Налоговая база с начала года · {amount(data.taxable_ytd)}</span>
        <span>Налог по расчёту · {amount(data.estimated_tax.amount)}</span>
        <span>На руки по расчёту · {amount(data.estimated_net.amount)}</span>
      </div>
      {data.received_dates.length > 0 && (
        <p>Выплаты из отчёта · {data.received_dates.map((d) => shortDate(d, true)).join(", ")}</p>
      )}
      {(data.dated.amount !== null || data.bank_salary.amount !== null) && (
        <div className={styles.sources}>
          <span>По датам получения в этом месяце · {amount(data.dated.amount)}</span>
          {data.bank_salary.amount !== null && (
            <span>
              Зарплата, аванс и отпускные в выписке Сбера · {amount(data.bank_salary.amount)}
            </span>
          )}
        </div>
      )}
      {data.checks.length > 0 && (
        <p className={styles.coverageWarning}>
          {data.checks.map((key) => reasons[key]).join(". ")}.
        </p>
      )}
    </Section>
  );
}

function accountName(account: Analysis["accounts"][number]) {
  return `${account.bank === "sber_pdf" ? "Сбер" : "Альфа"} · счёт ${account.ref.slice(1)}`;
}

export function Coverage({ data, compare }: { data: Analysis; compare: (month: string) => void }) {
  const { financial, comparison } = data;
  const options = new Set([...data.months, ...(comparison.previous ? [comparison.previous] : [])]);
  return (
    <>
      <Section title="Какие расходы учтены">
        <div className={sheet.figures}>
          <Figure label="Дневник" fact={data.diary} />
          <Figure
            label={
              financial.report.source === "approved_diary" ? "Принято из дневника" : "Записи отчёта"
            }
            fact={financial.report}
          />
          {financial.diary_minus_report !== null && (
            <div className={sheet.figure}>
              <strong className={sheet.figureValue}>{amount(financial.diary_minus_report)}</strong>
              <span className={sheet.figureLabel}>Дневник минус отчёт</span>
            </div>
          )}
        </div>
        {data.accounts.length > 0 && (
          <div className={styles.categories}>
            {data.accounts.map((a) => (
              <div className={styles.actions} key={a.ref}>
                <strong>{accountName(a)}</strong>
                <span>
                  {a.periods.length ? a.periods.map(rangeText).join(", ") : "Период не указан"}
                </span>
                <span className="num">{amount(a.amount)}</span>
                {a.gaps && a.gaps.length > 0 && (
                  <span className={styles.coverageWarning}>
                    Пробелы · {a.gaps.map(rangeText).join(", ")}
                  </span>
                )}
              </div>
            ))}
            <p className={sheet.muted}>
              Полная выписка охватывает один счёт. У других счетов период участия может быть
              неизвестен.
            </p>
          </div>
        )}
        {(data.manual_file || data.additions.length > 0) && (
          <div className={styles.sources}>
            <strong>Ручные дополнения</strong>
            {data.additions.map((a) => (
              <span key={a.method}>
                {methods[a.method]} · {a.count} на {amount(a.amount)}
              </span>
            ))}
            {data.manual_file && !data.additions.some((a) => a.method !== "report") && (
              <span>Файл без учтённых строк</span>
            )}
          </div>
        )}
      </Section>
      <Section
        title="Сравнение месяцев"
        actions={
          <label htmlFor="analysis-compare" className={sheet.select}>
            Сравнить с{" "}
            <Select
              id="analysis-compare"
              aria-label="Сравнить с"
              value={comparison.previous ?? ""}
              onChange={(e) => compare(e.target.value)}
            >
              {[...options]
                .sort()
                .reverse()
                .filter((key) => key !== data.month)
                .map((key) => (
                  <option key={key} value={key}>
                    {formatMonthKey(key)}
                  </option>
                ))}
            </Select>
          </label>
        }
      >
        {comparison.comparable ? (
          <p>
            По одинаковым источникам · {amount(data.diary.amount)} против{" "}
            {amount(comparison.previous_total)}
          </p>
        ) : (
          <p className={styles.coverageWarning}>
            {comparison.limits.map((r) => reasons[r]).join(". ")}. Общие итоги несопоставимы.
          </p>
        )}
        {comparison.current_bank !== null && (
          <p>
            Только полные выписки по общим счетам · {amount(comparison.current_bank)} против{" "}
            {amount(comparison.previous_bank)}.{" "}
            {data.accounts
              .filter((a) => comparison.common_accounts.includes(a.ref))
              .map(accountName)
              .join(", ")}
            .
          </p>
        )}
      </Section>
    </>
  );
}

export default function DiaryAnalysisPage() {
  const [params, update] = useSearchParams();
  const month = params.get("month") ?? currentMonth();
  const previous = params.get("previous");
  const invalid = !validMonth(month) || (previous !== null && !validMonth(previous));
  const query = useQuery({
    queryKey: ["spending", "analysis", month, previous],
    queryFn: ({ signal }) => readAnalysis(month, previous, signal),
    enabled: !invalid,
  });
  const data = query.data;
  return (
    <UiV2Shell
      showRefresh={false}
      busy={query.isLoading}
      header={
        <div className={`${styles.actions} ${styles.screenHeader}`}>
          <h1>Разбор расходов</h1>
          <MonthSelect
            month={invalid ? currentMonth() : month}
            onChange={(value) => update({ month: value })}
          />
          {!invalid && <Link to={monthPath(month)}>К операциям</Link>}
        </div>
      }
    >
      <div className={sheet.sheet}>
        <ExpenseTabs month={month} />
        {invalid ? (
          <UiV2WidgetState title="Такого месяца нет" />
        ) : query.isError ? (
          <UiV2Notice title="Не удалось загрузить разбор" retry={() => void query.refetch()}>
            Проверь подключение к приложению.
          </UiV2Notice>
        ) : !data || data.month !== month ? (
          <UiV2Skeleton label="Загружаем разбор" />
        ) : (
          <div key={month} className={sheet.sheet}>
            <Coverage
              data={data}
              compare={(value) => update({ month, previous: value }, { preventScrollReset: true })}
            />
            <Income data={data.financial} />
          </div>
        )}
      </div>
    </UiV2Shell>
  );
}
