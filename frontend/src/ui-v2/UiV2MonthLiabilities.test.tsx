import { QueryClientProvider, type QueryClient } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, type Mock, vi } from "vitest";

import { listAccounts } from "../api/accounts";
import { ApiClientError } from "../api/client";
import { getDashboard } from "../api/dashboard";
import {
  createDebt,
  deleteDebt,
  linkDebtToAccount,
  listDebts,
  unlinkDebtFromAccount,
  updateDebt,
} from "../api/debts";
import { createProperty, deleteProperty, listProperties, updateProperty } from "../api/properties";
import { getMonthSummary } from "../api/summary";
import type { Account, DebtEntry, PropertySnapshot, ReportingMonth } from "../api/types";
import { createQueryClient } from "../queryClient";
import type { MonthEditorContext } from "./UiV2MonthEditorPage";
import { MONTH_LIABILITIES_SECTION_ID, UiV2MonthLiabilities } from "./UiV2MonthLiabilities";

vi.mock("../api/accounts", () => ({ listAccounts: vi.fn() }));
vi.mock("../api/dashboard", () => ({ getDashboard: vi.fn() }));
vi.mock("../api/debts", () => ({
  createDebt: vi.fn(),
  deleteDebt: vi.fn(),
  linkDebtToAccount: vi.fn(),
  listDebts: vi.fn(),
  unlinkDebtFromAccount: vi.fn(),
  updateDebt: vi.fn(),
}));
vi.mock("../api/properties", () => ({
  createProperty: vi.fn(),
  deleteProperty: vi.fn(),
  listProperties: vi.fn(),
  updateProperty: vi.fn(),
}));
vi.mock("../api/summary", () => ({ getMonthSummary: vi.fn() }));

const debt: DebtEntry = {
  id: 1,
  reporting_month_id: 7,
  debt_type: "credit_card",
  name: "Основная карта",
  current_balance: { amount: "123456.00", currency: "RUB" },
  include_in_liquid_capital: true,
  linked_account_id: null,
  annual_rate: "19.90",
  next_due_date: "2030-06-20",
  contract_end_date: null,
  notes: null,
};

const property: PropertySnapshot = {
  id: 2,
  reporting_month_id: 7,
  name: "Синтетическая квартира",
  estimated_value: { amount: "7000000.00", currency: "RUB" },
  mortgage_balance: { amount: "3000000.00", currency: "RUB" },
  monthly_payment: { amount: "50000.00", currency: "RUB" },
  mortgage_annual_rate: null,
  notes: null,
};

const account: Account = {
  id: 11,
  name: "Синтетический депозит",
  account_type: "deposit",
  status: "active",
  external_code: null,
  include_in_capital: true,
  include_in_returns: true,
  notes: null,
};

const alternateAccount: Account = { ...account, id: 12, name: "Синтетические наличные" };
const savingsAccount: Account = {
  ...account,
  id: 13,
  name: "Синтетический накопительный счёт",
  account_type: "savings",
};
const brokerageAccount: Account = {
  ...account,
  id: 14,
  name: "Синтетический брокерский счёт",
  account_type: "brokerage",
};
const iisAccount: Account = { ...account, id: 15, name: "Синтетический ИИС", account_type: "iis" };
const excludedSavingsAccount: Account = {
  ...savingsAccount,
  id: 16,
  name: "Синтетический исключённый счёт",
  include_in_capital: false,
};

let debtsByMonth = new Map<number, DebtEntry[]>();
let propertiesByMonth = new Map<number, PropertySnapshot[]>();
let nextDebtId = 100;
let nextPropertyId = 200;
let client: QueryClient;
let setDirty: Mock<(section: string, dirty: boolean) => void>;

async function rowAction(
  user: ReturnType<typeof userEvent.setup>,
  scope: Pick<typeof screen, "getAllByRole">,
  name: string,
  index = 0,
) {
  await user.click(scope.getAllByRole("button", { name: /Действия/ })[index]);
  return screen.getByRole("menuitem", { name });
}
function findDebt(id: number): DebtEntry {
  for (const rows of debtsByMonth.values()) {
    const row = rows.find((candidate) => candidate.id === id);
    if (row !== undefined) return row;
  }
  throw new Error(`debt ${id} is not in the store`);
}

function findProperty(id: number): PropertySnapshot {
  for (const rows of propertiesByMonth.values()) {
    const row = rows.find((candidate) => candidate.id === id);
    if (row !== undefined) return row;
  }
  throw new Error(`property ${id} is not in the store`);
}

function monthRef(id: number) {
  return {
    id,
    year: 2030,
    month: 4,
    status: "draft",
    snapshot_date: "2030-04-30",
    source: "manual",
  };
}

function leaf(monthId: number, readOnly: boolean, incompleteDraft = false) {
  const month: ReportingMonth = {
    ...monthRef(monthId),
    status: readOnly ? "closed" : "draft",
  };
  const context: MonthEditorContext = {
    month,
    readOnly,
    refresh: async () => month,
    setDirty,
    returnToClose: null,
    incompleteDraft,
  };
  return (
    <QueryClientProvider client={client}>
      <UiV2MonthLiabilities context={context} />
    </QueryClientProvider>
  );
}

function renderLeaf(monthId = 7, readOnly = false) {
  client = createQueryClient();
  return render(leaf(monthId, readOnly));
}

async function debtSection(): Promise<HTMLElement> {
  const section = await screen.findByRole("region", { name: "Долги месяца" });
  section.querySelectorAll("details").forEach((details) => {
    details.open = true;
  });
  return section;
}

async function propertySection(): Promise<HTMLElement> {
  const section = await screen.findByRole("region", { name: "Недвижимость месяца" });
  section.querySelectorAll("details").forEach((details) => {
    details.open = true;
  });
  return section;
}

async function tables(): Promise<HTMLElement[]> {
  const result = await screen.findAllByRole("table");
  document.querySelectorAll("details").forEach((details) => {
    details.open = true;
  });
  return result;
}

/** Value of a `label: <strong>…</strong>` totals line inside the given section. */
function labelledValue(container: HTMLElement, label: string): HTMLElement | null {
  const line = Array.from(container.querySelectorAll("span")).find((element) =>
    element.textContent?.trimStart().startsWith(label),
  );
  return line?.querySelector("strong") ?? null;
}

describe("UiV2MonthLiabilities leaf (#564)", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    debtsByMonth = new Map([
      [7, [{ ...debt }]],
      [8, []],
    ]);
    propertiesByMonth = new Map([
      [7, [{ ...property }]],
      [8, []],
    ]);
    nextDebtId = 100;
    nextPropertyId = 200;
    setDirty = vi.fn();

    vi.mocked(listAccounts).mockResolvedValue([
      account,
      alternateAccount,
      savingsAccount,
      brokerageAccount,
      iisAccount,
      excludedSavingsAccount,
    ]);
    vi.mocked(listDebts).mockImplementation(async (monthId) =>
      (debtsByMonth.get(monthId) ?? []).map((row) => ({ ...row })),
    );
    vi.mocked(listProperties).mockImplementation(async (monthId) =>
      (propertiesByMonth.get(monthId) ?? []).map((row) => ({ ...row })),
    );
    vi.mocked(getDashboard).mockImplementation(
      async (monthId) => ({ month: monthRef(monthId), mortgage: null }) as never,
    );
    vi.mocked(getMonthSummary).mockImplementation(
      async (monthId) => ({ month: monthRef(monthId), coverage: { coverage_pct: null } }) as never,
    );

    vi.mocked(createDebt).mockImplementation(async (payload) => {
      const monthId = payload.reporting_month_id;
      const row: DebtEntry = {
        id: nextDebtId++,
        reporting_month_id: monthId,
        debt_type: payload.debt_type,
        name: payload.name,
        current_balance: payload.current_balance,
        include_in_liquid_capital: payload.include_in_liquid_capital ?? true,
        linked_account_id: null,
        annual_rate: payload.annual_rate ?? null,
        next_due_date: payload.next_due_date ?? null,
        contract_end_date: payload.contract_end_date ?? null,
        notes: null,
      };
      debtsByMonth.set(monthId, [...(debtsByMonth.get(monthId) ?? []), row]);
      return row;
    });
    vi.mocked(updateDebt).mockImplementation(async (id, payload) => {
      const row = findDebt(id);
      Object.assign(row, payload);
      return { ...row };
    });
    vi.mocked(deleteDebt).mockImplementation(async (id) => {
      for (const [monthId, rows] of debtsByMonth) {
        debtsByMonth.set(
          monthId,
          rows.filter((row) => row.id !== id),
        );
      }
    });
    vi.mocked(linkDebtToAccount).mockImplementation(async (id, accountId) => {
      const row = findDebt(id);
      row.linked_account_id = accountId;
      return { ...row };
    });
    vi.mocked(unlinkDebtFromAccount).mockImplementation(async (id) => {
      findDebt(id).linked_account_id = null;
    });

    vi.mocked(createProperty).mockImplementation(async (payload) => {
      const monthId = payload.reporting_month_id;
      const row: PropertySnapshot = {
        id: nextPropertyId++,
        reporting_month_id: monthId,
        name: payload.name,
        estimated_value: payload.estimated_value,
        mortgage_balance: payload.mortgage_balance,
        monthly_payment: payload.monthly_payment,
        mortgage_annual_rate: payload.mortgage_annual_rate ?? null,
        notes: null,
      };
      propertiesByMonth.set(monthId, [...(propertiesByMonth.get(monthId) ?? []), row]);
      return row;
    });
    vi.mocked(updateProperty).mockImplementation(async (id, payload) => {
      const row = findProperty(id);
      Object.assign(row, payload);
      return { ...row };
    });
    vi.mocked(deleteProperty).mockImplementation(async (id) => {
      for (const [monthId, rows] of propertiesByMonth) {
        propertiesByMonth.set(
          monthId,
          rows.filter((row) => row.id !== id),
        );
      }
    });
  });

  it("keeps additions collapsed and starts a new debt with an empty name", async () => {
    renderLeaf();
    const section = await screen.findByRole("region", { name: "Долги месяца" });
    const details = section.querySelector("details");
    expect(details).not.toHaveAttribute("open");
    await userEvent.click(within(section).getByText("+ Добавить долг", { exact: true }));
    expect(details).toHaveAttribute("open");
    expect(within(section).getByLabelText("Название долга")).toHaveValue("");
    expect(createDebt).not.toHaveBeenCalled();
  });

  it("renders exact money, provenance labels, and month totals", async () => {
    renderLeaf();
    const [debtTable, propertyTable] = await tables();
    const month = await debtSection();

    expect(listDebts).toHaveBeenCalledWith(7, expect.anything());
    expect(listProperties).toHaveBeenCalledWith(7, expect.anything());

    expect(debtTable).toHaveTextContent(/123\s*456\s*₽/);
    expect(debtTable).toHaveTextContent("В капитале");
    expect(debtTable).toHaveTextContent(/19,90%/);
    expect(debtTable).toHaveTextContent(/20\.06\.2030/);
    expect(debtTable).not.toHaveTextContent("Связан со счётом");

    expect(month).toHaveTextContent("Долг по кредитным картам:");
    expect(month).not.toHaveTextContent("Долгов нет.");

    expect(propertyTable).toHaveTextContent(/7\s*000\s*000\s*₽/);
    expect(propertyTable).not.toHaveTextContent("не указано");
    expect(propertyTable).not.toHaveTextContent(/0,00%/);
    const propertyBlock = await propertySection();
    expect(propertyBlock).toHaveTextContent(/7\s*000\s*000\s*₽/);
    expect(propertyBlock).not.toHaveTextContent("Объектов нет.");
  });

  it("formats both coverage metrics as Russian percentages in the closed view", async () => {
    vi.mocked(getDashboard).mockResolvedValue({
      month: monthRef(7),
      mortgage: { coverage_pct: "75.25", gap: { amount: "-1000.00", currency: "RUB" } },
      summary: { month: monthRef(7), coverage: { coverage_pct: "62.50" } },
    } as never);
    renderLeaf(7, true);
    const block = await propertySection();
    expect(labelledValue(block, "Покрытие ипотеки (ориентир):")).toHaveTextContent("75,3%");
    expect(labelledValue(block, "Покрытие обязательных расходов:")).toHaveTextContent("62,5%");
    expect(getMonthSummary).not.toHaveBeenCalled();
    expect(within(block).queryByRole("columnheader", { name: "Ставка" })).not.toBeInTheDocument();
  });

  it("keeps an explicitly unavailable percentage without consulting another snapshot", async () => {
    vi.mocked(getDashboard).mockResolvedValue({
      month: monthRef(7),
      mortgage: null,
      summary: { month: monthRef(7), coverage: { coverage_pct: null } },
    } as never);
    renderLeaf(7, true);
    const block = await propertySection();
    expect(labelledValue(block, "Покрытие обязательных расходов:")).toHaveTextContent("—");
    expect(getMonthSummary).not.toHaveBeenCalled();
  });

  it("falls back to the selected month if the embedded summary belongs elsewhere", async () => {
    vi.mocked(getDashboard).mockResolvedValue({
      month: monthRef(7),
      mortgage: null,
      summary: { month: monthRef(99), coverage: { coverage_pct: "99.00" } },
    } as never);
    vi.mocked(getMonthSummary).mockResolvedValue({
      month: monthRef(7),
      coverage: { coverage_pct: "38.00" },
    } as never);
    renderLeaf(7, true);
    const block = await propertySection();
    expect(labelledValue(block, "Покрытие обязательных расходов:")).toHaveTextContent("38");
    expect(getMonthSummary).toHaveBeenCalledTimes(1);
  });

  it("hides all coverage metrics until broker statements arrive and restores them afterwards", async () => {
    vi.mocked(getDashboard).mockResolvedValue({
      month: monthRef(7),
      mortgage: { coverage_pct: "75.25", gap: { amount: "1000.00", currency: "RUB" } },
    } as never);
    vi.mocked(getMonthSummary).mockResolvedValue({
      month: monthRef(7),
      coverage: { coverage_pct: "62.50" },
    } as never);
    client = createQueryClient();
    const view = render(leaf(7, false, true));
    const block = await propertySection();
    expect(block).toHaveTextContent("Покрытие появится после загрузки выписок");
    expect(block).not.toHaveTextContent(
      /Покрытие ипотеки|Недостаток покрытия|Покрытие обязательных расходов|75,3%|62,5%/,
    );
    view.rerender(leaf(7, false, false));
    await waitFor(() =>
      expect(labelledValue(block, "Покрытие ипотеки (ориентир):")).toHaveTextContent("75,3%"),
    );
    expect(labelledValue(block, "Покрытие обязательных расходов:")).toHaveTextContent("62,5%");
    view.rerender(leaf(7, true, true));
    expect(
      labelledValue(await propertySection(), "Покрытие ипотеки (ориентир):"),
    ).toHaveTextContent("75,3%");
  });

  it("keeps a missing dashboard and summary as dashes instead of zeros", async () => {
    vi.mocked(getDashboard).mockRejectedValue(
      new ApiClientError(422, {
        code: "unprocessable",
        message: "linked account has no included cash or deposit fact for reporting month",
        details: [],
      }),
    );
    vi.mocked(getMonthSummary).mockRejectedValue(new Error("summary unavailable"));
    renderLeaf();

    const propertyBlock = await propertySection();
    expect(labelledValue(propertyBlock, "Покрытие ипотеки (ориентир):")).toHaveTextContent("—");
    expect(labelledValue(propertyBlock, "Недостаток покрытия:")).toHaveTextContent("—");
    expect(labelledValue(propertyBlock, "Покрытие обязательных расходов:")).toHaveTextContent("—");
    expect(await screen.findByText(/Остаток связанного счёта не подтверждён/)).toBeInTheDocument();
    expect(await tables()).toHaveLength(2);
  });

  it("creates a debt with an exact payload and confirms it through a canonical readback", async () => {
    const user = userEvent.setup();
    renderLeaf();
    const month = await debtSection();

    await user.type(within(month).getByLabelText("Название долга"), "Synthetic new debt");
    await user.type(within(month).getByLabelText("Текущий баланс долга"), "100000.50");
    await user.click(within(month).getByRole("button", { name: "Добавить долг" }));

    await waitFor(() =>
      expect(createDebt).toHaveBeenCalledWith({
        reporting_month_id: 7,
        debt_type: "credit_card",
        name: "Synthetic new debt",
        current_balance: { amount: "100000.50", currency: "RUB" },
        include_in_liquid_capital: true,
        annual_rate: null,
        next_due_date: null,
        contract_end_date: null,
      }),
    );
    expect(listDebts).toHaveBeenCalledTimes(2);
    expect(await screen.findByText("Synthetic new debt")).toBeInTheDocument();
    expect(screen.queryByDisplayValue("100000.50")).toBeNull();
  });

  it("rejects an invalid debt rate before any write", async () => {
    const user = userEvent.setup();
    renderLeaf();
    const month = await debtSection();

    await user.type(within(month).getByLabelText("Название долга"), "Synthetic new debt");
    await user.type(within(month).getByLabelText("Текущий баланс долга"), "1000");
    await user.type(within(month).getByLabelText("Годовая ставка, % (пусто — неизвестно)"), "-1");
    await user.click(within(month).getByRole("button", { name: "Добавить долг" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Ставка — неотрицательное число, пусто — неизвестно",
    );
    expect(createDebt).not.toHaveBeenCalled();
    expect(listDebts).toHaveBeenCalledTimes(1);
  });

  it("edits a debt through an exact payload and the confirmed readback", async () => {
    const user = userEvent.setup();
    renderLeaf();
    const [debtTable] = await tables();

    await user.click(await rowAction(user, within(debtTable), "Изменить долг «Основная карта»"));
    // #650: stacked editor below the readonly row keeps saved totals visible.
    expect(
      await screen.findByText("Итоги ниже посчитаны по сохранённым данным", { exact: false }),
    ).toBeInTheDocument();
    const editor = screen.getByRole("form", { name: /Редактирование долга/ });
    expect(within(editor).getByLabelText("Название долга")).toBeInTheDocument();
    expect(within(editor).getByLabelText("Текущий баланс долга")).toBeInTheDocument();
    const balance = screen.getByDisplayValue("123456.00");
    await user.clear(balance);
    await user.type(balance, "100000.00");
    await user.click(within(editor).getByRole("button", { name: "Сохранить" }));

    await waitFor(() =>
      expect(updateDebt).toHaveBeenCalledWith(1, {
        debt_type: "credit_card",
        name: "Основная карта",
        current_balance: { amount: "100000.00", currency: "RUB" },
        include_in_liquid_capital: true,
        annual_rate: "19.90",
        next_due_date: "2030-06-20",
        contract_end_date: null,
      }),
    );
    expect(listDebts).toHaveBeenCalledTimes(2);
    const [debtTableAfter] = await tables();
    expect(debtTableAfter).toHaveTextContent(/100\s*000\s*₽/);
    expect(debtTableAfter).not.toHaveTextContent(/123\s*456\s*₽/);
    expect(screen.queryByRole("form", { name: /Редактирование долга/ })).toBeNull();
  });

  it("keeps a cleared name visible as a validation error without a write", async () => {
    const user = userEvent.setup();
    renderLeaf();
    const [debtTable] = await tables();

    await user.click(await rowAction(user, within(debtTable), "Изменить долг «Основная карта»"));
    await user.clear(screen.getByDisplayValue("Основная карта"));
    const editor = screen.getByRole("form", { name: /Редактирование долга/ });
    await user.click(within(editor).getByRole("button", { name: "Сохранить" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Имя и баланс долга обязательны");
    expect(updateDebt).not.toHaveBeenCalled();
    expect(screen.getByRole("form", { name: /Редактирование долга/ })).toBeInTheDocument();
  });

  it("shows a rejected save and allows the same edit to be submitted again", async () => {
    const user = userEvent.setup();
    vi.mocked(updateDebt).mockRejectedValueOnce(new Error("save failed"));
    renderLeaf();
    const [debtTable] = await tables();

    await user.click(await rowAction(user, within(debtTable), "Изменить долг «Основная карта»"));
    const balance = screen.getByDisplayValue("123456.00");
    await user.clear(balance);
    await user.type(balance, "100000.00");
    const editor = screen.getByRole("form", { name: /Редактирование долга/ });
    await user.click(within(editor).getByRole("button", { name: "Сохранить" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("save failed");
    expect(screen.getByRole("form", { name: /Редактирование долга/ })).toBeInTheDocument();
    expect(screen.getByDisplayValue("100000.00")).toBeInTheDocument();
    expect(screen.getByDisplayValue("100000.00")).toBeEnabled();

    await user.click(
      within(screen.getByRole("form", { name: /Редактирование долга/ })).getByRole("button", {
        name: "Сохранить",
      }),
    );
    await waitFor(() => expect(updateDebt).toHaveBeenCalledTimes(2));
    expect(screen.queryByRole("alert")).toBeNull();
    const [debtTableAfter] = await tables();
    expect(debtTableAfter).toHaveTextContent(/100\s*000\s*₽/);
  });

  it("sends a cleared debt rate as an explicit null", async () => {
    const user = userEvent.setup();
    renderLeaf();
    const [debtTable] = await tables();

    await user.click(await rowAction(user, within(debtTable), "Изменить долг «Основная карта»"));
    await user.clear(screen.getByDisplayValue("19.90"));
    const editor = screen.getByRole("form", { name: /Редактирование долга/ });
    await user.click(within(editor).getByRole("button", { name: "Сохранить" }));

    await waitFor(() =>
      expect(updateDebt).toHaveBeenCalledWith(1, expect.objectContaining({ annual_rate: null })),
    );
    const [debtTableAfter] = await tables();
    expect(debtTableAfter).not.toHaveTextContent("не указано");
    expect(debtTableAfter).not.toHaveTextContent(/19,90%/);
  });

  it("links a debt through the dedicated endpoint and confirms the readback", async () => {
    const user = userEvent.setup();
    renderLeaf();
    const [debtTable] = await tables();

    await user.click(await rowAction(user, within(debtTable), "Связать счёт"));
    await user.selectOptions(screen.getByLabelText("Счёт для связи с долгом"), "11");
    await user.click(screen.getByRole("button", { name: "Сохранить связь" }));

    await waitFor(() => expect(linkDebtToAccount).toHaveBeenCalledWith(1, 11));
    expect(listDebts).toHaveBeenCalledTimes(2);
    const [debtTableAfter] = await tables();
    expect(
      within(debtTableAfter).getByText(/Связан со счётом «Синтетический депозит»/),
    ).toBeInTheDocument();
    expect(await rowAction(user, within(debtTableAfter), "Изменить связь")).toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: "Отвязать" })).toBeInTheDocument();
  });

  it("offers only cash, deposit, and savings accounts that are included in capital", async () => {
    const user = userEvent.setup();
    renderLeaf();
    const [debtTable] = await tables();

    await user.click(await rowAction(user, within(debtTable), "Связать счёт"));
    const picker = screen.getByLabelText("Счёт для связи с долгом");

    expect(within(picker).getByRole("option", { name: /Синтетический депозит/ })).toBeEnabled();
    expect(within(picker).getByRole("option", { name: /Синтетические наличные/ })).toBeEnabled();
    expect(
      within(picker).getByRole("option", { name: /Синтетический накопительный счёт/ }),
    ).toBeEnabled();
    expect(within(picker).queryByRole("option", { name: /брокерский/i })).toBeNull();
    expect(within(picker).queryByRole("option", { name: /ИИС/i })).toBeNull();
    expect(within(picker).queryByRole("option", { name: /исключённый/i })).toBeNull();
  });

  it("disables linking and explains it when no eligible account exists", async () => {
    const user = userEvent.setup();
    vi.mocked(listAccounts).mockResolvedValue([
      brokerageAccount,
      iisAccount,
      excludedSavingsAccount,
    ]);
    renderLeaf();
    const [debtTable] = await tables();

    expect(await rowAction(user, within(debtTable), "Связать счёт")).toBeDisabled();
    expect(
      screen.getByText("Нет доступных счетов для связи", { exact: false }),
    ).toBeInTheDocument();
    expect(
      within(debtTable).queryByText("Связь доступна для кредитки", { exact: false }),
    ).toBeNull();
  });

  it("keeps an ineligible current relation visible but unavailable as a new choice", async () => {
    debtsByMonth.set(7, [{ ...debt, linked_account_id: brokerageAccount.id }]);
    const user = userEvent.setup();
    renderLeaf();
    const [debtTable] = await tables();

    expect(
      within(debtTable).getByText(/Связан со счётом «Синтетический брокерский счёт»/),
    ).toBeInTheDocument();
    await user.click(await rowAction(user, within(debtTable), "Изменить связь"));

    const picker = screen.getByLabelText("Счёт для связи с долгом");
    expect(within(picker).queryByRole("option", { name: /брокерский/i })).toBeNull();
    expect(within(picker).getByRole("option", { name: /Синтетический депозит/ })).toBeEnabled();
    expect(screen.getByText("Текущая связь сохранена", { exact: false })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Сохранить связь" })).toBeDisabled();
  });

  it("confirms unlink and updates the row only after the readback", async () => {
    debtsByMonth.set(7, [{ ...debt, linked_account_id: 11 }]);
    const user = userEvent.setup();
    renderLeaf();
    const [debtTable] = await tables();

    await user.click(await rowAction(user, within(debtTable), "Отвязать"));
    const dialog = screen.getByRole("alertdialog", { name: "Отвязать счёт?" });
    expect(dialog).toHaveTextContent("Синтетический депозит");
    await user.click(within(dialog).getByRole("button", { name: "Отвязать" }));

    await waitFor(() => expect(unlinkDebtFromAccount).toHaveBeenCalledWith(1));
    expect(listDebts).toHaveBeenCalledTimes(2);
    const [debtTableAfter] = await tables();
    expect(within(debtTableAfter).queryByText(/Связан со счётом/)).not.toBeInTheDocument();
    expect(await rowAction(user, within(debtTableAfter), "Связать счёт")).toBeInTheDocument();
  });

  it("confirms debt deletion and clears the row after the readback", async () => {
    const user = userEvent.setup();
    renderLeaf();
    const [debtTable] = await tables();

    await user.click(await rowAction(user, within(debtTable), "Удалить долг «Основная карта»"));
    const dialog = screen.getByRole("alertdialog", { name: "Удалить долг?" });
    expect(dialog).toHaveTextContent("Удалить долг «Основная карта»?");
    await user.click(within(dialog).getByRole("button", { name: "Удалить" }));

    await waitFor(() => expect(deleteDebt).toHaveBeenCalledWith(1));
    const month = await debtSection();
    expect(month).toHaveTextContent("Долгов нет.");
    expect(screen.queryByText("Основная карта")).toBeNull();
  });

  it("validates a property edit before any write", async () => {
    const user = userEvent.setup();
    renderLeaf();
    const [, propertyTable] = await tables();

    await user.click(
      await rowAction(user, within(propertyTable), "Изменить объект «Синтетическая квартира»"),
    );
    await user.clear(
      within(screen.getByRole("region", { name: "Изменение объекта недвижимости" })).getByLabelText(
        "Название объекта",
      ),
    );
    await user.click(within(propertyTable).getByRole("button", { name: "Готово" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Заполни название, стоимость, остаток ипотеки и платёж",
    );
    expect(updateProperty).not.toHaveBeenCalled();

    await user.type(
      within(screen.getByRole("region", { name: "Изменение объекта недвижимости" })).getByLabelText(
        "Название объекта",
      ),
      "Синтетическая квартира",
    );
    await user.type(
      within(screen.getByRole("region", { name: "Изменение объекта недвижимости" })).getByLabelText(
        "Годовая ставка ипотеки",
      ),
      "-2",
    );
    await user.click(within(propertyTable).getByRole("button", { name: "Готово" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Ставка ипотеки — неотрицательное число, пусто — неизвестно",
    );
    expect(updateProperty).not.toHaveBeenCalled();
  });

  it("edits a property through an exact payload and the confirmed readback", async () => {
    const user = userEvent.setup();
    renderLeaf();
    const [, propertyTable] = await tables();

    await user.click(
      await rowAction(user, within(propertyTable), "Изменить объект «Синтетическая квартира»"),
    );
    const mortgage = screen.getByDisplayValue("3000000.00");
    await user.clear(mortgage);
    await user.type(mortgage, "2900000.00");
    await user.click(within(propertyTable).getByRole("button", { name: "Готово" }));

    await waitFor(() =>
      expect(updateProperty).toHaveBeenCalledWith(2, {
        name: "Синтетическая квартира",
        estimated_value: { amount: "7000000.00", currency: "RUB" },
        mortgage_balance: { amount: "2900000.00", currency: "RUB" },
        monthly_payment: { amount: "50000.00", currency: "RUB" },
        mortgage_annual_rate: null,
      }),
    );
    expect(listProperties).toHaveBeenCalledTimes(2);
    const [, propertyTableAfter] = await tables();
    expect(propertyTableAfter).toHaveTextContent(/2\s*900\s*000\s*₽/);
    expect(within(propertyTableAfter).queryByRole("button", { name: "Готово" })).toBeNull();
  });

  it("stays read-only for a closed month", async () => {
    debtsByMonth.set(7, [{ ...debt, linked_account_id: 11 }]);
    renderLeaf(7, true);
    const [debtTable, propertyTable] = await tables();

    expect(screen.queryByRole("button", { name: "Добавить долг" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Добавить объект" })).toBeNull();
    expect(within(debtTable).queryAllByRole("button")).toHaveLength(0);
    expect(within(propertyTable).queryAllByRole("button")).toHaveLength(0);
    expect(
      within(debtTable).queryByRole("columnheader", { name: "Действия" }),
    ).not.toBeInTheDocument();
  });

  it("drops a response that lands only after another month was selected", async () => {
    let release: (() => void) | null = null;
    vi.mocked(createDebt).mockImplementation(
      (payload) =>
        new Promise<DebtEntry>((resolve) => {
          release = () => {
            const monthId = payload.reporting_month_id;
            const row: DebtEntry = {
              id: nextDebtId++,
              reporting_month_id: monthId,
              debt_type: payload.debt_type,
              name: payload.name,
              current_balance: payload.current_balance,
              include_in_liquid_capital: payload.include_in_liquid_capital ?? true,
              linked_account_id: null,
              annual_rate: payload.annual_rate ?? null,
              next_due_date: payload.next_due_date ?? null,
              contract_end_date: payload.contract_end_date ?? null,
              notes: null,
            };
            debtsByMonth.set(monthId, [...(debtsByMonth.get(monthId) ?? []), row]);
            resolve(row);
          };
        }),
    );

    const user = userEvent.setup();
    const view = renderLeaf(7);
    const month = await debtSection();
    await user.type(within(month).getByLabelText("Название долга"), "Synthetic new debt");
    await user.type(within(month).getByLabelText("Текущий баланс долга"), "100000.50");
    await user.click(within(month).getByRole("button", { name: "Добавить долг" }));
    await waitFor(() => expect(release).not.toBeNull());

    view.rerender(leaf(8, false));
    expect(await debtSection()).toHaveTextContent("Долгов нет.");
    expect(listDebts).toHaveBeenCalledWith(8, expect.anything());

    await act(async () => {
      release?.();
    });

    expect(screen.queryByRole("alert")).toBeNull();
    expect(await debtSection()).toHaveTextContent("Долгов нет.");
    expect(screen.queryByText("Synthetic new debt")).toBeNull();
    expect(listDebts).toHaveBeenCalledTimes(3);
  });

  it("refuses a readback that belongs to another month", async () => {
    const user = userEvent.setup();
    renderLeaf();
    const month = await debtSection();

    vi.mocked(listDebts).mockResolvedValueOnce([
      { ...debt, id: 99, name: "Чужой месяц", reporting_month_id: 99 },
    ]);
    await user.type(within(month).getByLabelText("Название долга"), "Synthetic new debt");
    await user.type(within(month).getByLabelText("Текущий баланс долга"), "100000.50");
    await user.click(within(month).getByRole("button", { name: "Добавить долг" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Долг не подтверждён повторной загрузкой.",
    );
    expect(screen.queryByText("Synthetic new debt")).toBeNull();
    expect(screen.getByText("Основная карта")).toBeInTheDocument();
  });

  it("shows a load failure notice and retries on demand", async () => {
    const user = userEvent.setup();
    vi.mocked(listDebts).mockRejectedValueOnce(new Error("network down"));
    renderLeaf();

    expect(await screen.findByText("Не удалось загрузить обязательства")).toBeInTheDocument();
    expect(screen.getByText("network down")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Повторить" }));
    expect(await debtSection()).toHaveTextContent("Основная карта");
    expect(screen.queryByText("Не удалось загрузить обязательства")).toBeNull();
  });

  it("reports section dirtiness while editing and clears it on unmount", async () => {
    expect(MONTH_LIABILITIES_SECTION_ID).toBe("liabilities");
    const user = userEvent.setup();
    const view = renderLeaf();
    const [debtTable] = await tables();

    await waitFor(() => expect(setDirty).toHaveBeenCalledWith("liabilities", false));
    await user.click(await rowAction(user, within(debtTable), "Изменить долг «Основная карта»"));
    await waitFor(() => expect(setDirty).toHaveBeenLastCalledWith("liabilities", true));
    // #650: saved totals stay visible with an explicit dirty note, not optimistic totals.
    expect(
      screen.getByText("Итоги ниже посчитаны по сохранённым данным", { exact: false }),
    ).toBeInTheDocument();
    expect(screen.getByRole("form", { name: /Редактирование долга/ })).toBeInTheDocument();

    await user.click(
      within(screen.getByRole("form", { name: /Редактирование долга/ })).getByRole("button", {
        name: "Отмена",
      }),
    );
    await waitFor(() => expect(setDirty).toHaveBeenLastCalledWith("liabilities", false));

    view.unmount();
    expect(setDirty).toHaveBeenLastCalledWith("liabilities", false);
  });

  it("declines foreign-month debts on the initial read and recovers on a valid response", async () => {
    const user = userEvent.setup();
    vi.mocked(listDebts).mockResolvedValueOnce([
      { ...debt, id: 77, name: "Чужой долг", reporting_month_id: 99 },
    ]);
    renderLeaf();

    expect(
      await screen.findByText("Долги относятся к другому месяцу: чтение отклонено."),
    ).toBeInTheDocument();
    expect(screen.queryByText("Чужой долг")).toBeNull();
    expect(screen.getAllByRole("table")).toHaveLength(1);
    expect(screen.queryByRole("button", { name: "Изменить долг «Основная карта»" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Удалить долг «Основная карта»" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Связать счёт" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Добавить долг" })).toBeNull();
    expect(createDebt).not.toHaveBeenCalled();
    expect(updateDebt).not.toHaveBeenCalled();
    expect(deleteDebt).not.toHaveBeenCalled();
    expect(linkDebtToAccount).not.toHaveBeenCalled();

    await user.click(screen.getByRole("button", { name: "Повторить" }));
    expect(await screen.findByText("Основная карта")).toBeInTheDocument();
    expect(await rowAction(user, screen, "Изменить долг «Основная карта»")).toBeInTheDocument();
    expect(screen.queryByText("Долги относятся к другому месяцу: чтение отклонено.")).toBeNull();
  });

  it("declines foreign-month properties on the initial read and keeps the debt section usable", async () => {
    const user = userEvent.setup();
    vi.mocked(listProperties).mockResolvedValueOnce([
      { ...property, id: 88, name: "Чужой объект", reporting_month_id: 99 },
    ]);
    renderLeaf();

    expect(
      await screen.findByText("Недвижимость относится к другому месяцу: чтение отклонено."),
    ).toBeInTheDocument();
    expect(screen.queryByText("Чужой объект")).toBeNull();
    expect(screen.getAllByRole("table")).toHaveLength(1);
    expect(
      screen.queryByRole("button", { name: "Изменить объект «Синтетическая квартира»" }),
    ).toBeNull();
    expect(screen.queryByRole("button", { name: "Добавить объект" })).toBeNull();
    expect(updateProperty).not.toHaveBeenCalled();
    expect(deleteProperty).not.toHaveBeenCalled();

    const [debtTable] = await tables();
    expect(
      await rowAction(user, within(debtTable), "Изменить долг «Основная карта»"),
    ).toBeEnabled();

    await user.click(screen.getByRole("button", { name: "Повторить" }));
    expect(await screen.findByText("Синтетическая квартира")).toBeInTheDocument();
  });

  it("drops cached rows after a foreign refetch instead of keeping them editable", async () => {
    const user = userEvent.setup();
    renderLeaf();
    const [debtTable] = await tables();
    expect(within(debtTable).getByText("Основная карта")).toBeInTheDocument();

    vi.mocked(listDebts).mockResolvedValueOnce([
      { ...debt, id: 77, name: "Чужой долг", reporting_month_id: 99 },
    ]);
    await act(async () => {
      await client.invalidateQueries({ queryKey: ["debts", 7] });
    });

    expect(
      await screen.findByText("Долги относятся к другому месяцу: чтение отклонено."),
    ).toBeInTheDocument();
    expect(screen.queryByText("Основная карта")).toBeNull();
    expect(screen.getAllByRole("table")).toHaveLength(1);
    expect(screen.queryByRole("button", { name: "Изменить долг «Основная карта»" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Удалить долг «Основная карта»" })).toBeNull();
    expect(updateDebt).not.toHaveBeenCalled();
    expect(deleteDebt).not.toHaveBeenCalled();

    await user.click(screen.getByRole("button", { name: "Повторить" }));
    expect(await screen.findByText("Основная карта")).toBeInTheDocument();
    expect(await rowAction(user, screen, "Изменить долг «Основная карта»")).toBeInTheDocument();
  });

  it("drops cached rows after a failed refresh instead of keeping them editable", async () => {
    const user = userEvent.setup();
    renderLeaf();
    const [debtTable] = await tables();
    expect(within(debtTable).getByText("Основная карта")).toBeInTheDocument();

    vi.mocked(listDebts).mockRejectedValueOnce(new Error("refresh failed"));
    await act(async () => {
      await client.invalidateQueries({ queryKey: ["debts", 7] });
    });

    expect(await screen.findByText("refresh failed")).toBeInTheDocument();
    expect(screen.queryByText("Основная карта")).toBeNull();
    expect(screen.queryByRole("button", { name: "Изменить долг «Основная карта»" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Удалить долг «Основная карта»" })).toBeNull();
    expect(updateDebt).not.toHaveBeenCalled();

    await user.click(screen.getByRole("button", { name: "Повторить" }));
    expect(await screen.findByText("Основная карта")).toBeInTheDocument();
    expect(screen.queryByText("refresh failed")).toBeNull();
  });

  it("treats a foreign dashboard and summary as unknown month context", async () => {
    vi.mocked(getDashboard).mockResolvedValue({
      month: monthRef(99),
      mortgage: {
        mortgage_balance: { amount: "98765432.00", currency: "RUB" },
        coverage_pct: "50.00",
        gap: { amount: "999.00", currency: "RUB" },
      },
      summary: { liquid_capital: { linked_pairs: [] } },
    } as never);
    vi.mocked(getMonthSummary).mockResolvedValue({
      month: monthRef(99),
      coverage: { coverage_pct: "35.00" },
    } as never);
    renderLeaf();

    const propertyBlock = await propertySection();
    expect(labelledValue(propertyBlock, "Покрытие ипотеки (ориентир):")).toHaveTextContent("—");
    expect(labelledValue(propertyBlock, "Недостаток покрытия:")).toHaveTextContent("—");
    expect(labelledValue(propertyBlock, "Покрытие обязательных расходов:")).toHaveTextContent("—");
    expect(screen.queryByText(/98\s*765\s*432/)).toBeNull();
    expect(screen.queryByText("35.00")).toBeNull();

    expect(await screen.findByText(/Остаток связанного счёта не подтверждён/)).toBeInTheDocument();
    expect(
      screen.getByText("Сводка выбранного месяца недоступна: чтение отклонено."),
    ).toBeInTheDocument();
    expect(await screen.findByText("Основная карта")).toBeInTheDocument();
  });

  it("freezes debt edit inputs while the save and its readback are pending", async () => {
    let release: (() => void) | null = null;
    vi.mocked(updateDebt).mockImplementation(
      (id, payload) =>
        new Promise<DebtEntry>((resolve) => {
          release = () => {
            const row = findDebt(id);
            Object.assign(row, payload);
            resolve({ ...row });
          };
        }),
    );

    const user = userEvent.setup();
    renderLeaf();
    const [debtTable] = await tables();
    await user.click(await rowAction(user, within(debtTable), "Изменить долг «Основная карта»"));
    const balance = screen.getByDisplayValue("123456.00");
    await user.clear(balance);
    await user.type(balance, "100000.00");
    const editor = screen.getByRole("form", { name: /Редактирование долга/ });
    await user.click(within(editor).getByRole("button", { name: "Сохранить" }));
    await waitFor(() => expect(updateDebt).toHaveBeenCalledTimes(1));

    expect(within(editor).getByLabelText("Название долга")).toBeDisabled();
    const pendingBalance = within(editor).getByLabelText("Текущий баланс долга");
    expect(pendingBalance).toBeDisabled();
    expect(pendingBalance).toHaveValue("100000.00");
    await user.type(pendingBalance, "9");
    expect(within(editor).getByDisplayValue("100000.00")).toBeInTheDocument();
    expect(within(editor).queryByDisplayValue("100000.009")).toBeNull();
    expect(
      within(screen.getByRole("form", { name: /Редактирование долга/ })).getByRole("button", {
        name: "Сохранить",
      }),
    ).toBeDisabled();

    await act(async () => {
      release?.();
    });

    const [debtTableAfter] = await tables();
    expect(screen.queryByRole("form", { name: /Редактирование долга/ })).toBeNull();
    expect(debtTableAfter).toHaveTextContent(/100\s*000\s*₽/);
    expect(updateDebt).toHaveBeenCalledTimes(1);
  });

  it("freezes debt create inputs while the write and its readback are pending", async () => {
    let release: (() => void) | null = null;
    vi.mocked(createDebt).mockImplementation(
      (payload) =>
        new Promise<DebtEntry>((resolve) => {
          release = () => {
            const monthId = payload.reporting_month_id;
            const row: DebtEntry = {
              id: nextDebtId++,
              reporting_month_id: monthId,
              debt_type: payload.debt_type,
              name: payload.name,
              current_balance: payload.current_balance,
              include_in_liquid_capital: payload.include_in_liquid_capital ?? true,
              linked_account_id: null,
              annual_rate: payload.annual_rate ?? null,
              next_due_date: payload.next_due_date ?? null,
              contract_end_date: payload.contract_end_date ?? null,
              notes: null,
            };
            debtsByMonth.set(monthId, [...(debtsByMonth.get(monthId) ?? []), row]);
            resolve(row);
          };
        }),
    );

    const user = userEvent.setup();
    renderLeaf();
    let month = await debtSection();
    await user.type(within(month).getByLabelText("Название долга"), "Synthetic new debt");
    await user.type(within(month).getByLabelText("Текущий баланс долга"), "100000.50");
    await user.click(within(month).getByRole("button", { name: "Добавить долг" }));
    await waitFor(() => expect(createDebt).toHaveBeenCalledTimes(1));

    month = await debtSection();
    const pendingBalance = within(month).getByLabelText("Текущий баланс долга");
    expect(pendingBalance).toBeDisabled();
    expect(pendingBalance).toHaveValue("100000.50");
    expect(within(month).getByRole("button", { name: "Добавить долг" })).toBeDisabled();
    await user.type(pendingBalance, "9");
    expect(within(await debtSection()).getByLabelText("Текущий баланс долга")).toHaveValue(
      "100000.50",
    );

    await act(async () => {
      release?.();
    });

    expect(await screen.findByText("Synthetic new debt")).toBeInTheDocument();
    const monthAfter = await debtSection();
    expect(within(monthAfter).getByLabelText("Текущий баланс долга")).toHaveValue("");
    expect(within(monthAfter).getByLabelText("Текущий баланс долга")).toBeEnabled();
    expect(createDebt).toHaveBeenCalledTimes(1);
  });

  async function editMortgage(user: ReturnType<typeof userEvent.setup>) {
    const [, propertyTable] = await tables();
    await user.click(
      await rowAction(user, within(propertyTable), "Изменить объект «Синтетическая квартира»"),
    );
    const editor = screen.getByRole("region", { name: "Изменение объекта недвижимости" });
    // startEditingProperty focuses the name on the next animation frame. Let
    // that finish before userEvent moves focus to the mortgage input; otherwise
    // the frame can redirect part of the typed amount into the name field.
    await waitFor(() => expect(within(editor).getByLabelText("Название объекта")).toHaveFocus());
    const mortgage = within(editor).getByLabelText("Остаток ипотеки");
    await user.clear(mortgage);
    await user.type(mortgage, "2900000.00");
    expect(mortgage).toHaveValue("2900000.00");
    expect(within(editor).getByLabelText("Название объекта")).toHaveValue(property.name);
    return {
      editor,
      mortgage,
      done: within(propertyTable).getByRole("button", { name: "Готово" }),
    };
  }

  it("sends one property edit with the entered mortgage amount", async () => {
    const user = userEvent.setup();
    renderLeaf();
    const { done } = await editMortgage(user);
    await user.dblClick(done);
    await waitFor(() =>
      expect(screen.queryByRole("region", { name: "Изменение объекта недвижимости" })).toBeNull(),
    );
    expect(updateProperty).toHaveBeenCalledExactlyOnceWith(property.id, {
      name: property.name,
      estimated_value: property.estimated_value,
      mortgage_balance: { amount: "2900000.00", currency: "RUB" },
      monthly_payment: property.monthly_payment,
      mortgage_annual_rate: null,
    });
    expect((await tables())[1]).toHaveTextContent(/2\s*900\s*000\s*₽/);
  });

  it("freezes property edit inputs while the save and its readback are pending", async () => {
    let release: (() => void) | null = null;
    vi.mocked(updateProperty).mockImplementation(
      (id, payload) =>
        new Promise<PropertySnapshot>((resolve) => {
          release = () => {
            const row = findProperty(id);
            Object.assign(row, payload);
            resolve({ ...row });
          };
        }),
    );

    const user = userEvent.setup();
    renderLeaf();
    const { editor, mortgage, done } = await editMortgage(user);
    let releaseReadback: (() => void) | undefined;
    vi.mocked(listProperties).mockImplementationOnce(
      () =>
        new Promise<PropertySnapshot[]>((resolve) => {
          releaseReadback = () => resolve([{ ...findProperty(property.id) }]);
        }),
    );
    await user.click(done);
    expect(updateProperty).toHaveBeenCalledTimes(1);
    const expectFrozen = async () => {
      for (const input of within(editor).getAllByRole("textbox")) expect(input).toBeDisabled();
      expect(done).toBeDisabled();
      await user.type(mortgage, "9");
      expect(mortgage).toHaveValue("2900000.00");
      expect(editor).toBeInTheDocument();
    };
    await expectFrozen();
    expect(releaseReadback).toBeUndefined();

    await act(async () => {
      release?.();
    });
    await waitFor(() => expect(releaseReadback).toBeTypeOf("function"));
    await expectFrozen();
    await act(async () => releaseReadback?.());
    await waitFor(() => expect(editor).not.toBeInTheDocument());

    const [, propertyTableAfter] = await tables();
    expect(within(propertyTableAfter).queryByRole("button", { name: "Готово" })).toBeNull();
    expect(propertyTableAfter).toHaveTextContent(/2\s*900\s*000\s*₽/);
    expect(updateProperty).toHaveBeenCalledTimes(1);
  });

  it("#650 keeps money as one unit with Owner language and no technical shorthand", async () => {
    renderLeaf();
    const month = await debtSection();

    expect(month).not.toHaveTextContent("CC ");
    expect(month).not.toHaveTextContent("MV ");
    expect(month).toHaveTextContent("Долг по кредитным картам:");
    expect(month).toHaveTextContent("Долг по кредитным картам:");
    const moneyUnits = month.querySelectorAll(".money");
    expect(moneyUnits.length).toBeGreaterThan(0);
    for (const unit of Array.from(moneyUnits)) {
      expect(unit.textContent).toMatch(/₽/);
    }
    const propertyBlock = await propertySection();
    expect(propertyBlock).not.toHaveTextContent("RE ");
    expect(propertyBlock).toHaveTextContent("Недвижимость");
  });

  it("#650 shows a stacked labelled editor with reachable Save/Cancel and saved totals", async () => {
    const user = userEvent.setup();
    renderLeaf();
    const [debtTable] = await tables();

    await user.click(await rowAction(user, within(debtTable), "Изменить долг «Основная карта»"));
    const editor = await screen.findByRole("form", { name: /Редактирование долга/ });
    expect(within(editor).getByLabelText("Название долга")).toBeInTheDocument();
    expect(within(editor).getByLabelText("Тип долга")).toBeInTheDocument();
    expect(within(editor).getByLabelText("Текущий баланс долга")).toBeInTheDocument();
    expect(within(editor).getByLabelText("Годовая ставка, %")).toBeInTheDocument();
    expect(within(editor).getByLabelText("Ближайший обязательный платёж")).toBeInTheDocument();
    expect(within(editor).getByLabelText("Окончание договора")).toBeInTheDocument();
    expect(within(editor).getByRole("button", { name: "Сохранить" })).toBeEnabled();
    expect(within(editor).getByRole("button", { name: "Отмена" })).toBeEnabled();
    // Saved row and totals stay visible with an explicit saved-values note.
    expect(within(debtTable).getByText("Основная карта")).toBeInTheDocument();
    expect(
      screen.getByText("Итоги ниже посчитаны по сохранённым данным", { exact: false }),
    ).toBeInTheDocument();
    expect(await debtSection()).toHaveTextContent("Долг по кредитным картам:");

    // Keyboard: tab reaches Save without horizontal hunting.
    within(editor).getByLabelText("Название долга").focus();
    expect(document.activeElement).toBe(within(editor).getByLabelText("Название долга"));
    await user.tab();
    expect(document.activeElement).not.toBe(document.body);

    await user.click(within(editor).getByRole("button", { name: "Отмена" }));
    expect(screen.queryByRole("form", { name: /Редактирование долга/ })).toBeNull();
    expect(
      screen.queryByText("Итоги ниже посчитаны по сохранённым данным", { exact: false }),
    ).toBeNull();
  });

  it("#650 keeps long linked-account names wrapped and totals on saved values", async () => {
    const longName = `Синтетический очень длинный накопительный счёт ${"· подразделение ".repeat(8)}`;
    vi.mocked(listAccounts).mockResolvedValue([{ ...account, id: 11, name: longName }]);
    debtsByMonth.set(7, [{ ...debt, linked_account_id: 11 }]);
    const user = userEvent.setup();
    renderLeaf();
    const [debtTable] = await tables();

    expect(within(debtTable).getByText(/очень длинный накопительный/)).toBeInTheDocument();
    await user.click(await rowAction(user, within(debtTable), "Изменить связь"));
    const linkEditor = await screen.findByRole("form", { name: /Связь долга/ });
    expect(within(linkEditor).getByLabelText("Счёт для связи с долгом")).toBeInTheDocument();
    expect(within(linkEditor).getByRole("button", { name: "Сохранить связь" })).toBeInTheDocument();
    expect(within(linkEditor).getByRole("button", { name: "Отмена" })).toBeInTheDocument();
    expect(
      screen.getByText("Итоги посчитаны по сохранённой связи", { exact: false }),
    ).toBeInTheDocument();
  });

  it("#650 renders large, negative, zero and null debt balances without optimistic totals", async () => {
    debtsByMonth.set(7, [
      {
        ...debt,
        id: 1,
        name: "Крупный долг",
        current_balance: { amount: "1234567890.50", currency: "RUB" },
      },
      {
        ...debt,
        id: 3,
        name: "Переплата",
        debt_type: "other",
        current_balance: { amount: "-48200.00", currency: "RUB" },
      },
      {
        ...debt,
        id: 4,
        name: "Нулевой долг",
        debt_type: "other",
        current_balance: { amount: "0.00", currency: "RUB" },
      },
    ]);
    renderLeaf();
    const [debtTable] = await tables();

    expect(debtTable).toHaveTextContent(/1\s*234\s*567\s*890,50\s*₽/);
    expect(debtTable).toHaveTextContent(/−48\s*200\s*₽/);
    expect(debtTable).toHaveTextContent(/0\s*₽/);
    // Card total is saved-only (credit_card only): large amount, no draft math.
    const month = await debtSection();
    expect(month).toHaveTextContent(/1\s*234\s*567\s*890,50\s*₽/);
    expect(month).toHaveTextContent("Долг по кредитным картам:");
  });
});
