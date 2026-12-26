import { QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useNavigate } from "react-router";
import { it, expect, vi, afterEach } from "vitest";
import type { Analysis, Fact } from "../../api/diaryAnalysis";
import { createQueryClient } from "../../queryClient";
import { SpendingEntry } from "../UiV2Entry";
import { Coverage, Income, MortgageSection, reconciliation } from "./DiaryAnalysisPage";

const unknown: Fact = { state: "missing", source: "report_rows", amount: null };
const zero: Fact = { state: "zero", source: "report_rows", amount: "0.00" };
const evidence = {
  report: unknown,
  savings: unknown,
  diary_minus_report: null,
  gross: { ...zero, state: "recorded", amount: "142.13" },
  withheld: zero,
  net: { ...zero, state: "ambiguous_zero" },
  active: unknown,
  dated: unknown,
  received_dates: [],
  taxable_ytd: null,
  estimated_tax: unknown,
  estimated_net: unknown,
  bank_salary: unknown,
  checks: ["tax_history_gap"],
} satisfies Analysis["financial"];

afterEach(() => vi.unstubAllGlobals());

function Back() {
  const navigate = useNavigate();
  return (
    <button type="button" onClick={() => navigate(-1)}>
      Назад
    </button>
  );
}

it("keeps reconciliation during a delayed category read and retries after Back without a write", async () => {
  const user = userEvent.setup();
  const month = "2025-09";
  const data = {
    month,
    months: [month],
    diary: unknown,
    limits: ["no_upload"],
    accounts: [],
    additions: [],
    financial: evidence,
    life: { known: null },
    editor: { rows: [] },
    comparison: { limits: [], previous: "2025-08", current_bank: null },
  };
  let finish!: (response: Response) => void;
  let reads = 0;
  const fetcher = vi.fn(async (path: string, _init?: RequestInit) => {
    if (path.startsWith("/api/spending/analysis/")) {
      reads++;
      return Response.json(reads === 2 ? { ...data, month: "2025-08" } : data);
    }
    if (path.startsWith("/api/spending/months/")) {
      if (reads === 1)
        return new Promise<Response>((resolve) => {
          finish = resolve;
        });
      return Response.json({ month, categories: [{ id: 2, name: "Связь" }] });
    }
    return Response.json({ month: null });
  });
  vi.stubGlobal("fetch", fetcher);
  render(
    <QueryClientProvider client={createQueryClient()}>
      <MemoryRouter initialEntries={[`/v2/spending/analysis?month=${month}&category=2`]}>
        <Routes>
          <Route path="/v2/spending/analysis" element={<SpendingEntry screen="analysis" />} />
          <Route path="/v2/spending" element={<Back />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  expect(
    await screen.findByText("Загружаем категорию расходов…", {}, { timeout: 4000 }),
  ).toBeVisible();
  expect(screen.getByText("Сверка месяца")).toBeVisible();
  expect(screen.queryByText("Расходов для разбора пока нет")).toBeNull();
  const tabs = within(screen.getByRole("navigation", { name: "Раздел расходов" }));
  await user.click(tabs.getByRole("link", { name: "Месяц" }));
  await act(async () => finish(Response.json({ month, categories: [] })));
  await user.click(screen.getByRole("button", { name: "Назад" }));
  const error = await screen.findByRole("alert");
  expect(error).toHaveTextContent("Не удалось загрузить разбор");
  await user.click(within(error).getByRole("button", { name: "Повторить" }));
  expect(await screen.findByText("Расходов для разбора пока нет")).toBeVisible();
  expect(fetcher.mock.calls.every(([, init]) => !init?.method || init.method === "GET")).toBe(true);
});

it("distinguishes reported, missing, explicit and ambiguous zero values", () => {
  render(<Income data={evidence} />);
  expect(screen.getByText(/142,13/)).toBeInTheDocument();
  expect(screen.getByText("Подтверждённый ноль")).toBeInTheDocument();
  expect(screen.getByText("Ноль без подтверждения")).toBeInTheDocument();
  expect(screen.getByText(/Нет записей/)).toBeInTheDocument();
  expect(screen.getByText(/не хватает данных/)).toBeInTheDocument();
});

it("shows both dates when a balance was carried within the same month", () => {
  render(
    <MortgageSection
      data={{
        status: "missing",
        contract: null,
        bank: null,
        manual: null,
        replaced_report: null,
        payment: null,
        principal: null,
        interest: null,
        early_principal: null,
        estimate: null,
        with_estimate: null,
        ordinary_with_estimate: null,
        balance: "10000.00",
        balance_source: "carried",
        balance_date: "2030-10-28",
        snapshot_date: "2030-10-30",
        balance_change: null,
      }}
    />,
  );
  expect(screen.getByText(/без нового подтверждения/)).toHaveTextContent(
    /28\.10\.2030.*30\.10\.2030/,
  );
  expect(screen.queryByText(/Изменение остатка/)).not.toBeInTheDocument();
});

it("explains account changes while preserving the common subtotal and month choice", async () => {
  const compare = vi.fn();
  const data = {
    month: "2026-03",
    months: ["2026-01", "2026-02", "2026-03"],
    diary: { ...zero, state: "recorded", amount: "578.89" },
    limits: [],
    accounts: [
      {
        bank: "alfa_csv",
        ref: "a1",
        amount: "130.15",
        periods: [{ from: "2026-03-01", to: "2026-03-31" }],
        gaps: [],
        full: true,
      },
    ],
    manual_file: true,
    additions: [{ method: "cash", amount: "448.74", count: 2 }],
    financial: evidence,
    mortgage: null,
    comparison: {
      previous: "2026-02",
      limits: ["different_accounts"],
      comparable: false,
      common_accounts: ["a1"],
      current_bank: "130.15",
      previous_bank: "78.20",
      previous_total: null,
    },
  } satisfies Analysis;
  const matching = {
    ...data,
    financial: { ...evidence, report: data.diary, diary_minus_report: "0.00" },
  };
  expect(reconciliation(matching)).toEqual({
    label: "Расходы в дневнике и отчёте совпадают",
    warn: false,
  });
  expect(reconciliation({ ...matching, limits: ["partial_statement"] })).toEqual({
    label: "Учтённые расходы в дневнике и отчёте совпадают · неполный охват",
    warn: true,
  });
  expect(reconciliation(data)).toEqual({
    label: "Нет сопоставимого итога · неполный охват",
    warn: true,
  });
  for (const [amount, signed] of [
    ["0.01", /\+0,01/],
    ["-0.01", /[-−]0,01/],
  ] as const) {
    const difference = reconciliation({
      ...matching,
      financial: { ...matching.financial, diary_minus_report: amount },
    });
    expect(difference.warn).toBe(true);
    expect(difference.label).toMatch(signed);
  }
  render(<Coverage data={data} compare={compare} />);
  expect(screen.getByText(/Состав счетов различается/)).toBeInTheDocument();
  expect(screen.getByText(/Только полные выписки/)).toHaveTextContent(/130,15.*78,2/);
  expect(screen.getByText(/Наличные/)).toHaveTextContent(/448,74/);
  await userEvent.setup().selectOptions(screen.getByLabelText("Сравнить с"), "2026-01");
  expect(compare).toHaveBeenCalledWith("2026-01");
});
