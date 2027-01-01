import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { apiRequest } from "../api/client";
import { listIncomes } from "../api/incomes";
import type { IncomeEntry } from "../api/types";
import { Button } from "../components/ui";
import { formatDate, formatMoney } from "../lib/format";
import { fromKopecks, normalizeMoneyInput, rub, toKopecks } from "../lib/money";
import { MonthMoneyInput } from "./MonthMoneyInput";
import type { MonthEditorContext } from "./UiV2MonthEditorPage";

export function IncomeSlip({
  row,
  context,
  disabled,
}: {
  row: IncomeEntry;
  context: MonthEditorContext;
  disabled: boolean;
}) {
  const [gross, setGross] = useState("");
  const [tax, setTax] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const lock = useRef(false);
  const client = useQueryClient();
  const { setDirty, setPending, month, readOnly } = context;
  const key = "payslip-" + row.id;
  const dirty = !!(gross || tax);
  useEffect(() => {
    setDirty(key, dirty);
    return () => setDirty(key, false);
  }, [key, setDirty, dirty]);
  useEffect(() => {
    setPending?.(key, busy);
    return () => setPending?.(key, false);
  }, [setPending, key, busy]);
  const difference =
    normalizeMoneyInput(gross) && normalizeMoneyInput(tax)
      ? toKopecks(gross) - toKopecks(tax) - toKopecks(row.net_amount.amount)
      : null;
  async function confirm() {
    if (lock.current || disabled || readOnly || difference !== 0n || month.status !== "draft")
      return;
    lock.current = true;
    setBusy(true);
    setError("");
    try {
      const body = {
        reporting_month_id: month.id,
        expected_net: row.net_amount,
        expected_name: row.name,
        expected_received_at: row.received_at,
        income_type: row.income_type,
        gross_amount: rub(gross),
        tax_amount: rub(tax),
      };
      try {
        await apiRequest<IncomeEntry>("/api/incomes/" + row.id + "/payslip", {
          method: "POST",
          body,
        });
      } catch {
        // The server may have committed before the response disappeared. Never replay.
      }
      const fresh = await listIncomes(month.id);
      const entry = fresh.find((r) => r.id === row.id && r.reporting_month_id === month.id);
      if (
        !entry ||
        entry.name !== row.name ||
        entry.received_at !== row.received_at ||
        entry.income_type !== row.income_type ||
        entry.net_amount.amount !== row.net_amount.amount ||
        entry.gross_amount?.amount !== body.gross_amount.amount ||
        entry.tax_amount?.amount !== body.tax_amount.amount
      ) {
        setError("Подтвердить запись не удалось. Проверь исходную выплату и перечитай доходы.");
        return;
      }
      await Promise.all([
        context.refresh(),
        client.invalidateQueries({ queryKey: ["month-income-summary", month.id] }),
        client.invalidateQueries({ queryKey: ["payroll", month.id] }),
      ]);
      client.setQueryData(["month-income", month.id], fresh);
    } catch {
      setError("Не удалось перечитать доходы. Проверь результат до повторного ввода.");
    } finally {
      lock.current = false;
      setBusy(false);
    }
  }
  return (
    <details className="field-details">
      <summary>
        Сверить расчётный листок · {row.name} · {formatMoney(row.net_amount.amount)} ·{" "}
        {formatDate(row.received_at, { empty: "без даты" })}
      </summary>
      <p>Выплата уже учтена. Укажи начисление и удержание из документа для этой суммы на руки.</p>
      <fieldset disabled={busy || disabled} className="editor-grid">
        <label htmlFor={key + "-gross"}>
          Начислено по листку
          <MonthMoneyInput
            id={key + "-gross"}
            disabled={busy || disabled}
            value={gross}
            onChange={setGross}
            inputMode="decimal"
          />
        </label>
        <label htmlFor={key + "-tax"}>
          Удержано по листку
          <MonthMoneyInput
            id={key + "-tax"}
            disabled={busy || disabled}
            value={tax}
            onChange={setTax}
            inputMode="decimal"
          />
        </label>
        {difference !== null && (
          <p role="status">
            {difference === 0n
              ? "Суммы совпали"
              : "Разница с выплатой " + formatMoney(fromKopecks(difference))}
          </p>
        )}
        <Button
          type="button"
          variant="secondary"
          disabled={busy || disabled || difference !== 0n || toKopecks(tax) < 0n}
          onClick={() => void confirm()}
        >
          Привязать к выплате
        </Button>
      </fieldset>
      {error && <p role="alert">{error}</p>}
    </details>
  );
}
