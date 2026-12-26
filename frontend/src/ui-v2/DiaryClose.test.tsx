import { QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, expect, it, vi } from "vitest";
import { closeExpenses, type CloseExpenses } from "../api/diaryClose";
import { createQueryClient } from "../queryClient";
import { DiaryClose } from "./DiaryClose";

const preview: CloseExpenses = {
  reporting_month_id: 12,
  month: "2025-10",
  lifecycle: "draft",
  token: "synthetic".padEnd(64, "0"),
  basis: "manual",
  status: "available",
  partial: true,
  changed: false,
  report_partial: null,
  report_kopecks: 10100,
  report_sources: { expense_entries: 10100 },
  manual_kopecks: 10100,
  template_kopecks: 0,
  diary_kopecks: 10099,
  known_subtotal_kopecks: 10099,
  linked_report_kopecks: 10100,
  linked_payments_kopecks: 10099,
  unlinked_bank_kopecks: 0,
  unlinked_manual_kopecks: 0,
  rounding_delta_kopecks: -1,
  expense_delta_kopecks: -1,
  income_kopecks: 20000,
  savings_kopecks: 2000,
  balance_kopecks: 7900,
  diary_balance_kopecks: 7901,
  manual_balance_kopecks: 7900,
  coverage_kind: "statement_only",
  statement_account_count: 1,
  returns_kopecks: 0,
  pending_count: 0,
  pending_kopecks: 0,
  linked_count: 1,
  excluded_count: 1,
  duplicate_count: 0,
  exception_count: 0,
};

function mount(closed = false) {
  const onPending = vi.fn();
  render(
    <QueryClientProvider client={createQueryClient()}>
      <MemoryRouter>
        <DiaryClose
          id={12}
          period="2025-10"
          closed={closed}
          disabled={false}
          onPending={onPending}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return onPending;
}
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it("applies the available part once after preview, then reads the independent report", async () => {
  const read = vi
    .spyOn(closeExpenses, "read")
    .mockResolvedValueOnce(preview)
    .mockResolvedValueOnce({
      ...preview,
      basis: "diary",
      report_kopecks: 10099,
      expense_delta_kopecks: 0,
    });
  const choose = vi
    .spyOn(closeExpenses, "choose")
    .mockResolvedValue({ reporting_month_id: 12, basis: "diary", report_kopecks: 10099 });
  const pending = mount();
  const button = await screen.findByRole("button", { name: "Принять доступную часть дневника" });
  expect(screen.getByText(/79,01/)).toBeInTheDocument();
  expect(choose).not.toHaveBeenCalled();
  fireEvent.click(button);
  await screen.findByText(/Дневник принят/);
  expect(choose).toHaveBeenCalledWith(12, "diary", preview.token);
  expect(read).toHaveBeenCalledTimes(2);
  expect(screen.getByRole("button", { name: "Вернуть ручной расчёт" })).toBeEnabled();
  expect(pending).toHaveBeenLastCalledWith(false);
});

it("recovers a failed readback without another post", async () => {
  const read = vi
    .spyOn(closeExpenses, "read")
    .mockResolvedValueOnce(preview)
    .mockRejectedValueOnce(new Error("Сбой"))
    .mockResolvedValue({ ...preview, basis: "diary", report_kopecks: 10099 });
  const choose = vi
    .spyOn(closeExpenses, "choose")
    .mockResolvedValue({ reporting_month_id: 12, basis: "diary", report_kopecks: 10099 });
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "Принять доступную часть дневника" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Не удалось подтвердить сохранение");
  fireEvent.click(screen.getByRole("button", { name: "Перечитать сверку" }));
  await screen.findByRole("button", { name: "Вернуть ручной расчёт" });
  expect(read).toHaveBeenCalledTimes(3);
  expect(choose).toHaveBeenCalledTimes(1);
});

it("keeps a historical report read-only when the diary changes", async () => {
  vi.spyOn(closeExpenses, "read").mockResolvedValue({
    ...preview,
    basis: "diary",
    lifecycle: "closed",
    changed: true,
  });
  mount(true);
  expect(await screen.findByText(/Дневник изменился/)).toBeInTheDocument();
  expect(screen.queryByRole("button")).toBeNull();
});

it.each([
  [0, false, "суммы сходятся"],
  [0, true, "сверка по известным суммам"],
  [-1, false, "не объяснено −0,01 ₽"],
] as const)(
  "distinguishes exact and partial reconciliation from residual %s kopecks (partial=%s)",
  async (residual, partial, label) => {
    vi.spyOn(closeExpenses, "read").mockResolvedValue({
      ...preview,
      lifecycle: "closed",
      capital: {
        start_date: "2025-09-30",
        end_date: "2025-10-31",
        start_kopecks: 1000,
        end_kopecks: 2500,
        change_kopecks: 1500,
        report_residual_kopecks: residual,
        diary_residual_kopecks: null,
        partial,
        classes: { deposits: 2000, debts: -500 },
        steps: [],
        accounts: [],
      },
    });
    mount(true);
    const summary = await screen.findByText(/Изменение капитала/, { selector: "summary" });
    expect(summary).toHaveTextContent(label);
    fireEvent.click(summary);
    expect(screen.getByText(/Депозиты до вычета долгов/)).toHaveTextContent(
      "Депозиты до вычета долгов +20 ₽ · Вклад долгов −5 ₽",
    );
    expect(screen.queryByRole("button", { name: /Принять/ })).toBeNull();
  },
);

it("rejects a preview for a different month", async () => {
  vi.spyOn(closeExpenses, "read").mockResolvedValue({ ...preview, reporting_month_id: 13 });
  mount();
  await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("недоступна"));
  expect(screen.queryByText(/Принять доступную/)).toBeNull();
});
