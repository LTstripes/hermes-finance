import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useEffect, useMemo, useRef, useState } from "react";

import { formatApiError } from "../api/client";
import { listIncomes, updateIncome } from "../api/incomes";
import { listSberCredits } from "../api/sberIncome";
import { getMonthSummary } from "../api/summary";
import type { IncomeEntry, SalaryTaxSummary } from "../api/types";
import { formatRateBps } from "../components/SalaryTaxRateSummary";
import { Button, DataValue, Field } from "../components/ui";
import { formatDate, formatMoney } from "../lib/format";
import { findIncome, upsertSalaryLine, upsertSimpleIncomeLine } from "../lib/incomeLines";
import {
  isBlankMoney,
  moneyAmount,
  normalizeMoneyInput,
  sumMoneyAmounts,
  toKopecks,
} from "../lib/money";
import { IncomeSlip } from "./IncomeSlip";
import { MonthMoneyInput } from "./MonthMoneyInput";
import { MonthSalaryTax } from "./MonthSalaryTax";
import { MonthSaveBar } from "./MonthSaveBar";
import { SberIncomePanel, type SberNetChange } from "./SberIncomePanel";
import styles from "./UiV2MonthEditor.module.css";
import type { MonthEditorContext } from "./UiV2MonthEditorPage";

type IncomeForm = {
  salaryGross: string;
  salaryActualNet: string;
  bonus: string;
  sideIncome: string;
  cashback: string;
};

type SalaryTaxRatePart = {
  rate_bps: number;
};

const EMPTY_FORM: IncomeForm = {
  salaryGross: "",
  salaryActualNet: "",
  bonus: "",
  sideIncome: "",
  cashback: "",
};

const SIMPLE_LINES = [
  { key: "bonus", type: "bonus", name: "Премия" },
  { key: "sideIncome", type: "side_income", name: "Подработка" },
  { key: "cashback", type: "cashback", name: "Кэшбэк" },
] as const;

function PaymentTotal({ label, rows }: { label: string; rows: IncomeEntry[] }) {
  const total = sumMoneyAmounts(
    rows.filter((row) => row.include_in_cash_flow).map((row) => row.net_amount.amount),
  );
  return (
    <details className={styles.paymentTotal}>
      <summary>
        {label} ({rows.length})<strong>{formatMoney(total)}</strong>
      </summary>
      <ul>
        {rows.map((row) => (
          <li key={row.id}>
            <span>
              {formatDate(row.received_at, { empty: "Без даты" })}
              {row.name && ` · ${row.name}`}
              {row.actual_fact_origin === "clone_template_v1" && " · Перенесено"}
              {!row.include_in_cash_flow && " · Вне итога"}
            </span>
            <strong>{formatMoney(row.net_amount.amount)}</strong>
          </li>
        ))}
      </ul>
    </details>
  );
}

function formFromIncomes(incomes: IncomeEntry[]): IncomeForm {
  const salary = findIncome(incomes, "salary");
  const bonus = findIncome(incomes, "bonus");
  const side = findIncome(incomes, "side_income");
  const cashback = findIncome(incomes, "cashback");
  return {
    salaryGross: moneyAmount(salary?.gross_amount),
    salaryActualNet: moneyAmount(salary?.net_amount),
    bonus: moneyAmount(bonus?.net_amount),
    sideIncome: moneyAmount(side?.net_amount),
    cashback: moneyAmount(cashback?.net_amount),
  };
}

function sameForm(a: IncomeForm, b: IncomeForm): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

function canonicalMoney(value: string): string | null {
  const trimmed = value.trim();
  if (trimmed === "") return "";
  return normalizeMoneyInput(trimmed);
}

/** Exact-money comparison: "1000" === "1 000,00" === "1000.00", blank stays distinct from zero. */
function sameMoney(a: string, b: string): boolean {
  const left = canonicalMoney(a);
  const right = canonicalMoney(b);
  if (left === null || right === null) return a === b;
  if (left === "" || right === "") return left === right;
  return toKopecks(left) === toKopecks(right);
}

function isZeroMoney(value: string): boolean {
  const normalized = canonicalMoney(value);
  if (normalized === null || normalized === "") return true;
  return toKopecks(normalized) === 0n;
}

function matchesSavedSalary(
  form: IncomeForm,
  previous: IncomeEntry | undefined,
  saved: IncomeEntry | undefined,
): boolean {
  if (isBlankMoney(form.salaryGross) && isBlankMoney(form.salaryActualNet)) return !saved;
  if (isBlankMoney(form.salaryGross) && !isZeroMoney(form.salaryActualNet)) {
    return (
      saved?.gross_amount === null &&
      saved.tax_amount === null &&
      sameMoney(saved.net_amount.amount, form.salaryActualNet)
    );
  }
  return (
    !!saved &&
    saved.gross_amount !== null &&
    saved.tax_amount !== null &&
    sameMoney(saved.gross_amount.amount, form.salaryGross.trim() || "0.00") &&
    sameMoney(saved.net_amount.amount, form.salaryActualNet.trim() || "0.00") &&
    sameMoney(saved.tax_amount.amount, previous?.tax_amount?.amount ?? "0.00")
  );
}

/** Leaf section #559: salary and other month income, isolated from the shared editor frame. */
export function MonthIncomeSection({ context }: { context: MonthEditorContext }) {
  const { month, readOnly, refresh, setDirty } = context;
  const queryClient = useQueryClient();
  const incomesQuery = useQuery({
    queryKey: ["month-income", month.id],
    queryFn: ({ signal }) => listIncomes(month.id, signal),
    retry: false,
  });
  const summaryQuery = useQuery({
    queryKey: ["month-income-summary", month.id],
    queryFn: ({ signal }) => getMonthSummary(month.id, signal, false),
    retry: false,
  });

  const [form, setForm] = useState<IncomeForm>(EMPTY_FORM);
  const [baseline, setBaseline] = useState<IncomeForm>(EMPTY_FORM);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  /**
   * After a failed write the canonical rows may already contain some of the
   * attempts (partial or persisted-but-timeout creates). Retry stays gated
   * until this exact month has been re-read, so a stale ID map can never turn
   * a retry into a duplicate income.
   */
  const [recovery, setRecovery] = useState<"idle" | "pending" | "confirmed" | "failed">("idle");
  const [recoveryError, setRecoveryError] = useState<string | null>(null);
  const [attempted, setAttempted] = useState<(keyof IncomeForm)[]>([]);
  const [identity, setIdentity] = useState(month.id);
  const operation = useRef(0);
  const incomes = incomesQuery.isSuccess ? incomesQuery.data : null;
  const draft = useMemo(() => (incomes ? formFromIncomes(incomes) : null), [incomes]);
  // After a partial write, reverting to the original value may itself require a write.
  // Compare the reread only for attempted lines, never for an unrelated cloned row.
  const changed = (key: keyof IncomeForm) =>
    !sameMoney(form[key], baseline[key]) ||
    (attempted.includes(key) && !!draft && !sameMoney(form[key], draft[key]));
  const dirty = !sameForm(form, baseline) || attempted.some(changed);
  const retryBlocked = recovery === "pending" || recovery === "failed";

  // Never keep edits or a pending save from another month on this leaf.
  if (identity !== month.id) {
    setIdentity(month.id);
    setForm(EMPTY_FORM);
    setBaseline(EMPTY_FORM);
    setSaving(false);
    setError(null);
    setNotice(null);
    setRecovery("idle");
    setRecoveryError(null);
    setAttempted([]);
    operation.current += 1;
  }

  useEffect(() => {
    context.setPending?.("income", saving || retryBlocked);
    return () => context.setPending?.("income", false);
  }, [context.setPending, saving, retryBlocked]);
  useEffect(() => setDirty("income", dirty), [dirty, setDirty]);
  useEffect(
    () => () => {
      operation.current += 1;
      setDirty("income", false);
    },
    [setDirty],
  );

  const needsConfirmation =
    incomes?.some((row) => row.actual_fact_origin === "clone_template_v1") ?? false;
  useEffect(() => {
    if (dirty || !draft) return;
    setForm(draft);
    setBaseline(draft);
  }, [dirty, draft]);

  const salaryRows = incomes?.filter((row) => row.income_type === "salary") ?? [];
  const bonusRows = incomes?.filter((row) => row.income_type === "bonus") ?? [];
  const cashbackRows = incomes?.filter((row) => row.income_type === "cashback") ?? [];
  const bonusTotal = bonusRows.length > 1 && (
    <PaymentTotal label="Премии на руки" rows={bonusRows} />
  );
  const cashbackTotal = cashbackRows.length > 1 && (
    <PaymentTotal label="Кэшбэк" rows={cashbackRows} />
  );
  const grossKnown =
    salaryRows.length > 0 &&
    salaryRows.every(
      (row) =>
        row.actual_fact_origin !== "clone_template_v1" &&
        row.gross_amount !== null &&
        (row.actual_fact_origin === "saved_actual_v1" || !isZeroMoney(row.gross_amount.amount)),
    );
  const summary = summaryQuery.isSuccess && grossKnown ? summaryQuery.data : null;
  const calcTax = summary ? moneyAmount(summary.salary_tax.tax) : "";
  const calcNet = summary ? moneyAmount(summary.salary_tax.calculated_net) : "";
  const calcTaxParts = summary
    ? ((summary.salary_tax as SalaryTaxSummary & { parts?: SalaryTaxRatePart[] }).parts ?? [])
    : [];

  const loading = incomesQuery.isPending || summaryQuery.isPending;
  const loadFailed = incomesQuery.isError || summaryQuery.isError;
  const loadError = incomesQuery.isError ? incomesQuery.error : summaryQuery.error;

  function patch(key: keyof IncomeForm, value: string) {
    setForm((previous) => ({ ...previous, [key]: value }));
    setNotice(null);
  }

  async function save(event: FormEvent | null, bank?: SberNetChange) {
    event?.preventDefault();
    if (readOnly || saving || retryBlocked || month.status !== "draft") return;
    if (bank ? dirty : !dirty && !needsConfirmation) return;
    const token = ++operation.current;
    setSaving(true);
    setError(null);
    setNotice(null);
    setRecovery("idle");
    setRecoveryError(null);
    const monthId = month.id;
    let writesStarted = false;
    const sent = new Set(attempted);
    try {
      for (const [label, value] of [
        ["Зарплата до вычета налогов", form.salaryGross],
        ["Фактическая зарплата после налогов", form.salaryActualNet],
        ["Премия", form.bonus],
        ["Дополнительный доход", form.sideIncome],
        ["Кэшбэк", form.cashback],
      ] as const) {
        if (value.trim() !== "" && normalizeMoneyInput(value) == null) {
          throw new Error(`Некорректная сумма: ${label}`);
        }
      }

      const loaded = incomes ?? [];
      const salary = findIncome(loaded, "salary");
      // A refetch can change loaded rows while edits keep the original baseline.
      // Only edited lines belong to this save. Templates have a separate confirmation.
      const saveSalary = changed("salaryGross") || changed("salaryActualNet");
      const editedLines = SIMPLE_LINES.filter(({ key }) => changed(key));
      if (
        (bonusRows.length > 1 && changed("bonus")) ||
        (cashbackRows.length > 1 && changed("cashback"))
      ) {
        throw new Error("Появилось несколько выплат. Отмени правку суммы и проверь разбивку.");
      }

      if (saveSalary && !isBlankMoney(form.salaryGross) && salary?.gross_amount === null) {
        throw new Error("Укажи начисление и удержание вместе в сверке расчётного листка.");
      }
      if (
        saveSalary &&
        isBlankMoney(form.salaryGross) &&
        !isZeroMoney(form.salaryActualNet) &&
        salary?.gross_amount &&
        salary.actual_fact_origin !== "clone_template_v1"
      ) {
        throw new Error("Уже есть начисление. Проверь его перед изменением зарплаты.");
      }
      if (bank) {
        // An imported file or a manual amount may have changed while the panel was open.
        const [credits, current] = await Promise.all([
          listSberCredits(monthId),
          listIncomes(monthId),
        ]);
        if (operation.current !== token) return;
        if (
          JSON.stringify(credits) !== JSON.stringify(bank.credits) ||
          JSON.stringify(current) !== JSON.stringify(loaded)
        ) {
          queryClient.setQueryData(["sber-income", monthId], credits);
          queryClient.setQueryData(["month-income", monthId], current);
          throw new Error("Выписка или доходы изменились. Проверь суммы заново.");
        }
      }
      writesStarted = true;
      if (bank) {
        // A bank credit supplies only net, and cannot confirm unrelated templates.
        await updateIncome(bank.entry.id, { net_amount: { amount: bank.net, currency: "RUB" } });
      } else if (!dirty && needsConfirmation) {
        for (const row of loaded.filter((row) => row.actual_fact_origin === "clone_template_v1")) {
          await updateIncome(row.id, {
            gross_amount: row.gross_amount ?? undefined,
            tax_amount: row.tax_amount ?? undefined,
            net_amount: row.net_amount,
          });
          if (operation.current !== token) return;
        }
      } else {
        if (saveSalary) {
          sent.add("salaryGross");
          sent.add("salaryActualNet");
          await upsertSalaryLine(monthId, {
            gross: form.salaryGross,
            actualNet: form.salaryActualNet,
            existing: salary,
          });
        }
        for (const line of editedLines) {
          sent.add(line.key);
          await upsertSimpleIncomeLine(monthId, {
            type: line.type,
            name: line.name,
            amount: form[line.key],
            existing: findIncome(loaded, line.type),
          });
        }
      }
      // The month switched while the writes were in flight: they belong to the
      // original period, so never confirm them against the newly selected month.
      if (operation.current !== token) return;

      const [freshMonth, freshIncomes, freshSummary] = await Promise.all([
        refresh(),
        listIncomes(monthId),
        getMonthSummary(monthId, undefined, false),
      ]);
      if (operation.current !== token) return;
      if (freshMonth.id !== monthId) {
        throw new Error("Сохранение не подтверждено: выбран другой месяц.");
      }
      if (freshMonth.status !== "draft") {
        throw new Error("Месяц закрыт во время сохранения. Данные не подтверждены.");
      }
      if (bank) {
        const fresh = freshIncomes.find((row) => row.id === bank.entry.id);
        if (
          !fresh ||
          fresh.reporting_month_id !== monthId ||
          fresh.income_type !== bank.entry.income_type ||
          !sameMoney(fresh.net_amount.amount, bank.net) ||
          !sameMoney(moneyAmount(fresh.gross_amount), moneyAmount(bank.entry.gross_amount)) ||
          !sameMoney(moneyAmount(fresh.tax_amount), moneyAmount(bank.entry.tax_amount))
        ) {
          throw new Error("Не удалось подтвердить сумму на руки после сохранения.");
        }
      }
      if (
        !bank &&
        !dirty &&
        needsConfirmation &&
        loaded.some((row) => {
          const fresh = freshIncomes.find((item) => item.id === row.id);
          return (
            !fresh ||
            ["gross_amount", "tax_amount", "net_amount"].some(
              (key) =>
                moneyAmount(fresh[key as "gross_amount"]) !==
                moneyAmount(row[key as "gross_amount"]),
            ) ||
            (row.actual_fact_origin === "clone_template_v1" &&
              fresh.actual_fact_origin !== "saved_actual_v1")
          );
        })
      )
        throw new Error("Подтверждение не подтверждено повторной загрузкой.");
      const confirmed = formFromIncomes(freshIncomes);
      if (
        dirty &&
        ((saveSalary && !matchesSavedSalary(form, salary, findIncome(freshIncomes, "salary"))) ||
          editedLines.some(
            ({ key }) => !sameMoney(confirmed[key], isBlankMoney(form[key]) ? "" : form[key]),
          ))
      ) {
        throw new Error("Сохранение не подтверждено повторной загрузкой данных.");
      }

      queryClient.setQueryData(["month-income", monthId], freshIncomes);
      queryClient.setQueryData(["month-income-summary", monthId], freshSummary);
      void queryClient.invalidateQueries({ queryKey: ["payroll", monthId] });
      setForm(confirmed);
      setBaseline(confirmed);
      setAttempted([]);
      setNotice(
        freshIncomes.some((row) => row.actual_fact_origin === "clone_template_v1")
          ? "Изменения сохранены. Остались неподтверждённые доходы."
          : "Доходы сохранены и подтверждены.",
      );
    } catch (cause) {
      if (operation.current !== token) return;
      setError(formatApiError(cause));
      setSaving(false);
      // A write may have committed before this failure (partial or timed-out
      // create): re-read this month's canonical rows so the retry updates the
      // persisted identity instead of replaying a create with pre-write IDs.
      if (writesStarted) {
        setAttempted([...sent]);
        setRecovery("pending");
        await reconcileAfterFailure(token, monthId);
      }
    } finally {
      if (operation.current === token) setSaving(false);
    }
  }

  async function reconcileAfterFailure(token: number, monthId: number): Promise<void> {
    try {
      const freshIncomes = await listIncomes(monthId);
      if (operation.current !== token) return;
      queryClient.setQueryData(["month-income", monthId], freshIncomes);
      setRecoveryError(null);
      setRecovery("confirmed");
      try {
        const freshSummary = await getMonthSummary(monthId, undefined, false);
        if (operation.current === token) {
          queryClient.setQueryData(["month-income-summary", monthId], freshSummary);
        }
      } catch {
        // A stale tax readout never gates retry: it cannot duplicate a row.
      }
    } catch (cause) {
      if (operation.current !== token) return;
      setRecoveryError(formatApiError(cause));
      setRecovery("failed");
    }
  }

  async function retryRecovery(): Promise<void> {
    if (readOnly || saving || recovery !== "failed") return;
    const token = operation.current;
    setRecovery("pending");
    await reconcileAfterFailure(token, month.id);
  }

  return (
    <section aria-label="Зарплата и прочее" className={styles.panel}>
      {!context.workspace && <h2>Зарплата и прочее</h2>}
      {loading ? <p role="status">Загружаем доходы месяца…</p> : null}
      {loadFailed ? (
        <div className={styles.warning} role="alert">
          <p>Не удалось загрузить данные: {formatApiError(loadError)}</p>
          <Button
            variant="secondary"
            onClick={() => {
              void incomesQuery.refetch();
              void summaryQuery.refetch();
            }}
            type="button"
          >
            Повторить загрузку
          </Button>
        </div>
      ) : null}
      {incomes && !loading && !loadFailed && (
        <SberIncomePanel
          key={month.id}
          monthId={month.id}
          incomes={incomes}
          readOnly={readOnly || month.status !== "draft"}
          disabled={dirty || saving || retryBlocked || incomesQuery.isFetching}
          onApply={(change) => void save(null, change)}
        />
      )}
      {!loading &&
        !loadFailed &&
        incomes
          ?.filter((row) => row.gross_amount === null)
          .map((row) =>
            readOnly ? (
              <p key={row.id}>
                {row.name} · {formatMoney(row.net_amount.amount)} на руки. Начисление и удержание
                неизвестны.
              </p>
            ) : (
              <IncomeSlip
                key={JSON.stringify([
                  month.id,
                  row.id,
                  row.income_type,
                  row.received_at,
                  row.name,
                  row.net_amount.amount,
                ])}
                row={row}
                context={context}
                disabled={dirty || saving || retryBlocked || incomesQuery.isFetching}
              />
            ),
          )}
      {!loading && !loadFailed ? (
        readOnly ? (
          <>
            <section className={styles.incomeTiles} aria-label="Расчёт зарплаты">
              <DataValue label="Зарплата до налога" value={formatMoney(form.salaryGross)} />
              <DataValue
                label={
                  calcTaxParts.length
                    ? `Расчётный налог (${[...new Set(calcTaxParts.map((part) => formatRateBps(part.rate_bps)))].join(" + ")})`
                    : "Расчётный налог"
                }
                value={formatMoney(calcTax)}
              />
              <DataValue label="На руки" value={formatMoney(form.salaryActualNet)} />
            </section>
            {salaryRows.length > 0 && <MonthSalaryTax monthId={month.id} view="editor" />}
            {SIMPLE_LINES.map((line) => {
              const group =
                line.key === "bonus" ? bonusTotal : line.key === "cashback" && cashbackTotal;
              return group ? (
                <div key={line.key}>{group}</div>
              ) : (
                !isZeroMoney(form[line.key]) && (
                  <DataValue key={line.key} label={line.name} value={formatMoney(form[line.key])} />
                )
              );
            })}
            <details>
              <summary>О расчёте</summary>
              <p>
                По расчёту за месяц на руки — {formatMoney(calcNet)}. «На руки» — сохранённая
                фактическая выплата. Кэшбэк не входит в пассивный доход.
              </p>
            </details>
          </>
        ) : (
          <form onSubmit={(event) => void save(event)}>
            {needsConfirmation && !readOnly ? (
              <p>Перенесено из другого месяца — подтверди или измени.</p>
            ) : null}
            <div className="editor-grid">
              <Field htmlFor="salary-gross" label="Зарплата до вычета налогов">
                <MonthMoneyInput
                  disabled={readOnly || saving || salaryRows.some((r) => r.gross_amount === null)}
                  id="salary-gross"
                  inputMode="decimal"
                  onChange={(value) => patch("salaryGross", value)}
                  placeholder="0.00"
                  value={form.salaryGross}
                />
              </Field>
              <section className="summary-grid" aria-label="Расчёт зарплаты">
                <DataValue
                  label={
                    calcTaxParts.length
                      ? `Расчётный налог (${[...new Set(calcTaxParts.map((part) => formatRateBps(part.rate_bps)))].join(" + ")})`
                      : "Расчётный налог"
                  }
                  value={calcTax ? formatMoney(calcTax) : "—"}
                  muted
                />
                <DataValue
                  label="После расчётного налога"
                  value={calcNet ? formatMoney(calcNet) : "—"}
                  muted
                />
              </section>
              <Field htmlFor="salary-actual-net" label="Фактическая зарплата после налогов">
                <MonthMoneyInput
                  disabled={readOnly || saving}
                  id="salary-actual-net"
                  inputMode="decimal"
                  onChange={(value) => patch("salaryActualNet", value)}
                  placeholder="0.00"
                  value={form.salaryActualNet}
                />
              </Field>
            </div>
            {isBlankMoney(form.salaryGross) && !isZeroMoney(form.salaryActualNet) && (
              <p>
                Сумма на руки учитывается в доходах. Начисление и налог останутся неизвестными до
                сверки расчётного листка.
              </p>
            )}
            {!dirty && !saving && salaryRows.length > 0 && (
              <MonthSalaryTax monthId={month.id} view="editor" />
            )}
            <details open={!context.workspace || bonusRows.length > 1 || cashbackRows.length > 1}>
              <summary>Добавить другой доход</summary>
              <div className={`editor-grid ${styles.paymentGrid}`}>
                {bonusTotal}
                {cashbackTotal}
                {!bonusTotal && (
                  <Field htmlFor="bonus" label="Премия">
                    <MonthMoneyInput
                      disabled={readOnly || saving}
                      id="bonus"
                      inputMode="decimal"
                      onChange={(value) => patch("bonus", value)}
                      placeholder="0.00"
                      value={form.bonus}
                    />
                  </Field>
                )}
                <Field htmlFor="side" label="Дополнительный доход">
                  <MonthMoneyInput
                    disabled={readOnly || saving}
                    id="side"
                    inputMode="decimal"
                    onChange={(value) => patch("sideIncome", value)}
                    placeholder="0.00"
                    value={form.sideIncome}
                  />
                </Field>
                {!cashbackTotal && (
                  <Field htmlFor="cashback" label="Кэшбэк (не пассивный доход)">
                    <MonthMoneyInput
                      disabled={readOnly || saving}
                      id="cashback"
                      inputMode="decimal"
                      onChange={(value) => patch("cashback", value)}
                      placeholder="0.00"
                      value={form.cashback}
                    />
                  </Field>
                )}
              </div>
              {(["bonus", "cashback"] as const).map(
                (key) =>
                  (key === "bonus" ? bonusTotal : cashbackTotal) &&
                  changed(key) && (
                    <p key={key}>
                      {key === "bonus" ? "Премия" : "Кэшбэк"} — появилась ещё одна выплата. Твоя
                      правка суммы {form[key] || " (удаление)"} не сохранена.{" "}
                      <Button
                        type="button"
                        disabled={saving}
                        onClick={() => {
                          setAttempted((keys) => keys.filter((item) => item !== key));
                          patch(key, baseline[key]);
                          setError(null);
                        }}
                      >
                        Отменить правку
                      </Button>
                    </p>
                  ),
              )}
            </details>
            <details className="field-details">
              <summary>О расчёте</summary>
              <p>
                Кэшбэк учитывается отдельно и не входит в пассивный доход. Расчётные значения
                обновляются после ручного сохранения.
              </p>
            </details>
            <MonthSaveBar
              changed={
                Object.keys(form).filter(
                  (key) => form[key as keyof IncomeForm] !== baseline[key as keyof IncomeForm],
                ).length
              }
            >
              {!readOnly && (dirty || saving || needsConfirmation) ? (
                <Button disabled={saving || retryBlocked} type="submit" variant="primary">
                  {saving
                    ? "Сохраняем…"
                    : !dirty && needsConfirmation
                      ? "Подтвердить без изменений"
                      : context.workspace
                        ? "Сохранить"
                        : "Сохранить доходы"}
                </Button>
              ) : null}
            </MonthSaveBar>
          </form>
        )
      ) : null}
      {error ? (
        <p className={styles.warning} role="alert">
          {error}
        </p>
      ) : null}
      {recovery === "pending" ? (
        <p role="status">Часть изменений могла сохраниться. Перечитываем данные месяца…</p>
      ) : null}
      {recovery === "confirmed" ? (
        <p role="status">
          Данные месяца перечитаны после сбоя. Проверь значения и сохрани ещё раз.
        </p>
      ) : null}
      {recovery === "failed" ? (
        <div className={styles.warning} role="alert">
          <p>
            Не удалось перечитать данные месяца: {recoveryError ?? "неизвестная ошибка"}. Сохранение
            заблокировано, чтобы не создать дубликат дохода.
          </p>
          <Button variant="secondary" onClick={() => void retryRecovery()} type="button">
            Перечитать данные
          </Button>
        </div>
      ) : null}
      {notice ? <p role="status">{context.workspace ? "Сохранено" : notice}</p> : null}
    </section>
  );
}
