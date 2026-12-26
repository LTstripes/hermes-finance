import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { Link, useLocation, useSearchParams } from "react-router";
import {
  type Analysis,
  type Amount,
  type Evidence,
  type Fact,
  readAnalysis,
} from "../../api/diaryAnalysis";
import { Select } from "../../components/ui";
import { spendingApi } from "../../api/spending";
import { formatMoney, formatMoneyDelta, formatMonthKey } from "../../lib/format";
import sheet from "../ReportSheet.module.css";
import { UiV2Shell } from "../UiV2Shell";
import { UiV2Notice, UiV2Skeleton, UiV2WidgetState } from "../UiV2StateBlocks";
import { currentMonth, spendingPath, rangeText, Section, shortDate, validMonth } from "./common";
import { ExpenseHeader, ExpenseTabs, diaryPath, useDiaryContext } from "./ExpenseTabs";
import { DiaryLife } from "./DiaryLife";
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
      <Section title="Какие расходы учтены" id="source-check">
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
              <strong className={sheet.figureValue}>
                {formatMoneyDelta(financial.diary_minus_report)}
              </strong>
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

const balanceLabels = {
  confirmed: "Подтверждено на дату отчёта",
  carried: "Остаток перенесён без нового подтверждения",
  legacy: "Давность подтверждения неизвестна",
  multiple: "Несколько ипотек, нужна отдельная сверка",
  missing: "Нет снимка за этот месяц",
};

export function MortgageSection({ data }: { data: NonNullable<Analysis["mortgage"]> }) {
  return (
    <Section title="Ипотека">
      <div className={sheet.figures}>
        {[
          ["По договору", data.contract],
          ["Списано банком", data.bank],
          ["Учтено вручную", data.manual],
          ["Остаток долга", data.balance],
        ].map(([label, value]) => (
          <div key={label} className={sheet.figure}>
            <strong className={sheet.figureValue}>{amount(value)}</strong>
            <span className={sheet.figureLabel}>{label}</span>
          </div>
        ))}
      </div>
      {data.replaced_report !== null && (
        <p>Списания уже заменили в дневнике запись отчёта на {amount(data.replaced_report)}.</p>
      )}
      {data.status === "review" ? (
        <p className={styles.coverageWarning}>
          Проверь возможное совпадение платежей. Оценка не добавлена.
        </p>
      ) : data.estimate !== null ? (
        <p>
          Списания нет в дневнике. Если принять платёж по договору, к известным расходам добавится{" "}
          {amount(data.estimate)}
          {data.with_estimate !== null ? `, получится ${amount(data.with_estimate)}` : ""}. В отчёте
          оценка не учитывается.
          {data.ordinary_with_estimate !== null &&
            ` Обычные расходы с оценкой · ${amount(data.ordinary_with_estimate)}.`}
        </p>
      ) : data.status === "manual" ? (
        <p>Учтён ручной платёж. Банковское списание не подтверждено.</p>
      ) : null}
      {data.payment !== null || data.early_principal !== null ? (
        <div className={styles.sources}>
          <span>Платёж за месяц · {amount(data.payment)}</span>
          <span>Основной долг · {amount(data.principal)}</span>
          <span>Проценты · {amount(data.interest)}</span>
          {data.early_principal !== null && (
            <span>Досрочное погашение · {amount(data.early_principal)}</span>
          )}
        </div>
      ) : null}
      <p className={sheet.muted}>
        {balanceLabels[data.balance_source]}
        {data.balance_date ? ` · ${shortDate(data.balance_date, true)}` : ""}
        {data.snapshot_date && data.balance_date !== data.snapshot_date
          ? `. Снимок жилья от ${shortDate(data.snapshot_date, true)}`
          : ""}
        {data.balance_change !== null
          ? `. Изменение остатка за месяц · ${amount(data.balance_change)}`
          : ""}
        .
      </p>
    </Section>
  );
}

export function reconciliation(data: Analysis) {
  const delta = data.financial.diary_minus_report;
  const incomplete =
    !!data.limits.length ||
    !["zero", "recorded"].includes(data.diary.state) ||
    !["zero", "recorded"].includes(data.financial.report.state);
  const differences = delta !== null && /[1-9]/.test(delta);
  const label = differences
    ? `Дневник минус отчёт ${formatMoneyDelta(delta)}`
    : delta === null
      ? "Нет сопоставимого итога"
      : incomplete
        ? "Учтённые расходы в дневнике и отчёте совпадают"
        : "Расходы в дневнике и отчёте совпадают";
  return {
    label: incomplete ? `${label} · неполный охват` : label,
    warn: incomplete || delta === null || differences,
  };
}

function Reconciliation({ data, compare }: { data: Analysis; compare: (value: string) => void }) {
  const location = useLocation();
  const details = useRef<HTMLDetailsElement>(null);
  useEffect(() => {
    if (location.hash !== "#source-check" || !details.current) return;
    details.current.open = true;
    details.current.querySelector("summary")?.focus({ preventScroll: true });
    details.current.scrollIntoView({ block: "start" });
  }, [location.hash]);
  const status = reconciliation(data);
  return (
    <details ref={details} className={`${sheet.section} ${styles.reconciliation}`}>
      <summary>
        <strong>Сверка месяца</strong>
        <span className={status.warn ? styles.coverageWarning : undefined}>{status.label}</span>
        <span className={styles.sectionLink}>Подробности</span>
      </summary>
      <div className={sheet.sheet}>
        <Coverage data={data} compare={compare} />
        {data.mortgage && <MortgageSection data={data.mortgage} />}
        <Income data={data.financial} />
      </div>
    </details>
  );
}

export default function DiaryAnalysisPage() {
  const [params, update] = useSearchParams();
  const month = params.get("month") ?? currentMonth();
  const previous = params.get("previous");
  const invalid =
    !validMonth(month) ||
    params.getAll("month").length > 1 ||
    params.getAll("previous").length > 1 ||
    (previous !== null && !validMonth(previous));
  const context = useDiaryContext(month);
  const category = params.get("category");
  const source = useQuery({
    queryKey: ["spending", "month", month],
    queryFn: ({ signal }) => spendingApi.month(month, signal),
    enabled: !invalid && category !== null,
  });
  const sourceCategory = source.data?.categories.find((item) => String(item.id) === category)?.name;
  const uploaded = useLocation().state?.spending;
  const query = useQuery({
    queryKey: ["spending", "analysis", month, previous],
    queryFn: ({ signal }) => readAnalysis(month, previous, signal),
    enabled: !invalid,
    // Payments, imports and the report itself can change on other pages.
    refetchOnMount: "always",
    gcTime: 0,
  });
  const data = query.data;
  return (
    <UiV2Shell
      showRefresh={false}
      busy={query.isLoading}
      header={
        <ExpenseHeader
          month={invalid ? currentMonth() : month}
          selectMonth={(value) => update({ month: value })}
        />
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
        ) : !data || data.month !== month || (category !== null && source.isLoading) ? (
          <UiV2Skeleton label="Загружаем разбор" />
        ) : (
          <div key={month} className={sheet.sheet}>
            {uploaded?.month === month && (
              <p role="status">
                {formatMonthKey(month)} обновлён · добавлено {uploaded.added}, изменено{" "}
                {uploaded.changed}, удалено {uploaded.removed}.
              </p>
            )}
            <Reconciliation
              data={data}
              compare={(value) => {
                const next = new URLSearchParams(params);
                next.set("month", month);
                next.set("previous", value);
                update(next, { preventScrollReset: true });
              }}
            />
            {category !== null && (source.isError || !sourceCategory) ? (
              <UiV2Notice
                title="Категория недоступна"
                retry={source.isError ? () => void source.refetch() : undefined}
              >
                <Link to={`${spendingPath}/analysis?month=${month}`}>Все категории →</Link>
              </UiV2Notice>
            ) : data.life.known !== null ? (
              <DiaryLife
                key={sourceCategory}
                data={data}
                previous={previous}
                sourceCategory={sourceCategory}
              />
            ) : (
              <UiV2WidgetState title="Расходов для разбора пока нет" />
            )}
            <div className={styles.between}>
              <Link to={`${diaryPath(spendingPath, month, params)}#spending-operations`}>
                К операциям
              </Link>
              {!data.editor.rows.length && (
                <Link to={`/v2/data/rules?month=${month}`} state={context}>
                  Категории и правила →
                </Link>
              )}
            </div>
          </div>
        )}
      </div>
    </UiV2Shell>
  );
}
