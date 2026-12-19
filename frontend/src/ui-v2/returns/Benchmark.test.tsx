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

async function setup(post: () => Promise<Response>) {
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
  storeSeries(csv);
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
  fireEvent.click(screen.getByText("Сравнить"));
  await waitFor(() => expect(fetch).toHaveBeenCalledTimes(2));
  return fetch;
}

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
  fireEvent.click(screen.getByText("Удалить ряд MARKET"));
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
