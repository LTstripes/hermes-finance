import { createIncome, deleteIncome, replaceSalaryIncome, updateIncome } from "../api/incomes";
import type { IncomeCreate, IncomeEntry, IncomeType, MoneyValue } from "../api/types";
import { isBlankMoney, normalizeMoneyInput, rub, sumMoneyAmounts } from "../lib/money";

export function findIncome(entries: IncomeEntry[], type: IncomeType): IncomeEntry | undefined {
  const matches = entries.filter((entry) => entry.income_type === type);
  if (matches.length === 0) return undefined;
  if (type !== "salary" || matches.length === 1) return matches[0];

  const first = matches[0];
  return {
    ...first,
    name: "Зарплата",
    gross_amount: matches.some((e) => e.gross_amount === null)
      ? null
      : {
          amount: sumMoneyAmounts(matches.map((entry) => entry.gross_amount?.amount ?? "")),
          currency: "RUB",
        },
    tax_amount: matches.some((e) => e.tax_amount === null)
      ? null
      : {
          amount: sumMoneyAmounts(matches.map((entry) => entry.tax_amount?.amount ?? "")),
          currency: "RUB",
        },
    net_amount: {
      amount: sumMoneyAmounts(matches.map((entry) => entry.net_amount.amount)),
      currency: "RUB",
    },
  };
}

type SimpleLine = {
  type: IncomeType;
  name: string;
  amount: string;
  existing?: IncomeEntry;
};

/** A new bonus records the receipt only. Payroll is a separate source. */
export async function upsertSimpleIncomeLine(monthId: number, line: SimpleLine): Promise<void> {
  const existing = line.existing;
  if (isBlankMoney(line.amount)) {
    if (existing) {
      await deleteIncome(existing.id);
    }
    return;
  }
  const money = rub(line.amount);
  const zero: MoneyValue = { amount: "0.00", currency: "RUB" };
  if (existing && line.type === "bonus" && existing.gross_amount === null) {
    await updateIncome(existing.id, { net_amount: money });
    return;
  }
  if (existing) {
    await updateIncome(existing.id, {
      name: line.name,
      income_type: line.type,
      gross_amount: money,
      tax_amount: zero,
      net_amount: money,
      include_in_passive_income: false,
    });
    return;
  }
  const payload: IncomeCreate = {
    reporting_month_id: monthId,
    income_type: line.type,
    name: line.name,
    gross_amount: line.type === "bonus" ? null : money,
    tax_amount: line.type === "bonus" ? null : zero,
    net_amount: money,
    is_recurring: false,
    include_in_cash_flow: true,
    include_in_passive_income: false,
  };
  await createIncome(payload);
}

type SalaryLine = {
  gross: string;
  actualNet: string;
  existing?: IncomeEntry;
};

export async function upsertSalaryLine(monthId: number, line: SalaryLine): Promise<void> {
  const zero: MoneyValue = { amount: "0.00", currency: "RUB" };
  if (isBlankMoney(line.gross) && isBlankMoney(line.actualNet)) {
    await replaceSalaryIncome(monthId, {
      gross_amount: zero,
      tax_amount: zero,
      net_amount: zero,
    });
    return;
  }

  if (
    isBlankMoney(line.gross) &&
    !isBlankMoney(line.actualNet) &&
    normalizeMoneyInput(line.actualNet) !== "0.00"
  ) {
    await replaceSalaryIncome(monthId, {
      gross_amount: null,
      tax_amount: null,
      net_amount: rub(line.actualNet),
    });
    return;
  }
  const gross = rub(isBlankMoney(line.gross) ? "0" : line.gross);
  const net = rub(isBlankMoney(line.actualNet) ? "0" : line.actualNet);
  await replaceSalaryIncome(monthId, {
    gross_amount: gross,
    // The estimate belongs to the previous read. It is never payroll evidence.
    tax_amount: line.existing?.tax_amount ?? zero,
    net_amount: net,
  });
}
