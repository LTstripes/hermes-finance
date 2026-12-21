import { QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, expect, it, vi } from "vitest";
import { createQueryClient } from "../queryClient";
import { IncomeRoutesPanel } from "./IncomeRoutes";
import { minorText } from "./ReviewDecision";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("keeps reserve separate and previews a dated rule without opting in other accounts", async () => {
  const save = vi.fn();
  const data = {
    month_id: 10,
    period: "2030-11",
    balanced: true,
    rules: [] as { effective_from: string; account_ids: number[]; changed: boolean }[],
    payments: [],
    accounts: [
      { account_id: 1, name: "Счёт А", account_type: "iis", status: "active" },
      { account_id: 2, name: "Счёт Б", account_type: "brokerage", status: "hidden" },
    ],
    totals: {
      received_kopecks: "1500",
      by_rule_kopecks: "0",
      purchase_within_rule_kopecks: "0",
      purchase_outside_rule_kopecks: "0",
      confirmed_operations_kopecks: "0",
      capitalized_kopecks: "0",
      to_card_kopecks: "0",
      spent_kopecks: "0",
      available_kopecks: "500",
      unknown_kopecks: "1000",
    },
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit) => {
      if (url.includes("/savings/"))
        return Response.json({
          as_of: "2030-11-30",
          records: [
            { purpose: "liquid_reserve", access: "immediate", balance_kopecks: 12000 },
            {
              purpose: "obligation",
              access: "immediate",
              balance_kopecks: 50000,
              free_after_obligation_kopecks: 3000,
            },
            { purpose: "restricted_reserve", access: "restricted", balance_kopecks: 50000 },
            { purpose: "unknown", access: "unknown", balance_kopecks: 10000 },
          ],
        });
      if (url.endsWith("/preview"))
        return Response.json({ confirmation_digest: "view", blockers: [] });
      if (url.endsWith("/apply")) {
        save(JSON.parse(String(init.body)));
        data.rules.push({ effective_from: "2030-11-01", account_ids: [1], changed: false });
        return Response.json({ saved: true });
      }
      return Response.json(data);
    }),
  );
  render(
    <QueryClientProvider client={createQueryClient()}>
      <MemoryRouter>
        <IncomeRoutesPanel monthId={10} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByText(/Распределение выплат и правило/));
  expect((await screen.findByText(/часть остатка неизвестна/)).textContent).toContain(
    minorText("15000"),
  );
  expect(screen.getByText(/Доступно из выплат/).textContent).toContain(minorText("500"));
  fireEvent.click(screen.getByText(/Правило реинвестирования · настроить/));
  expect(screen.getByRole("button", { name: "Предпросмотр" })).toBeDisabled();
  fireEvent.change(screen.getByLabelText(/Действует с/), { target: { value: "2030-11-01" } });
  fireEvent.click(screen.getByLabelText(/Счёт А/));
  fireEvent.click(screen.getByRole("button", { name: "Предпросмотр" }));
  const confirm = await screen.findByRole("button", { name: "Подтвердить и сохранить" });
  expect(save).not.toHaveBeenCalled();
  fireEvent.click(confirm);
  await waitFor(() =>
    expect(save).toHaveBeenCalledExactlyOnceWith({
      confirmation_digest: "view",
      attested: true,
      change: { kind: "rule", effective_from: "2030-11-01", account_ids: [1] },
    }),
  );
  expect(
    await screen.findByText(/Правило реинвестирования · история и изменение/),
  ).toBeInTheDocument();
});

it("shows a changed bank confirmation and keeps the owner's saved split available for review", async () => {
  const totals = {
    received_kopecks: "1500",
    by_rule_kopecks: "0",
    purchase_within_rule_kopecks: "0",
    purchase_outside_rule_kopecks: "0",
    confirmed_operations_kopecks: "1000",
    capitalized_kopecks: "1000",
    to_card_kopecks: "500",
    spent_kopecks: "0",
    available_kopecks: "0",
    unknown_kopecks: "0",
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) =>
      Response.json(
        url.includes("/savings/")
          ? { as_of: null, records: [] }
          : {
              month_id: 10,
              period: "2030-11",
              balanced: true,
              accounts: [],
              rules: [],
              totals,
              payments: [
                {
                  ...totals,
                  kind: "interest",
                  account_name: "Банк",
                  payment_basis: "bank_schedule",
                  allocation_basis: "stale",
                  income_key: "abc",
                  allocation_id: 1,
                  purchases: [],
                  allocation: {
                    ...totals,
                    purchased_kopecks: "0",
                    purchase_key: null,
                    follow_rule: false,
                  },
                },
              ],
            },
      ),
    ),
  );
  render(
    <QueryClientProvider client={createQueryClient()}>
      <MemoryRouter>
        <IncomeRoutesPanel monthId={10} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByText(/Распределение выплат и правило/));
  fireEvent.click(await screen.findByText(/проверь распределение/));
  expect(screen.getByRole("alert").textContent).toContain("Подтверждение банка изменилось");
  expect(screen.getByLabelText(/Переведено на свой счёт/)).toHaveValue("5.00");
});

it("lets the owner release a disputed purchase without editing an unsupported payout", async () => {
  const save = vi.fn();
  const totals = {
    received_kopecks: "8700",
    by_rule_kopecks: "0",
    purchase_within_rule_kopecks: "0",
    purchase_outside_rule_kopecks: "0",
    confirmed_operations_kopecks: "0",
    capitalized_kopecks: "0",
    to_card_kopecks: "0",
    spent_kopecks: "0",
    available_kopecks: "0",
    unknown_kopecks: "8700",
  };
  const payment = {
    ...totals,
    kind: "dividend",
    account_name: "Брокерский",
    payment_basis: "unresolved",
    allocation_basis: "stale",
    income_key: "abc",
    allocation_id: 1,
    purchases: [],
    allocation: null,
    stale_purchase_kopecks: "5555" as string | null,
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit) => {
      if (url.includes("/savings/")) return Response.json({ as_of: null, records: [] });
      if (url.endsWith("/preview"))
        return Response.json({ confirmation_digest: "review", blockers: [] });
      if (url.endsWith("/apply")) {
        save(JSON.parse(String(init.body)));
        payment.stale_purchase_kopecks = null;
        payment.allocation_id = 2;
        return Response.json({ saved: true });
      }
      return Response.json({
        month_id: 10,
        period: "2030-11",
        balanced: true,
        accounts: [],
        rules: [],
        totals,
        payments: [payment],
      });
    }),
  );
  render(
    <QueryClientProvider client={createQueryClient()}>
      <MemoryRouter>
        <IncomeRoutesPanel monthId={10} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByText(/Распределение выплат и правило/));
  fireEvent.click(await screen.findByText(/проверь распределение/));
  expect(screen.queryByLabelText(/Переведено на свой счёт/)).toBeNull();
  fireEvent.click(screen.getByText(/Снять прежнюю связь с покупкой/));
  fireEvent.click(screen.getByRole("button", { name: "Предпросмотр" }));
  const confirm = await screen.findByRole("button", { name: "Подтвердить и сохранить" });
  expect(save).not.toHaveBeenCalled();
  fireEvent.click(confirm);
  await waitFor(() => expect(screen.queryByText(/Снять прежнюю связь с покупкой/)).toBeNull());
  expect(save).toHaveBeenCalledExactlyOnceWith({
    confirmation_digest: "review",
    attested: true,
    change: { kind: "release_purchase", month_id: 10, income_key: "abc", allocation_id: 1 },
  });
});
