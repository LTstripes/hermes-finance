import { QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, it, expect, vi } from "vitest";
import {
  savedSeries,
  selectComparison,
  selectedComparison,
  storeSeries,
} from "../../api/benchmark";
import { notifyApiWrite } from "../../api/client";
import { createQueryClient } from "../../queryClient";
import { Benchmark } from "./Benchmark";

const series = "MARKET;Fixture;v1;RUB;total_return;net;after_costs";
const csv = series + "\ndate;level\n2030-01-31;100\n2031-01-31;110";
const result = {
  comparison: {
    series: { identifier: "MARKET" },
    start: "2030-01-31",
    end: "2031-01-31",
    actual_kopecks: "11000",
    promo_adjustment_kopecks: "0",
    adjusted_actual_kopecks: "11000",
    conditional_kopecks: "11000",
    actual_minus_conditional_kopecks: "0",
    actual_xirr: "0.1",
    conditional_xirr: "0.1",
    observations: [],
    reason_codes: [],
    actual_xirr_reasons: [],
    conditional_xirr_reasons: [],
  },
  revision: "rev",
};

afterEach(() => {
  cleanup();
  selectComparison(null);
  storeSeries("");
  vi.unstubAllGlobals();
});

async function setup(post: () => Promise<Response>, saved = true) {
  const accounts = [1, 2].map((id) => ({
    id,
    name: String(id),
    account_type: "brokerage",
    include_in_returns: true,
  }));
  const fetch = vi.fn((path: string) =>
    path === "/api/accounts" ? Promise.resolve(Response.json(accounts)) : post(),
  );
  vi.stubGlobal("fetch", fetch);
  if (saved) storeSeries(csv);
  render(
    <QueryClientProvider client={createQueryClient()}>
      <MemoryRouter>
        <Benchmark initialId={1} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByText("Сравнить счёт с индексом"));
  fireEvent.change(await screen.findByLabelText("Начальная оценка"), {
    target: { value: result.comparison.start },
  });
  fireEvent.change(screen.getByLabelText("Конечная оценка"), {
    target: { value: result.comparison.end },
  });
  if (saved) fireEvent.click(screen.getByText("Сравнить"));
  await waitFor(() => expect(fetch).toHaveBeenCalledTimes(2));
  return fetch;
}

it("checks only the chosen account and dates before a CSV, without selecting an export", async () => {
  const fetch = await setup(
    async () => Response.json({ reason_codes: ["opening_valuation"] }),
    false,
  );
  expect(fetch).toHaveBeenCalledWith(
    "/api/returns/benchmark/preview",
    expect.objectContaining({
      method: "POST",
      body: JSON.stringify({ account_id: 1, start: "2030-01-31", end: "2031-01-31" }),
    }),
  );
  expect(await screen.findByText(/Нет согласованной оценки.*31.01.2030/)).toBeInTheDocument();
  expect(screen.getByText("Сравнить")).toBeDisabled();
  expect(selectedComparison()).toBeNull();
  expect(savedSeries()).toBe("");
  fireEvent.change(screen.getByLabelText("Конечная оценка"), {
    target: { value: result.comparison.start },
  });
  expect(screen.queryByText(/Нет согласованной оценки/)).not.toBeInTheDocument();
  expect(fetch).toHaveBeenCalledTimes(2);
});

it("discards a late account check and refreshes after a write", async () => {
  let resolve!: (response: Response) => void;
  const fetch = await setup(
    () =>
      new Promise((response) => {
        resolve = response;
      }),
    false,
  );
  fetch.mockResolvedValueOnce(Response.json({ reason_codes: [] }));
  fireEvent.change(screen.getByLabelText("Счёт для сравнения"), { target: { value: "2" } });
  expect(await screen.findByText(/Данных по счёту достаточно.*В CSV нужны/)).toBeInTheDocument();
  await act(async () => resolve(Response.json({ reason_codes: ["unresolved_cutoff_trade"] })));
  expect(screen.queryByText(/На границе периода/)).not.toBeInTheDocument();
  fetch.mockResolvedValueOnce(Response.json({ reason_codes: ["overlapping_trade_conflict"] }));
  act(() => notifyApiWrite("/api/accounts/2", "PUT"));
  expect(await screen.findByText(/Выписки расходятся/)).toBeInTheDocument();
  expect(screen.queryByText(/Данных по счёту достаточно/)).not.toBeInTheDocument();
  expect(selectedComparison()).toBeNull();
});

it("lets the user retry a failed check before choosing a file", async () => {
  const fetch = await setup(async () => Response.json({}, { status: 500 }), false);
  fetch.mockResolvedValueOnce(
    Response.json({
      reason_codes: ["unresolved_cutoff_trade"],
      source: {
        statement_from: "2030-01-01",
        statement_to: "2030-01-31",
        event_date: "2030-01-30",
      },
    }),
  );
  fireEvent.click(await screen.findByText("Повторить проверку"));
  expect(await screen.findByText(/На границе периода/)).toHaveTextContent(
    "Дата 30.01.2030 · выписка 01.01.2030–31.01.2030.",
  );
  expect(fetch).toHaveBeenCalledTimes(3);
});

it("still requires an exact index level after a successful account check", async () => {
  const fetch = await setup(async () => Response.json({ reason_codes: [] }), false);
  expect(await screen.findByText(/Данных по счёту достаточно/)).toBeInTheDocument();
  fetch.mockResolvedValueOnce(
    Response.json({
      ...result,
      comparison: {
        ...result.comparison,
        conditional_kopecks: null,
        actual_minus_conditional_kopecks: null,
        actual_xirr: null,
        conditional_xirr: null,
        reason_codes: ["missing_level"],
        blocked_date: "2030-06-01",
      },
    }),
  );
  fireEvent.change(screen.getByLabelText("Выбрать CSV с уровнями индекса"), {
    target: { files: [{ name: "index.csv", size: csv.length, text: async () => csv }] },
  });
  fireEvent.click(screen.getByText("Загрузить и сравнить"));
  expect(await screen.findByText(/Нет уровня индекса на 01\.06\.2030/)).toBeInTheDocument();
  expect(screen.queryByText(/Данных по счёту достаточно/)).not.toBeInTheDocument();
  expect(screen.queryByText("Счёт минус индекс")).not.toBeInTheDocument();
});

it("retains zero difference, keeps a validated series on bad replacement and clears export on delete", async () => {
  const fetch = await setup(async () => Response.json(result));
  expect(await screen.findByText("Счёт минус индекс")).toBeInTheDocument();
  expect(selectedComparison()?.selection).toMatchObject({ account_id: 1, csv, revision: "rev" });
  fetch.mockResolvedValueOnce(Response.json({}, { status: 422 }));
  fireEvent.change(screen.getByLabelText("Заменить CSV"), {
    target: { files: [{ size: 3, text: async () => "bad" }] },
  });
  fireEvent.click(screen.getByText("Загрузить и сравнить"));
  expect(await screen.findByRole("alert")).toHaveTextContent("Сохранённый ряд не изменился");
  expect(savedSeries()).toBe(csv);
  fetch.mockResolvedValueOnce(Response.json({ reason_codes: [] }));
  fireEvent.click(screen.getByText("Удалить ряд MARKET"));
  expect(await screen.findByText(/Данных по счёту достаточно/)).toBeInTheDocument();
  expect(savedSeries()).toBe("");
  expect(selectedComparison()).toBeNull();
});

it("does not use a late result for another account", async () => {
  let resolve!: (response: Response) => void;
  await setup(
    () =>
      new Promise((response) => {
        resolve = response;
      }),
  );
  fireEvent.change(screen.getByLabelText("Счёт для сравнения"), { target: { value: "2" } });
  await act(async () => resolve(Response.json(result)));
  expect(screen.queryByText("Счёт минус индекс")).not.toBeInTheDocument();
  expect(selectedComparison()).toBeNull();
});

it("separates the reported closing account value from the comparison without the promo gift", async () => {
  await setup(async () =>
    Response.json({
      ...result,
      comparison: {
        ...result.comparison,
        actual_kopecks: "11000",
        promo_adjustment_kopecks: "-1000",
        adjusted_actual_kopecks: "10000",
        conditional_kopecks: "10000",
        actual_xirr: "0",
        conditional_xirr: "0",
      },
    }),
  );
  const heading = await screen.findByText("Счёт без подарка");
  expect(heading.parentElement?.querySelector("strong")).toHaveTextContent("100 ₽");
  expect(screen.getByText(/На конец по выписке/)).toHaveTextContent(
    "На конец по выписке 110 ₽ · поправка за подарок −10 ₽",
  );
  expect(screen.getByText("Счёт без подарка минус индекс").parentElement).toHaveTextContent("0 ₽");
});
