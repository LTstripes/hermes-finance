import { QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, expect, it, vi } from "vitest";
import { createQueryClient } from "../queryClient";
import { FlowReview } from "./FlowReview";
import type { FlowReview as Data } from "../api/flowReview";

const start = "2030-10-31";
const end = "2030-11-30";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("separates acceptance on the account from the portfolio, and rereads a previewed decision", async () => {
  const saved = vi.fn();
  const incoming = {
    flow_id: "source",
    day: "2030-11-01",
    amount_kopecks: "1234",
    direction: "contribution",
    account_id: 1,
    source: "statement",
    material: "binding",
    scope: "unresolved",
    candidates: [
      {
        bank_id: 5,
        bank: "alfa_csv",
        day: "2030-11-01",
        operation_day: null,
        direction: "contribution",
        amount_kopecks: "1234",
        purpose: "Оплата",
        eligible: false,
        reason: "different_purpose",
      },
      {
        bank_id: 6,
        bank: "sber_pdf",
        day: "2030-11-01",
        operation_day: null,
        direction: "contribution",
        amount_kopecks: "1234",
        purpose: "На ИИС",
        eligible: true,
        reason: null,
      },
    ],
  };
  const data: Data = {
    start,
    end,
    account_id: null,
    accounts: [
      {
        name: "Синтетика",
        account_id: 1,
        account_type: "iis",
        status: "hidden",
        included: true,
        gap: false,
        changed: false,
        periods: [],
      },
    ],
    months: [
      {
        month_id: 8,
        period: "2030-11",
        closed: false,
        pending: 1,
        incomplete: 0,
        unmatched_bank: [],
        accounts: [
          {
            account_id: 1,
            document: "reconciled",
            cash: "complete",
            cash_source: "statement",
            in_kind: "zero",
            portfolio_cash: "unknown",
            contributions_kopecks: "1234",
            withdrawals_kopecks: "0",
            statement_top_ups_kopecks: "1234",
            portfolio_contributions_kopecks: null,
            portfolio_withdrawals_kopecks: null,
            events: [incoming],
            details: [],
          },
        ],
      },
    ],
    groups: [],
    positions: [],
    longest: null,
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit) => {
      if (url.endsWith("/preview"))
        return Response.json({ confirmation_digest: "preview", blockers: [] });
      if (url.endsWith("/apply")) {
        saved(JSON.parse(String(init.body)));
        incoming.scope = "outside";
        return Response.json({ saved: true });
      }
      return Response.json(data);
    }),
  );
  render(
    <QueryClientProvider client={createQueryClient()}>
      <MemoryRouter initialEntries={["/#funding-review"]}>
        <FlowReview
          context={{ start, end, scope: "portfolio", accountId: null, view: "accounts" }}
          onDates={vi.fn()}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  fireEvent.click(await screen.findByText("2030-11"));
  expect(screen.getByText(/другое назначение/)).toBeInTheDocument();
  expect(screen.queryByRole("option", { name: /Оплата/ })).toBeNull();
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "6" } });
  fireEvent.click(screen.getByRole("button", { name: "Предпросмотр" }));
  const confirm = await screen.findByRole("button", { name: "Подтвердить и сохранить" });
  expect(saved).not.toHaveBeenCalled();
  fireEvent.click(confirm);
  await waitFor(() => expect(saved).toHaveBeenCalledTimes(1));
  expect(saved.mock.calls[0][0]).toMatchObject({
    confirmation_digest: "preview",
    attested: true,
    change: { links: [{ bank_id: 6, role: "outside", flow_id: "source", material: "binding" }] },
  });
  expect(await screen.findByText(/внешний поток портфеля/)).toBeInTheDocument();
});
