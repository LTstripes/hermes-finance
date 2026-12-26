import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";

import * as growthApi from "../api/capitalGrowth";
import type { MonthCloseWorkflow } from "../api/monthCloseWorkflow";
import {
  INCOMPLETE_MONTH_COPY,
  SAVED_FILES_NOT_ACCEPTED_COPY,
} from "../components/month-close/ownerCopy";
import { createQueryClient, queryKeys } from "../queryClient";
import {
  makeUiV2Checklist,
  makeUiV2Debts,
  makeUiV2Properties,
  makeUiV2Workflow,
} from "../test/uiV2Fixtures";
import {
  isIncompleteMonthDraft,
  MonthKpis,
  MonthOverview,
  MonthStepStrip,
} from "./UiV2MonthOverview";

const pathFor = (panel: string) => `/v2/close?month=12&panel=${panel}`;

// Salary API reads and real overview placement are covered in MonthSalaryTax.test.tsx.
vi.mock("./MonthSalaryTax", () => ({ MonthSalaryTax: () => null }));

function overviewClient(id: number) {
  const client = createQueryClient();
  client.setQueryData(queryKeys.debts(id), makeUiV2Debts({ linkedOnly: true }));
  client.setQueryData(queryKeys.properties(id), makeUiV2Properties());
  return client;
}

function renderOverview(workflow: MonthCloseWorkflow, client = overviewClient(workflow.month.id)) {
  return render(
    <MemoryRouter>
      <MonthOverview pathFor={pathFor} workflow={workflow} />
    </MemoryRouter>,
    {
      wrapper: ({ children }) => (
        <QueryClientProvider client={client}>{children}</QueryClientProvider>
      ),
    },
  );
}

afterEach(cleanup);

describe("Month overview (#1079 stage 2)", () => {
  it("reads savings on demand and discards a late response after changing month", async () => {
    const previous = makeUiV2Workflow({ monthId: 90 });
    const current = makeUiV2Workflow({ monthId: 91 });
    const client = overviewClient(91);
    client.setQueryData(queryKeys.debts(90), []);
    client.setQueryData(queryKeys.properties(90), []);
    client.setQueryData([...queryKeys.closedReportComparison, "growth-history", 91], {
      reporting_month_id: 91,
      points: [],
    });
    let resolve!: (growth: growthApi.CapitalGrowth) => void;
    const pending = new Promise<growthApi.CapitalGrowth>((done) => {
      resolve = done;
    });
    const get = vi.spyOn(growthApi, "getCapitalGrowth").mockReturnValue(pending);
    try {
      const view = renderOverview(previous, client);
      expect(get).not.toHaveBeenCalled();
      fireEvent.click(screen.getByText("Изменение капитала за месяц"));
      expect(await screen.findByText("Уточняем доходы и расходы…")).toBeVisible();
      expect(get).toHaveBeenCalledWith(90, expect.any(AbortSignal));
      view.rerender(
        <MemoryRouter>
          <MonthOverview pathFor={pathFor} workflow={current} />
        </MemoryRouter>,
      );
      expect(get.mock.calls[0][1].aborted).toBe(true);
      fireEvent.click(screen.getByText("Изменение капитала за месяц"));
      expect(await screen.findByText(/Для разбивки нужны снимки/)).toBeVisible();
      await act(async () => {
        resolve({
          reporting_month_id: 90,
          points: [],
          windows: [],
          boundary: "first_snapshot",
          comparable_months: 0,
        });
      });
      expect(screen.queryByText(/Данные месяца изменились/)).toBeNull();
      expect(screen.getByRole("link", { name: "Изменение в Портфеле →" })).toHaveAttribute(
        "href",
        "/v2/capital?month=91#capital-change-title",
      );
    } finally {
      get.mockRestore();
    }
  });

  it("distinguishes a zero card from the mortgage balance, payment and property value", () => {
    const workflow = makeUiV2Workflow({ monthId: 91 });
    workflow.checklist = makeUiV2Checklist({ closed: true });
    if (!workflow.final_review.available) throw new Error("Review missing");
    const client = overviewClient(91);
    const cards = makeUiV2Debts({ linkedOnly: true });
    cards[0].current_balance.amount = "0.00";
    workflow.final_review.debts_and_property.debt_total = cards[0].current_balance;
    client.setQueryData(queryKeys.debts(91), cards);
    renderOverview(workflow, client);
    const row = screen.getByRole("link", { name: /Долги, кредитка/ });
    expect(row).toHaveTextContent("Долг по кредитке 0 ₽");
    expect(row).not.toHaveTextContent(/недвижимость\s*0/);
    expect(row).toHaveTextContent("Остаток ипотеки 1 700 000 ₽");
    expect(row).toHaveTextContent("Платёж по договору 45 000 ₽");
    expect(row).toHaveTextContent("Стоимость недвижимости 3 500 000 ₽");
  });

  it("keeps other debts separate and refuses a payment from a different report", () => {
    const workflow = makeUiV2Workflow({ monthId: 91 });
    workflow.checklist = makeUiV2Checklist({ closed: true });
    if (!workflow.final_review.available) throw new Error("Review missing");
    const client = overviewClient(91);
    const debts = makeUiV2Debts();
    debts[0].current_balance.amount = "0.00";
    workflow.final_review.debts_and_property.debt_total = debts[1].current_balance;
    workflow.final_review.debts_and_property.debt_row_count = 2;
    client.setQueryData(queryKeys.debts(91), debts);
    client.setQueryData(queryKeys.properties(91), [
      { ...makeUiV2Properties()[0], reporting_month_id: 99 },
    ]);
    renderOverview(workflow, client);
    const row = screen.getByRole("link", { name: /Долги, кредитка/ });
    expect(row).toHaveTextContent("Долги без ипотеки 120 000 ₽");
    expect(row).toHaveTextContent("Из них по кредитке 0 ₽");
    expect(row).toHaveTextContent("Платёж по договору —");
    expect(row).not.toHaveTextContent("45 000 ₽");
  });

  it.each([null, "0.00", "0.01"])(
    "shows backend monthly securities result %s without replacing unknown with zero",
    (amount) => {
      const workflow = makeUiV2Workflow();
      workflow.checklist = makeUiV2Checklist();
      workflow.checklist.securities_result = {
        amount: amount === null ? null : { amount, currency: "RUB" },
        period_start: "2031-07-31",
        as_of: "2031-08-31",
        status: amount === null ? "unavailable" : "partial",
        reason_codes: [],
        included_count: amount === null ? 0 : 1,
        total_count: 2,
      };
      render(<MonthKpis workflow={workflow} />);
      const tile = screen.getByText("Результат бумаг за месяц").closest("div") as HTMLElement;
      expect(tile).toHaveTextContent(
        amount === null ? "недостаточно данных за месяц" : "известная часть",
      );
      expect(tile).toHaveTextContent(amount === null ? "—" : amount === "0.00" ? "0" : "0,01");
    },
  );
  it("uses the deduplicated backend remarks in the closed warning total", () => {
    const workflow = makeUiV2Workflow();
    workflow.month.status = "closed";
    workflow.checklist = makeUiV2Checklist({ closed: true, attention: true });
    workflow.checklist.remark_count = 3;
    workflow.checklist.remarks = [
      { severity: "hard_blocker", code: "same", message: "First", context: {} },
      { severity: "hard_blocker", code: "blocker", message: "Second", context: {} },
      { severity: "warning", code: "warning", message: "Third", context: {} },
    ];
    const positions = workflow.checklist.steps.find((step) => step.id === "positions");
    if (!positions) throw new Error("Fixture missing");
    positions.remark_count = 3;
    positions.attention_count = 99;
    renderOverview(workflow);
    expect(screen.getByText("Закрыт с замечаниями: 3")).toBeVisible();
    expect(screen.getByRole("link", { name: /Счета и позиции.*3\sзамечания/ })).toBeVisible();
    expect(screen.queryByText(/99/)).toBeNull();
  });
  it.each(["done", "attention", "empty"] as const)(
    "marks copied amounts independently of the %s checklist state, only in drafts",
    (state) => {
      const workflow = makeUiV2Workflow();
      workflow.checklist = makeUiV2Checklist();
      const income = workflow.checklist.steps.find((step) => step.id === "income");
      if (!income) throw new Error("Fixture missing");
      income.state = state;
      income.has_templates = true;
      income.figure = {
        kind: "money",
        amount: { amount: "0.01", currency: "RUB" },
        day: null,
        count: null,
      };
      const view = renderOverview(workflow);
      const row = within(screen.getByRole("navigation", { name: "Разделы месяца" })).getByRole(
        "link",
        { name: /Зарплата и другие доходы.*Перенесено/ },
      );
      expect(row.querySelector('[data-unconfirmed="true"]')).toHaveAttribute(
        "title",
        "0,01\u00a0₽",
      );
      workflow.month.status = "closed";
      view.rerender(
        <MemoryRouter>
          <MonthOverview pathFor={pathFor} workflow={workflow} />
        </MemoryRouter>,
      );
      expect(view.container.querySelector('[data-unconfirmed="true"]')).toBeNull();
      expect(screen.queryByText(/Перенесено из другого месяца/)).toBeNull();
    },
  );
  it.each(["overview", "close"] as const)(
    "hides incomplete draft comparisons in %s KPIs",
    (variant) => {
      const workflow = makeUiV2Workflow();
      workflow.checklist = makeUiV2Checklist();
      const brokers = workflow.checklist.steps.find((step) => step.id === "brokers");
      if (!brokers || !workflow.final_review.available) throw new Error("Fixture missing");
      brokers.state = "empty";
      workflow.final_review.kpis.liquid_capital_delta = { amount: "-123.00", currency: "RUB" };
      workflow.final_review.kpis.passive_income_delta = { amount: "-45.00", currency: "RUB" };
      const view = render(<MonthKpis workflow={workflow} variant={variant} />);
      expect(view.container).toHaveTextContent("неполный · без брокерских счетов");
      expect(view.container).not.toHaveTextContent(/за месяц|к прошлому месяцу|%/);
      for (const label of ["Пассивный доход", "Покрытие расходов"]) {
        const tile = screen.getByText(label).closest("div") as HTMLElement;
        expect(within(tile).getByText("—")).toBeVisible();
        expect(tile).toHaveTextContent("после загрузки выписок");
      }
      brokers.state = "done";
      view.rerender(<MonthKpis workflow={workflow} variant={variant} />);
      expect(view.container).not.toHaveTextContent("неполный · без брокерских счетов");
      expect(view.container).toHaveTextContent("к прошлому месяцу");
    },
  );

  it("keeps known capital and passive income without implying a loss on incomplete snapshots", () => {
    const workflow = makeUiV2Workflow();
    if (!workflow.final_review.available) throw new Error("Review missing");
    const { kpis } = workflow.final_review;
    kpis.liquid_capital_delta = { amount: "-123.00", currency: "RUB" };
    kpis.portfolio_source_coverage = {
      status: "partial",
      reason_codes: [],
      missing_account_ids: [],
    };
    const view = render(<MonthKpis workflow={workflow} />);
    expect(view.container).toHaveTextContent("известная часть капитала");
    expect(view.container).not.toHaveTextContent("−123 ₽");
    expect(view.container).toHaveTextContent("к прошлому месяцу");
  });

  it("uses only the explicit empty broker step in an open month", () => {
    const workflow = makeUiV2Workflow();
    expect(isIncompleteMonthDraft(workflow)).toBe(false);
    workflow.checklist = makeUiV2Checklist();
    const brokers = workflow.checklist.steps.find((step) => step.id === "brokers");
    if (!brokers) throw new Error("Fixture missing");
    for (const state of ["done", "attention", "optional"] as const) {
      brokers.state = state;
      expect(isIncompleteMonthDraft(workflow)).toBe(false);
    }
    brokers.state = "empty";
    expect(isIncompleteMonthDraft(workflow)).toBe(true);
    workflow.month.status = "closed";
    expect(isIncompleteMonthDraft(workflow)).toBe(false);
  });

  it("keeps Close available and links the remaining checklist steps", () => {
    const workflow = makeUiV2Workflow();
    workflow.checklist = makeUiV2Checklist();
    const brokers = workflow.checklist.steps.find((step) => step.id === "brokers");
    if (!brokers) throw new Error("Fixture missing");
    brokers.state = "empty";
    brokers.figure = { kind: "count", amount: null, day: null, count: 0 };
    workflow.checklist.expenses.mandatory_items = [];
    renderOverview(workflow);
    expect(screen.getByText(INCOMPLETE_MONTH_COPY)).toBeVisible();
    expect(screen.queryByRole("navigation", { name: "Что осталось" })).toBeNull();
    const filter = screen.getByRole("button", { name: "Только незавершённые · 4" });
    const nav = screen.getByRole("navigation", { name: "Разделы месяца" });
    fireEvent.click(filter);
    const links = within(nav).getAllByRole("link");
    expect(links.map((link) => link.getAttribute("href"))).toEqual([
      pathFor("income"),
      pathFor("budget"),
      pathFor("brokers"),
      pathFor("positions"),
      pathFor("close"),
    ]);
    fireEvent.click(filter);
    expect(within(nav).getAllByRole("link")).toHaveLength(10);
    expect(screen.getByRole("progressbar")).toHaveAttribute(
      "value",
      String(workflow.checklist.completed_count),
    );
    expect(screen.getByRole("link", { name: "Закрыть месяц" })).toHaveAttribute(
      "href",
      pathFor("close"),
    );
  });

  it("explains that saved broker files are not accepted into an otherwise empty month", () => {
    const workflow = makeUiV2Workflow();
    workflow.checklist = makeUiV2Checklist();
    const brokers = workflow.checklist.steps.find((step) => step.id === "brokers");
    if (!brokers) throw new Error("Fixture missing");
    brokers.state = "empty";
    brokers.figure = { kind: "count", amount: null, day: null, count: 2 };
    renderOverview(workflow);
    expect(screen.getByText(SAVED_FILES_NOT_ACCEPTED_COPY)).toBeVisible();
    expect(screen.queryByText(INCOMPLETE_MONTH_COPY)).toBeNull();
  });
  it("shows closed warnings once using the final review's existing findings", () => {
    const workflow = makeUiV2Workflow({ monthId: 91 });
    workflow.checklist = makeUiV2Checklist({ closed: true, attention: true });
    renderOverview(workflow);
    expect(screen.getAllByText("Закрыт с замечаниями: 2")).toHaveLength(1);
    expect(screen.queryByText(/из 10/)).toBeNull();
    expect(screen.queryByText(/есть замечания|замечание требует решения/)).toBeNull();
    expect(screen.getByRole("link", { name: "Итоги и замечания" })).toHaveAttribute(
      "href",
      pathFor("close"),
    );
  });

  it("rounds overview money and retains exact kopecks in titles", () => {
    const workflow = makeUiV2Workflow();
    if (!workflow.final_review.available) throw new Error("Review missing");
    workflow.final_review.kpis.liquid_capital_net = { amount: "1234.50", currency: "RUB" };
    workflow.final_review.kpis.portfolio_source_coverage = {
      status: "complete",
      reason_codes: [],
      missing_account_ids: [],
    };
    renderOverview(workflow);
    const figure = screen.getByTitle("1 234,50 ₽");
    expect(figure).toHaveTextContent("1 235 ₽");
  });
  it("leads with the month result and lists sections with state and key figure", () => {
    const workflow = makeUiV2Workflow();
    workflow.checklist = makeUiV2Checklist({ attention: true });
    renderOverview(workflow);

    const result = document.querySelector<HTMLElement>('dl[aria-label="Итог месяца"]');
    if (!result) throw new Error("Month result is missing");
    expect(within(result).getByText("Ликвидный капитал")).toBeVisible();
    expect(within(result).getByText("Покрытие расходов")).toBeVisible();

    const nav = screen.getByRole("navigation", { name: "Разделы месяца" });
    expect(within(nav).getAllByRole("link")).toHaveLength(10);
    expect(within(nav).getByRole("heading", { level: 2 })).toHaveTextContent("Что требует решения");
    expect(within(nav).getByText("Готово 4 из 9")).toBeVisible();

    const brokers = within(nav).getByRole("link", { name: /Брокерские выписки/ });
    expect(brokers).toHaveAccessibleName(/требует решения/);
    expect(brokers).toHaveTextContent("1 замечание требует решения");
    expect(brokers).toHaveTextContent("2 файла");

    const income = within(nav).getByRole("link", { name: /Зарплата и другие доходы/ });
    expect(income).toHaveTextContent("Не заполнено");
    // An empty section shows a dash, never a zero fact.
    expect(income).toHaveTextContent("—");
    expect(within(nav).getByRole("link", { name: /Комментарии/ })).toHaveTextContent(
      "Необязательно",
    );
    expect(within(nav).getByRole("link", { name: /Выплаты/ })).toHaveTextContent(
      "Ожидается ещё 4 выплаты",
    );

    expect(within(nav).getByRole("link", { name: "Закрыть месяц" })).toHaveAttribute(
      "href",
      pathFor("close"),
    );
  });

  it("shows missing capital snapshots as unknown rather than a zero sum", () => {
    const workflow = makeUiV2Workflow();
    if (!workflow.final_review.available) throw new Error("Synthetic review is missing");
    workflow.final_review.kpis = {
      ...workflow.final_review.kpis,
      liquid_capital_net: { amount: "0.00", currency: "RUB" },
      liquid_capital_delta: { amount: "-1000.00", currency: "RUB" },
      portfolio_source_coverage: {
        status: "unavailable",
        reason_codes: ["no_capital_snapshots"],
        missing_account_ids: [],
      },
    };
    renderOverview(workflow);
    const result = document.querySelector<HTMLElement>('dl[aria-label="Итог месяца"]');
    if (!result) throw new Error("Month result is missing");
    const capital = within(result).getByText("Ликвидный капитал").closest("div") as HTMLElement;
    expect(capital).toHaveTextContent("—");
    expect(capital).not.toHaveTextContent("0 ₽");
    expect(capital).not.toHaveTextContent("за месяц");
    expect(within(capital).getByTestId("portfolio-coverage-note")).toHaveTextContent(
      "Нет снимков капитала",
    );
  });

  it("shows mandatory expenses without any rows as not entered", () => {
    const workflow = makeUiV2Workflow();
    const checklist = makeUiV2Checklist();
    checklist.expenses = { ...checklist.expenses, mandatory_items: [] };
    workflow.checklist = checklist;
    renderOverview(workflow);
    const result = document.querySelector<HTMLElement>('dl[aria-label="Итог месяца"]');
    if (!result) throw new Error("Month result is missing");
    const expenses = within(result).getByText("Обязательные расходы").closest("div") as HTMLElement;
    expect(expenses).toHaveTextContent("—");
    expect(expenses).toHaveTextContent("не заполнено");
  });

  it("keeps the mandatory list equal to its total and shows other expenses once", () => {
    const workflow = makeUiV2Workflow();
    workflow.checklist = makeUiV2Checklist();
    renderOverview(workflow);
    const expenses = screen.getByRole("region", { name: "Обязательные расходы" });
    expect(within(expenses).getAllByRole("listitem")).toHaveLength(4);
    expect(within(expenses).getByText("Итого").parentElement).toHaveTextContent("61 200 ₽");
    expect(expenses).toHaveTextContent("Прочие расходы 4 300 ₽ в покрытие не входят.");
  });

  it("marks a closed month read-only and offers its review instead of Close", () => {
    const workflow = makeUiV2Workflow({ monthId: 91 });
    workflow.checklist = makeUiV2Checklist({ closed: true });
    renderOverview(workflow);
    const nav = screen.getByRole("navigation", { name: "Разделы месяца" });
    expect(within(nav).getAllByRole("heading", { level: 2 })).toHaveLength(3);
    expect(within(nav).queryByRole("heading", { level: 3 })).toBeNull();
    expect(within(nav).queryByRole("link", { name: "Закрыть месяц" })).toBeNull();
    expect(within(nav).getByRole("link", { name: "Итоги и замечания" })).toBeVisible();
    expect(screen.queryByText(/Прочие расходы/)).toBeNull();
  });

  it("still lists every section when an older backend sends no checklist", () => {
    const workflow = makeUiV2Workflow();
    delete workflow.checklist;
    renderOverview(workflow);
    const nav = screen.getByRole("navigation", { name: "Разделы месяца" });
    expect(within(nav).getAllByRole("link")).toHaveLength(10);
    expect(screen.queryByRole("region", { name: "Обязательные расходы" })).toBeNull();
  });

  it("marks the open section in the compact strip", () => {
    render(
      <MemoryRouter>
        <MonthStepStrip checklist={makeUiV2Checklist()} current="budget" pathFor={pathFor} />
      </MemoryRouter>,
    );
    const strip = screen.getByRole("navigation", { name: "Разделы месяца" });
    expect(within(strip).getByRole("link", { name: /Расходы и план/ })).toHaveAttribute(
      "aria-current",
      "page",
    );
  });

  it("uses completed marks without duplicated warnings for closed attention steps on overview and strip", () => {
    const workflow = makeUiV2Workflow({ monthId: 91 });
    workflow.checklist = makeUiV2Checklist({ attention: true });
    render(
      <QueryClientProvider client={overviewClient(workflow.month.id)}>
        <MemoryRouter>
          <MonthOverview workflow={workflow} pathFor={pathFor} />
          <MonthStepStrip checklist={workflow.checklist} closed current="close" pathFor={pathFor} />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    const brokers = screen.getAllByRole("link", { name: /Брокерские выписки/ });
    expect(brokers).toHaveLength(2);
    for (const link of brokers) {
      expect(link).not.toHaveAccessibleName(/есть замечания/);
      expect(link).toHaveAttribute("data-state", "noted");
      expect(link).not.toHaveTextContent("1 замечание");
      expect(link).not.toHaveTextContent(/!|требует решения|требуют решения/);
      expect(link.querySelector('[aria-hidden="true"]')).toHaveTextContent("·");
    }
  });

  it("shows only supplied deltas and preserves unknown and explicit zero in close tiles", () => {
    const workflow = makeUiV2Workflow();
    if (!workflow.final_review.available) throw new Error("Review missing");
    workflow.checklist = makeUiV2Checklist();
    workflow.final_review.kpis.liquid_capital_delta = null;
    workflow.final_review.kpis.passive_income_delta = { amount: "0.00", currency: "RUB" };
    workflow.final_review.investments.market_value = null;
    workflow.final_review.kpis.mandatory_expenses = { amount: "0.00", currency: "RUB" };
    const view = render(<MonthKpis workflow={workflow} variant="close" />);
    const kpis = screen.getByLabelText("Итоги месяца");
    expect(kpis).not.toHaveTextContent("за месяц");
    expect(kpis).toHaveTextContent("0 ₽ к прошлому месяцу");
    expect(within(kpis).getByText("Инвестиции").parentElement).toHaveTextContent("Недоступно");
    expect(within(kpis).getByText("Обязательные расходы").parentElement).toHaveTextContent("0 ₽");
    workflow.checklist.expenses.mandatory_items = [];
    view.rerender(<MonthKpis workflow={workflow} variant="close" />);
    expect(within(kpis).queryByText("Обязательные расходы")).toBeNull();
  });
});

it("keeps overview figures visible while monthly securities load and explains errors", async () => {
  let release: (() => void) | undefined;
  const pending = new Promise<void>((resolve) => {
    release = resolve;
  });
  const fetchMock = vi.fn(async () => {
    await pending;
    return new Response(
      JSON.stringify({ error: { code: "unavailable", message: "Unavailable", details: [] } }),
      { status: 503 },
    );
  });
  vi.stubGlobal("fetch", fetchMock);
  try {
    const workflow = makeUiV2Workflow();
    workflow.checklist = makeUiV2Checklist();
    workflow.checklist.has_statement_positions = true;
    render(
      <QueryClientProvider client={new QueryClient()}>
        <MonthKpis workflow={workflow} />
      </QueryClientProvider>,
    );
    expect(screen.getByText("Ликвидный капитал")).toBeVisible();
    expect(screen.getByText("…")).toBeVisible();
    release?.();
    expect(await screen.findByText("Не удалось загрузить результат")).toBeVisible();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  } finally {
    vi.unstubAllGlobals();
  }
});
