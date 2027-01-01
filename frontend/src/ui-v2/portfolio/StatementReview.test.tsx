import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, expect, it, vi } from "vitest";
import { createQueryClient } from "../../queryClient";
import { UiV2Shell } from "../UiV2Shell";
import { StatementCalendar } from "./StatementCalendar";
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

it.each([409, 500, "lost", 200])(
  "rereads calendar and review without replaying a revoke (%s) in the live shell",
  async (status) => {
    const client = createQueryClient();
    const key = ["returns", "statement-periods", feb.end];
    const reviews: string[] = [];
    let posts = 0;
    let calendars = 0;
    vi.stubGlobal("fetch", async (input: string, init: RequestInit) => {
      const url = new URL(input, "http://localhost");
      if (url.pathname.endsWith("/review")) {
        if (init.method === "POST") {
          posts++;
          if (status === "lost") throw new Error("lost response");
          return Response.json({}, { status: Number(status) });
        }
        const start = url.searchParams.get("start");
        reviews.push(String(start));
        const body = preview();
        return Response.json({
          ...body,
          start,
          can_confirm: !!posts,
          can_revoke: !posts,
          rows: body.rows.map((row) => ({ ...row, confirmed: !posts })),
        });
      }
      if (!url.pathname.endsWith("/statement-periods")) return Response.json([]);
      calendars++;
      const rows = [
        { ...jan, end: feb.end, kind: "year" },
        { ...jan, kind: "month" },
        { ...feb, kind: "month" },
      ].map((p) => ({
        ...p,
        estimate: {
          status: "estimated",
          value: "0.02",
          pnl_kopecks: "200",
          warnings: [],
          flow_dates: [],
        },
        exact_twrr:
          posts || p.kind === "year"
            ? null
            : { basis: "statement_no_external_flows_xml", value: "0.025" },
      }));
      return Response.json({
        end: feb.end,
        groups: [
          { account_ids: [1, 2], label: "Вместе", rows, longest_confirmed: posts ? null : rows[1] },
        ],
      });
    });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={["/v2/returns?statement_year=1"]}>
          <UiV2Shell active="returns" loadMonthStatus={false} header={<h1>Портфель</h1>}>
            <StatementCalendar end={feb.end} back="/v2/returns" />
          </UiV2Shell>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    await screen.findByRole("columnheader", { name: "Точная TWRR" });
    // In the quarterly view only the separate longest period is marked with an asterisk.
    expect(screen.getByText(/После сверки расхождения с PDF/)).toBeVisible();
    fireEvent.click(screen.getByText(/Проверить точную TWRR/));
    await screen.findByRole("button", { name: "Отозвать подтверждение" });
    fireEvent.change(screen.getByLabelText("С месяца"), { target: { value: "0" } });
    fireEvent.click(await screen.findByRole("button", { name: "Отозвать подтверждение" }));
    fireEvent.click(screen.getByRole("button", { name: "Да, отозвать" }));
    if (status !== 200) {
      const retry = await screen.findByRole("button", { name: "Проверить заново" });
      expect(screen.getByRole("alert")).toHaveTextContent(
        status === 409 ? /изменились/ : /сохранилось ли/,
      );
      expect(screen.queryByText(/Нет связанных брокерских счетов/)).toBeNull();
      expect(screen.queryByRole("columnheader", { name: "Точная TWRR" })).toBeNull();
      expect(calendars).toBe(2);
      expect(reviews).toEqual([feb.start, jan.start, jan.start]);
      fireEvent.click(retry);
    }
    expect(await screen.findByRole("button", { name: "Подтвердить период" })).toBeDisabled();
    expect(screen.getByLabelText("С месяца")).toHaveValue("0");
    expect(screen.getByLabelText("По месяц")).toHaveValue("1");
    expect(screen.queryByText(/После сверки расхождения с PDF/)).toBeNull();
    expect(screen.queryByText(/Самый длинный подтверждённый/)).toBeNull();
    expect(screen.queryByRole("columnheader", { name: "Точная TWRR" })).toBeNull();
    expect(client.getQueryData(key)).toMatchObject({
      groups: [{ rows: [{ exact_twrr: null }, { exact_twrr: null }, { exact_twrr: null }] }],
    });
    expect(calendars).toBe(status === 200 ? 2 : 3);
    expect(reviews.at(-1)).toBe(jan.start);
    expect(posts).toBe(1);
    for (const box of screen.getAllByRole("checkbox")) expect(box).not.toBeChecked();
  },
);
