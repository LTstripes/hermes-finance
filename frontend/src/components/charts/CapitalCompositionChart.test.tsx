import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import type { CapitalCompositionPoint } from "../../api/types";
import { buildCapitalCompositionSeries } from "../../lib/capitalComposition";
import { rub } from "../../lib/money";
import { CapitalCompositionChart, CapitalCompositionTooltip } from "./CapitalCompositionChart";

vi.mock("../../api/accounts", () => ({
  listAccounts: vi.fn().mockResolvedValue([{ id: 2, name: "Синтетический счёт" }]),
}));

vi.mock("recharts", async (importOriginal) => {
  const actual = await importOriginal<typeof import("recharts")>();
  return {
    ...actual,
    ResponsiveContainer: ({ children }: { children: React.ReactNode }) => (
      <div style={{ height: 360, width: 600 }}>{children}</div>
    ),
  };
});

function point(month: number): CapitalCompositionPoint {
  return {
    reporting_month_id: month,
    year: 2031,
    month,
    snapshot_date: `2031-${String(month).padStart(2, "0")}-28`,
    allocation: [
      { asset_class: "cash", amount: rub("100.00") },
      { asset_class: "deposits", amount: rub("300.00") },
      { asset_class: "stocks", amount: rub("100.00") },
      { asset_class: "bonds", amount: rub("0.00") },
      { asset_class: "gold_other", amount: rub("0.00") },
    ],
    liquid_assets_total: rub("500.00"),
    included_debts: rub("50.00"),
    liquid_capital_net: rub("450.00"),
    linked_pair_assets: rub("0.00"),
    linked_pair_debts: rub("0.00"),
    linked_pair_net_contribution: rub("0.00"),
  };
}

describe("CapitalCompositionChart", () => {
  it("renders the primary composition region and explicit gap note", () => {
    render(
      <CapitalCompositionChart
        assetClasses={["cash", "deposits", "stocks", "bonds", "gold_other"]}
        mode="amount"
        points={[point(1), point(3)]}
      />,
    );

    expect(
      screen.getByRole("region", { name: "Состав ликвидных активов по закрытым месяцам" }),
    ).toBeInTheDocument();
    expect(screen.getByText(/Пропуски означают неизвестную историю/)).toBeInTheDocument();
  });

  it("follows the chart window and mode, preserving gaps, coverage, debts and zeroes", async () => {
    const user = userEvent.setup();
    const zero = {
      ...point(3),
      allocation: [],
      liquid_assets_total: rub("0.00"),
      liquid_capital_net: rub("-50.00"),
    };
    const partial = point(4);
    partial.portfolio_source_coverage = {
      status: "partial",
      reason_codes: [],
      missing_account_ids: [],
    };
    const missing = point(5);
    missing.portfolio_source_coverage = {
      status: "unavailable",
      reason_codes: [],
      missing_account_ids: [],
    };
    const chart = (mode: "amount" | "share", points: CapitalCompositionPoint[]) => (
      <CapitalCompositionChart
        showTable
        assetClasses={["cash", "stocks", "deposits"]}
        mode={mode}
        points={points}
      />
    );
    const { rerender } = render(chart("amount", [point(1), zero, partial, missing]));
    await user.click(screen.getByText("Таблица по месяцам"));
    expect(await screen.findByRole("table", { name: "Состав по месяцам, ₽" })).toBeVisible();
    expect(screen.getByRole("row", { name: /Пропуск/ })).toHaveTextContent("Нет данных");
    const values = (month: RegExp) =>
      within(screen.getByRole("row", { name: month }))
        .getAllByRole("cell")
        .map((cell) => cell.textContent?.replaceAll(" ", " "));
    expect(values(/Март/)).toEqual(["0 ₽", "0 ₽", "0 ₽", "0 ₽", "−50 ₽", "50 ₽"]);
    expect(screen.getByRole("row", { name: /Апрель/ })).toHaveTextContent("Покрытие частичное");
    expect(values(/Апрель/)).toEqual(["100 ₽", "100 ₽", "300 ₽", "500 ₽", "450 ₽", "50 ₽"]);
    expect(values(/Май/)).toEqual(["—", "—", "—", "—", "—", "—"]);
    rerender(chart("share", [zero, partial, missing]));
    expect(screen.queryByText("Пропуск")).toBeNull();
    expect(values(/Март/)).toEqual(["—", "—", "—", "—", "—", "50 ₽"]);
    expect(values(/Апрель/)).toEqual(["20,0%", "20,0%", "60,0%", "100,0%", "90,0%", "50 ₽"]);
    await user.click(screen.getByText("Таблица по месяцам"));
    await waitFor(() => expect(screen.queryByRole("table")).toBeNull());
  });

  it("renders an empty state when the API has no closed points", () => {
    render(<CapitalCompositionChart assetClasses={[]} mode="share" points={[]} />);

    expect(screen.getByText("Нет закрытых месяцев")).toBeInTheDocument();
  });

  it("shows the month breakdown and separate net/debt values in the tooltip", () => {
    const datum = buildCapitalCompositionSeries(
      [point(1)],
      ["cash", "deposits", "stocks", "bonds", "gold_other"],
    )[0];
    const tooltipProps = {
      active: true,
      assetClasses: ["cash", "deposits", "stocks", "bonds", "gold_other"],
      mode: "amount" as const,
      payload: [{ payload: datum }],
    } as unknown as Parameters<typeof CapitalCompositionTooltip>[0];
    const { container } = render(<CapitalCompositionTooltip {...tooltipProps} />);

    expect(container.querySelector(".composition-tooltip > strong")?.textContent).toContain(
      "Январь",
    );
    expect(screen.getByText("Всего активов")).toBeInTheDocument();
    expect(screen.getByText("Капитал нетто")).toBeInTheDocument();
    expect(screen.getByText("Включённые долги")).toBeInTheDocument();
    expect(screen.getByText("Деньги")).toBeInTheDocument();
    expect(screen.getByText("Золото")).toBeInTheDocument();
    expect(screen.queryByText("Наличные")).not.toBeInTheDocument();
    expect(screen.queryByText("Золото и прочее")).not.toBeInTheDocument();
  });

  it("shows the missing account in the history tooltip", async () => {
    const partial = point(1);
    partial.portfolio_source_coverage = {
      status: "partial",
      reason_codes: ["active_account_snapshot_missing"],
      missing_account_ids: [2],
    };
    const datum = buildCapitalCompositionSeries(
      [partial],
      ["cash", "deposits", "stocks", "bonds", "gold_other"],
    )[0];
    render(
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <CapitalCompositionTooltip
          {...({ active: true, payload: [{ payload: datum }] } as unknown as Parameters<
            typeof CapitalCompositionTooltip
          >[0])}
          assetClasses={["cash", "deposits", "stocks", "bonds", "gold_other"]}
          mode="amount"
          points={[partial]}
        />
      </QueryClientProvider>,
    );
    expect(screen.getByText("Капитал нетто")).toBeVisible();
    await waitFor(() =>
      expect(screen.getByTestId("portfolio-coverage-note")).toHaveTextContent(
        "Частично: нет снимка счёта: Синтетический счёт",
      ),
    );
  });
});
