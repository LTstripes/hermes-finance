import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";

import { payrollFixture } from "../test/monthSalaryTaxFixtures";
import { makeUiV2Checklist, makeUiV2Workflow } from "../test/uiV2Fixtures";
import { MonthSalaryTax } from "./MonthSalaryTax";
import { MonthOverview } from "./UiV2MonthOverview";

function setup({ overview = false, report = false } = {}) {
  const monthId = 91;
  const state = { data: payrollFixture(monthId), failed: false };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), "http://localhost");
      expect(init?.method).toBe("GET");
      expect(url.pathname).toBe(`/api/incomes/payroll/${monthId}`);
      return new Response(
        JSON.stringify(
          state.failed
            ? { error: { code: "unavailable", message: "Unavailable", details: [] } }
            : state.data,
        ),
        { status: state.failed ? 503 : 200 },
      );
    }),
  );
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const workflow = makeUiV2Workflow({ monthId });
  workflow.checklist = makeUiV2Checklist({ closed: true });
  const mount = () =>
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          {overview ? (
            <MonthOverview
              workflow={workflow}
              pathFor={(panel) => `/v2/close?month=${monthId}&panel=${panel}`}
            />
          ) : (
            <MonthSalaryTax monthId={monthId} view={report ? "report" : "overview"} />
          )}
        </MemoryRouter>
      </QueryClientProvider>,
    );
  return { state, data: state.data, client, mount };
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("read-only month salary tax", () => {
  it.each([false, true])(
    "separates saved facts, bank receipts and a model estimate in overview/report=%s",
    async (report) => {
      const { mount, data } = setup({ overview: !report, report });
      data.withheld.amount = "100000.01";
      data.payroll_check = "withheld_exceeds_gross";
      data.bank_salary = "85999.99";
      data.salary_net_basis = "bank_total_matches";
      data.year_basis = "needs_review";
      data.credits = [
        { day: "2031-05-10", kind: "salary", amount: "80000.00" },
        { day: "2031-05-11", kind: "vacation", amount: "5999.99" },
        { day: "2031-05-25", kind: "bonus", amount: "5000.00" },
      ];
      mount();
      const block = await screen.findByRole("region", { name: "Налог на зарплату" });
      expect(block).toHaveTextContent("До налога 100 000 ₽");
      expect(block).toHaveTextContent("Удержано по записи 100 000,01 ₽");
      expect(block).toHaveTextContent("Расчётный налог (13% + 15%) 14 000,01 ₽");
      expect(block).toHaveTextContent("На руки 85 999,99 ₽");
      expect(block).toHaveTextContent("Зачислено Сбером с отпускными 85 999,99 ₽");
      expect(block).toHaveTextContent("Отпускные 5 999,99 ₽");
      expect(block).toHaveTextContent("Обычная премия 5 000 ₽");
      expect(within(block).getAllByText(/удержано больше/)).toHaveLength(1);
      expect(block).toHaveTextContent("Банк подтверждает только сумму на руки.");
      expect(block).toHaveTextContent("Годовая база может быть неполной");
      expect(block).not.toHaveTextContent("Выплата отличается");
      if (!report)
        expect(block.closest("li")).toContainElement(
          screen.getByRole("link", { name: /Зарплата и другие доходы/ }),
        );
    },
  );

  it.each(["87500.00", "84999.98"])(
    "explains a material net difference once (%s)",
    async (amount) => {
      const { mount, data } = setup();
      data.net.amount = amount;
      mount();
      const block = await screen.findByRole("region", { name: "Налог на зарплату" });
      expect(within(block).getAllByText(/Выплата отличается/)).toHaveLength(1);
      expect(block).toHaveTextContent("по расчёту — 85 999,99 ₽.");
    },
  );

  it.each(["86000.00", "86999.99", "84999.99"])(
    "keeps a difference up to 1 000 ₽ quiet (actual %s)",
    async (amount) => {
      const { mount, data } = setup();
      data.net.amount = amount;
      mount();
      const block = await screen.findByRole("region", { name: "Налог на зарплату" });
      expect(block).not.toHaveTextContent("Выплата отличается");
    },
  );

  it("keeps recorded amounts when history cannot support an estimate", async () => {
    const { mount, data } = setup();
    data.estimated_tax = data.estimated_net = null;
    data.rates_bps = [];
    data.withheld.state = "ambiguous_zero";
    data.withheld.amount = "0.00";
    data.payroll_check = "unverified";
    data.year_basis = "history_gap";
    mount();
    const block = await screen.findByRole("region", { name: "Налог на зарплату" });
    expect(block).toHaveTextContent("На руки 85 999,99 ₽");
    expect(block).toHaveTextContent("Удержано по записи 0 ₽ без подтверждения");
    expect(block).toHaveTextContent("Расчётный налог —");
    expect(block).toHaveTextContent("Годовая база неполна");
    expect(block).not.toHaveTextContent("Выплата отличается");
  });

  it("keeps known zero and an unavailable actual apart", async () => {
    const { mount, data } = setup();
    data.withheld = { ...data.withheld, amount: "0.00", state: "zero" };
    data.estimated_tax = "0.00";
    data.rates_bps = [];
    data.net = { ...data.net, amount: null, state: "missing" };
    data.payroll_check = "unavailable";
    mount();
    const block = await screen.findByRole("region", { name: "Налог на зарплату" });
    expect(block).toHaveTextContent("Расчётный налог 0 ₽");
    expect(block).toHaveTextContent("Удержано по записи 0 ₽");
    expect(block).not.toHaveTextContent("без подтверждения");
    expect(block).toHaveTextContent("На руки —");
    expect(block).not.toHaveTextContent("Выплата отличается");
  });

  it("does not create a salary block for missing or unconfirmed template facts", async () => {
    const { mount, data, client } = setup();
    data.gross =
      data.net =
      data.withheld =
        { amount: null, state: "missing", source: "salary_rows" };
    const view = mount();
    await waitFor(() => expect(client.isFetching()).toBe(0));
    expect(view.container).toBeEmptyDOMElement();
  });

  it("hides facts from the wrong month", async () => {
    const { mount, data } = setup();
    data.reporting_month_id = 92;
    mount();
    expect(await screen.findByText(/Сверка зарплаты недоступна/)).toBeVisible();
    expect(screen.queryByRole("region", { name: "Налог на зарплату" })).toBeNull();
  });

  it("hides stale values after a failed refetch", async () => {
    const { mount, state, client } = setup();
    mount();
    await screen.findByRole("region", { name: "Налог на зарплату" });
    state.failed = true;
    await client.invalidateQueries({ queryKey: ["payroll", 91] });
    expect(await screen.findByText(/Сверка зарплаты недоступна/)).toBeVisible();
    expect(screen.queryByRole("region", { name: "Налог на зарплату" })).toBeNull();
  });
});
