import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { spendingApi } from "../../api/spending";
import SpendingRulesPage from "./SpendingRulesPage";

beforeEach(() => {
  vi.spyOn(spendingApi, "categories").mockResolvedValue([
    { id: 1, name: "Транспорт", expense_type: "mandatory" },
    { id: 2, name: "Кафе", expense_type: "comfortable" },
    { id: 3, name: "Без категории", expense_type: "other" },
  ]);
  vi.spyOn(spendingApi, "rules").mockResolvedValue([
    { id: 1, scope: "bank_category", key: "Проезд", action: "expense", category_id: 1 },
    { id: 2, scope: "merchant", key: "Буфет", action: "expense", category_id: 2 },
    { id: 3, scope: "merchant", key: "Переводы", action: "not_spending", category_id: null },
  ]);
  const link = {
    id: 4,
    month: "2025-01",
    entry_category: "Аренда",
    confirmed: true,
    automatic: false,
    expense_entry_id: 9,
    operation_ids: [12],
    month_amount: { amount: "100.00", currency: "RUB" },
    diary_amount: { amount: "100.00", currency: "RUB" },
  };
  vi.spyOn(spendingApi, "links").mockResolvedValue([
    link,
    { ...link, id: 5, month: "2025-02" },
    { ...link, id: null, confirmed: false, entry_category: "Кандидат" },
  ]);
});
afterEach(() => vi.restoreAllMocks());

function mount(url: string) {
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <MemoryRouter initialEntries={[url]}>
        <Routes>
          <Route path="/v2/spending/rules" element={<SpendingRulesPage />} />
          <Route path="/v2/data/rules" element={<SpendingRulesPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return userEvent.setup();
}

it("keeps independent local searches, bank aliases and non-spending merchants accessible", async () => {
  const user = mount("/v2/spending/rules?month=12&from=close#category-2");
  const cafe = (await screen.findByText("Кафе")).closest("tr");
  await waitFor(() => expect(cafe).toHaveFocus());
  const settings = within(screen.getByRole("navigation", { name: "Разделы настроек" }));
  expect(settings.getByRole("link", { current: "page" })).toHaveAttribute(
    "href",
    "/v2/data/rules?month=12&from=close#category-2",
  );
  expect(settings.getByRole("link", { name: "Приложение" })).toHaveAttribute(
    "href",
    "/v2/data/app?month=12&from=close",
  );
  const filter = (value: string) =>
    fireEvent.change(screen.getByRole("searchbox"), { target: { value } });
  filter("  ПРОЕЗД ");
  expect(screen.getByText("Транспорт")).toBeVisible();
  expect(screen.queryByText("Кафе")).toBeNull();
  filter("Комфорт");
  expect(screen.getByText("Кафе")).toBeVisible();
  expect(screen.queryByText("Транспорт")).toBeNull();
  const merchants = screen.getByRole("link", { name: "Правила по продавцам" });
  expect(merchants).toHaveAttribute("href", "/v2/data/rules?month=12&from=close&rules=merchants");
  await user.click(merchants);
  expect(screen.getByRole("searchbox")).toHaveValue("");
  expect(screen.queryByText("Проезд")).toBeNull();
  filter("кафе");
  expect(screen.getByText("Буфет")).toBeVisible();
  filter("магазин");
  expect(screen.getByText("Нет совпадений")).toBeVisible();
  expect(screen.queryByRole("table")).toBeNull();
  await user.click(screen.getByRole("button", { name: "Сбросить" }));
  expect(screen.getByRole("searchbox")).toHaveFocus();
  expect(screen.getByText("Не трата")).toBeVisible();
  expect(screen.getAllByRole("button", { name: "Удалить" })).toHaveLength(2);
  await user.click(screen.getByRole("link", { name: "Категории" }));
  expect(screen.getByRole("searchbox")).toHaveValue("Комфорт");
  expect(spendingApi.links).not.toHaveBeenCalled();
});

it("searches only confirmed links and keeps the calendar month out of report settings", async () => {
  const user = mount("/v2/data/rules?month=2025-02&rules=links");
  const input = await screen.findByRole("searchbox");
  expect(spendingApi.rules).not.toHaveBeenCalled();
  expect(spendingApi.categories).not.toHaveBeenCalled();
  expect(screen.getByRole("link", { name: "Счета и инструменты" })).toHaveAttribute(
    "href",
    "/v2/data/catalogs",
  );
  expect(screen.getByRole("link", { name: /К расходам/ })).toHaveAttribute(
    "href",
    "/v2/spending?month=2025-02",
  );
  expect(screen.queryByText("Кандидат")).toBeNull();
  expect(screen.getAllByText("Аренда")).toHaveLength(2);
  await user.type(input, "февраль");
  expect(screen.getAllByText("Аренда")).toHaveLength(1);
  expect(screen.getByText(/Февраль/)).toBeVisible();
  await user.click(screen.getByRole("button", { name: "Отменить" }));
  expect(screen.getByRole("alertdialog")).toHaveTextContent("Аренда");
  await user.keyboard("{Escape}");
  expect(screen.getByRole("button", { name: "Отменить" })).toHaveFocus();
});

it("distinguishes a failed read from an empty list and retries only the failed read", async () => {
  vi.mocked(spendingApi.rules).mockRejectedValueOnce(new Error("synthetic")).mockResolvedValue([]);
  const user = mount("/v2/data/rules?rules=merchants");
  expect(await screen.findByRole("alert")).toHaveTextContent("Данные временно недоступны");
  expect(screen.queryByText("Правил по продавцам пока нет")).toBeNull();
  await user.click(screen.getByRole("button", { name: "Повторить" }));
  expect(await screen.findByText("Правил по продавцам пока нет")).toBeVisible();
  expect(spendingApi.categories).toHaveBeenCalledTimes(1);
  expect(spendingApi.rules).toHaveBeenCalledTimes(2);
});
