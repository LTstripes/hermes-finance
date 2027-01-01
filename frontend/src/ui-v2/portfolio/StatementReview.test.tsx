import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { StatementReview } from "./StatementReview";

const jan = { start: "2029-12-31", end: "2030-01-31", label: "Январь" };
const feb = { start: jan.end, end: "2030-02-28", label: "Февраль" };
const difference = {
  previous_closing_delta_kopecks: "-172",
  previous_pnl_delta_kopecks: "-172",
  closing_delta_kopecks: "0",
  pnl_delta_kopecks: "172",
  trades: [
    {
      isin: "RU000A000000",
      quantity: "2",
      trade_date: "2030-01-31",
      settlement_date: "2030-02-01",
      market_value_kopecks: "22000",
      trade_amount_kopecks: "21828",
      fee_kopecks: "125",
    },
  ],
};
const syntheticFingerprint = "a".repeat(64);

function preview() {
  return {
    start: feb.start,
    end: feb.end,
    can_confirm: true,
    can_revoke: false,
    needs_xml: true,
    token: syntheticFingerprint,
    reason: null,
    rows: [1, 2].map((id) => ({
      ...feb,
      account_id: id,
      label: id === 1 ? "Первый" : "Второй",
      documents: 1,
      confirmed: false,
      reason: null,
      opening_kopecks: "10000",
      closing_kopecks: "10500",
      difference: id === 1 ? difference : null,
    })),
  };
}
function show() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <StatementReview accounts={[1, 2]} periods={[jan, feb]} />
    </QueryClientProvider>,
  );
}
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("requires two independent choices on matching evidence and discards both on conflict", async () => {
  const writes: unknown[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (_: string, init: RequestInit) => {
      if (init.method === "POST") {
        writes.push(JSON.parse(String(init.body)));
        return Response.json({}, { status: 409 });
      }
      return Response.json(preview());
    }),
  );
  show();
  expect(fetch).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText(/Проверить точную TWRR/));
  const button = await screen.findByRole("button", { name: "Подтвердить период" });
  expect(screen.getByText(/RU000A000000/)).toHaveTextContent("01.02.2030");
  expect(screen.getByText(/Разница XML/)).toHaveTextContent(/1,72/);
  expect(button).toBeDisabled();
  fireEvent.click(screen.getByRole("checkbox", { name: /Каждый выбранный/ }));
  expect(button).toBeDisabled();
  fireEvent.click(screen.getByRole("checkbox", { name: /Разницу с PDF/ }));
  fireEvent.click(button);
  expect(await screen.findByRole("alert")).toHaveTextContent("Не удалось сохранить");
  expect(writes).toEqual([
    {
      start: feb.start,
      end: feb.end,
      account_id: null,
      action: "confirm",
      token: preview().token,
      continuous_no_crossings: true,
      approve_xml: true,
    },
  ]);
  fireEvent.click(screen.getByRole("button", { name: "Проверить заново" }));
  expect(await screen.findByRole("button", { name: "Подтвердить период" })).toBeDisabled();
  for (const box of screen.getAllByRole("checkbox")) expect(box).not.toBeChecked();
});

it("never accepts an answer for a different period or missing account", async () => {
  const mock = vi
    .fn()
    .mockImplementationOnce(async () => Response.json(preview()))
    .mockImplementationOnce(async () => Response.json(preview()))
    .mockImplementationOnce(async () =>
      Response.json({ ...preview(), start: jan.start, rows: preview().rows.slice(1) }),
    );
  vi.stubGlobal("fetch", mock);
  show();
  fireEvent.click(screen.getByText(/Проверить точную TWRR/));
  fireEvent.click(await screen.findByRole("checkbox", { name: /Каждый выбранный/ }));
  fireEvent.change(screen.getByLabelText("С месяца"), { target: { value: "0" } });
  fireEvent.click(await screen.findByRole("button", { name: "Повторить сверку" }));
  expect(await screen.findByRole("button", { name: "Повторить сверку" })).toBeEnabled();
  expect(screen.queryByRole("checkbox")).toBeNull();
  expect(mock).toHaveBeenCalledTimes(3);
});
