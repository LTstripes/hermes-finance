import { useQuery } from "@tanstack/react-query";

import type { Fact } from "../api/diaryAnalysis";
import { getPayroll, type Payroll } from "../api/payroll";
import { formatRateBps } from "../components/SalaryTaxRateSummary";
import { formatDate, formatMoney } from "../lib/format";
import { toKopecks } from "../lib/money";
import styles from "./MonthSalaryTax.module.css";
import { creditLabels } from "./SberIncomePanel";

/** Owner decision 15.11.2026: explain only differences above 1 000 RUB (100 000 kopecks). */
const MATERIAL_NET_DIFFERENCE_KOPECKS = 100_000n;

function payrollAmount(fact: Fact) {
  if (fact.state === "ambiguous_zero") return "0 ₽ без подтверждения";
  if (fact.state === "partial") return `${formatMoney(fact.amount)} (частично)`;
  return formatMoney(fact.amount);
}

const reasons = {
  withheld_exceeds_gross: "В записи удержано больше, чем начислено.",
  components_conflict: "Начисление за вычетом удержания не совпадает с суммой на руки.",
  unverified: "Не все суммы в записи подтверждены.",
  unavailable: "Сумма на руки не подтверждена.",
  aligned: "",
};

function PayrollNote({ data, editor }: { data: Payroll; editor: boolean }) {
  const reason = reasons[data.payroll_check];
  const actual = data.net;
  const calculated = data.estimated_net;
  // Compare two backend facts for display only, never infer a tax from their difference.
  const gap =
    !editor &&
    (actual.state === "recorded" || actual.state === "zero") &&
    actual.amount != null &&
    calculated != null
      ? toKopecks(actual.amount) - toKopecks(calculated)
      : 0n;
  const mismatch = gap > MATERIAL_NET_DIFFERENCE_KOPECKS || -gap > MATERIAL_NET_DIFFERENCE_KOPECKS;
  const warning =
    data.year_basis === "history_gap"
      ? "Годовая база неполна. Для расчёта налога и прогноза не хватает данных за прошлые месяцы."
      : data.year_basis === "needs_review"
        ? "Годовая база может быть неполной. До сверки с расчётными листками налог и прогноз — ориентиры."
        : "";
  if (!reason && !warning && !mismatch) return null;
  return (
    <p className={styles.difference}>
      {reason}{" "}
      {reason &&
        data.salary_net_basis === "bank_total_matches" &&
        "Банк подтверждает только сумму на руки. "}
      {mismatch && !reason && (
        <>
          Фактически на руки <span className="num">{formatMoney(actual.amount)}</span>, по расчёту —{" "}
          <span className="num">{formatMoney(calculated)}</span>. Выплата отличается от расчётной.{" "}
        </>
      )}
      {mismatch && reason && <>На руки по расчёту — {formatMoney(calculated)}. </>}
      {warning}
    </p>
  );
}

function BankSalary({ data }: { data: Payroll }) {
  const { credits, bank_salary: bank, salary_net_basis: basis } = data;
  if (!credits?.length)
    return (
      <p className={styles.flow}>
        {credits
          ? "Зачисления зарплаты в выписке не найдены."
          : "Нет данных выписки Сбера за месяц."}
      </p>
    );
  return (
    <details>
      <summary>
        Зачислено Сбером{credits.some((c) => c.kind === "vacation") && " с отпускными"}{" "}
        <strong>{formatMoney(bank)}</strong>
        {basis === "bank_total_matches" && " · совпадает с суммой на руки"}
        {basis === "bank_differs" && " · сумма отличается от записи"}
        {credits.some((c) => c.kind === "bonus" || c.kind === "annual_bonus") &&
          " · премии отдельно"}
      </summary>
      <p className={styles.flow}>
        {credits
          .map(
            (credit) =>
              `${formatDate(credit.day)} · ${creditLabels[credit.kind]} ${formatMoney(credit.amount)}`,
          )
          .join(" / ")}
      </p>
    </details>
  );
}

/** One coherent read also works when incomplete year history makes the summary unavailable. */
export function MonthSalaryTax({
  monthId,
  view = "overview",
  title,
}: {
  monthId: number;
  view?: "overview" | "report" | "planner" | "editor";
  title?: string;
}) {
  const query = useQuery({
    queryKey: ["payroll", monthId],
    queryFn: ({ signal }) => getPayroll(monthId, signal),
    retry: false,
    refetchOnMount: "always",
    gcTime: 0,
  });
  const data = query.data;
  if (query.isFetching) return null;
  if (query.isError || data?.reporting_month_id !== monthId) {
    return (
      <p className={styles.flow}>
        Сверка зарплаты недоступна.{" "}
        <button type="button" onClick={() => void query.refetch()}>
          Повторить сверку
        </button>
      </p>
    );
  }
  const missing = data.gross.state === "missing" && data.net.state === "missing";
  if (missing && !data.credits?.length && view !== "planner") return null;
  if (view === "editor")
    return (
      <div className={styles.flow}>
        <span>
          Удержано по записи <strong>{payrollAmount(data.withheld)}</strong>
        </span>
        <PayrollNote data={data} editor />
      </div>
    );
  if (missing && !data.credits?.length)
    return (
      <p className={styles.difference}>
        За месяц нет подтверждённого начисления. Годовая база и прогноз могут быть неполными.
      </p>
    );
  const rates = data.rates_bps.map(formatRateBps);
  return (
    <section
      aria-label="Налог на зарплату"
      className={styles.summary}
      data-report={view !== "overview" || undefined}
    >
      {view === "report" ? <h2>{title ?? "Зарплата"}</h2> : null}
      <p className={styles.flow}>
        <span>
          До налога <strong>{payrollAmount(data.gross)}</strong>
        </span>
        <span>
          Удержано по записи <strong>{payrollAmount(data.withheld)}</strong>
        </span>
        <span>
          На руки <strong>{payrollAmount(data.net)}</strong>
        </span>
      </p>
      <BankSalary data={data} />
      <p className={styles.flow}>
        <span>
          Расчётный налог{rates.length ? <span className="num"> ({rates.join(" + ")})</span> : null}{" "}
          <strong>{formatMoney(data.estimated_tax)}</strong>
        </span>
      </p>
      <PayrollNote data={data} editor={false} />
      {view === "planner" && data.year_basis === "salary_only" && (
        <p className={styles.flow}>
          В расчёте только внесённая зарплата. Для прогноза на год сверь базу с расчётными листками.
        </p>
      )}
    </section>
  );
}
