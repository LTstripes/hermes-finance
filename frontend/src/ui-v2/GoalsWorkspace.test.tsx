import { QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  createGoal,
  deleteGoal,
  type Goal,
  type GoalSummary,
  getGoalPlan,
  listGoalSummary,
  listGoals,
  updateGoal,
} from "../api/goals";
import { listMonths } from "../api/months";
import { createQueryClient } from "../queryClient";
import { GoalsWorkspace } from "./GoalsWorkspace";
import UiV2GoalsPage from "./UiV2GoalsPage";

vi.mock("../api/goals", () => ({
  getGoalPlan: vi.fn().mockResolvedValue({ status: "base_unavailable", coverage: "unavailable" }),
  createGoal: vi.fn(),
  deleteGoal: vi.fn(),
  listGoals: vi.fn(),
  listGoalSummary: vi.fn(),
  updateGoal: vi.fn(),
}));

vi.mock("../api/months", () => ({
  listMonths: vi.fn(),
}));

const mainGoal: Goal = {
  id: 1,
  name: "Пассивный доход",
  goal_type: "passive_income",
  target_value: { amount: "100000.00", currency: "RUB" },
  target_date: "2031-12-31",
  is_active: true,
  is_main: true,
  calculation_mode: "monthly_net_passive_income",
  notes: null,
};

const secondGoal: Goal = {
  id: 2,
  name: "Запасная цель",
  goal_type: "passive_income",
  target_value: { amount: "150000.00", currency: "RUB" },
  target_date: null,
  is_active: true,
  is_main: false,
  calculation_mode: "monthly_net_passive_income",
  notes: null,
};

const inactiveGoal: Goal = {
  id: 3,
  name: "Капитал потом",
  goal_type: "capital",
  target_value: { amount: "7000000.00", currency: "RUB" },
  target_date: null,
  is_active: false,
  is_main: false,
  calculation_mode: "liquid_capital_net",
  notes: null,
};

function withForecast(
  goal: Goal,
  progress: string | null,
  status = "not_projectable",
): GoalSummary {
  return {
    ...goal,
    achievement_forecast: {
      goal_id: goal.id,
      reporting_month_id: 11,
      as_of_date: "2031-02-28",
      method_version: "goal_achievement_v1",
      source_forecast_version: goal.goal_type === "passive_income" ? "v1" : null,
      status: goal.is_active
        ? (status as GoalSummary["achievement_forecast"]["status"])
        : "inactive",
      reason_code: goal.is_active ? "no_trajectory_model" : "goal_inactive",
      current_value: goal.is_active ? { amount: "80000.00", currency: "RUB" } : null,
      target_value: goal.target_value,
      remaining_amount: goal.is_active ? { amount: "20000.00", currency: "RUB" } : null,
      progress_pct: goal.is_active ? progress : null,
      estimated_achievement_date: null,
      is_approximate: false,
      warnings: [],
      passive_income_history_start_month: goal.goal_type === "passive_income" ? "2031-01" : null,
      passive_income_months_used: goal.goal_type === "passive_income" ? ["2031-01"] : [],
      passive_income_months_count: goal.goal_type === "passive_income" ? 1 : 0,
      passive_income_months_complete: false,
    },
  };
}

function cardFor(name: string): HTMLElement {
  const heading = screen.getByRole("heading", { level: 3, name });
  const card = heading.closest("li");
  if (!card) throw new Error("expected goal card");
  return card;
}

function archiveSummary(): HTMLElement {
  const label = screen.getByText("Архив");
  const summary = label.closest("summary");
  if (!summary) throw new Error("expected archive summary");
  return summary;
}

function LocationProbe() {
  const location = useLocation();
  return <output data-testid="test-location">{`${location.pathname}${location.search}`}</output>;
}

const listGoalsMock = vi.mocked(listGoals);
const listGoalSummaryMock = vi.mocked(listGoalSummary);
const createGoalMock = vi.mocked(createGoal);
const updateGoalMock = vi.mocked(updateGoal);
const deleteGoalMock = vi.mocked(deleteGoal);
const listMonthsMock = vi.mocked(listMonths);

describe("GoalsWorkspace R03-09 cards", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(getGoalPlan).mockResolvedValue({
      method_version: "goal_plan_v1",
      status: "base_unavailable",
      coverage: "unavailable",
      as_of_date: "2031-02-28",
      base_capital: null,
      components: { liquid_assets: "0.00", included_debts: "0.00" },
    });
    listGoalsMock.mockResolvedValue([secondGoal, inactiveGoal, mainGoal]);
    listGoalSummaryMock.mockResolvedValue([
      withForecast(mainGoal, "80.00"),
      withForecast(secondGoal, "53.33"),
      withForecast(inactiveGoal, null),
    ]);
    listMonthsMock.mockResolvedValue([
      {
        id: 10,
        year: 2031,
        month: 1,
        status: "closed",
        snapshot_date: "2031-01-31",
        source: "manual",
      },
      {
        id: 11,
        year: 2031,
        month: 2,
        status: "draft",
        snapshot_date: "2031-02-28",
        source: "manual",
      },
    ]);
    createGoalMock.mockResolvedValue(secondGoal);
    updateGoalMock.mockResolvedValue(secondGoal);
    deleteGoalMock.mockResolvedValue(undefined);
  });

  it("uses summary actual income with the selected plan capital for the displayed annual yield", async () => {
    listGoalsMock.mockResolvedValue([mainGoal]);
    listGoalSummaryMock.mockResolvedValue([withForecast(mainGoal, "80.00")]);
    const plan = {
      method_version: "goal_plan_v1" as const,
      status: "income_estimate" as const,
      as_of_date: "2031-02-28",
      base_capital: "4000000.00",
      coverage: "complete",
      components: { liquid_assets: "4500000.00", included_debts: "500000.00" },
      // Deliberately represents a separate read using a different income average.
      required_capital: "10000000.00",
      income_months_count: 2,
    };
    vi.mocked(getGoalPlan).mockResolvedValue(plan);
    const { rerender } = render(<GoalsWorkspace />);
    const note = await screen.findByText("При текущей отдаче 24,0% в год, доход за 2 из 12 мес.");
    expect(note).toBeVisible();
    expect(screen.getByText("≈ 10 000 000 ₽")).toBeVisible();
    expect(screen.getByRole("progressbar")).toHaveAttribute("value", "80.00");
    expect(screen.queryByText(/12,0% в год/)).not.toBeInTheDocument();

    // A different selected-month base changes yield; summary income stays 80,000.
    vi.mocked(getGoalPlan).mockResolvedValue({ ...plan, base_capital: "8000000.00" });
    rerender(<GoalsWorkspace key="another-plan-read" />);
    expect(
      await screen.findByText("При текущей отдаче 12,0% в год, доход за 2 из 12 мес."),
    ).toBeVisible();
    expect(screen.getByText("≈ 10 000 000 ₽")).toBeVisible();
  });

  it("puts the main active goal first and keeps inactive goals collapsed", async () => {
    const user = userEvent.setup();
    render(<GoalsWorkspace />);

    await screen.findByRole("heading", { level: 3, name: "Пассивный доход" });
    expect(screen.queryByRole("table")).toBeNull();
    expect(await screen.findByText("Прогресс на снимок 28.02.2031.")).toBeInTheDocument();

    const activePanel = screen.getByText("Цели (2)").closest(".panel");
    if (!(activePanel instanceof HTMLElement)) throw new Error("expected active goals panel");

    const activeCards = within(activePanel).getAllByRole("listitem") as HTMLElement[];
    expect(activeCards).toHaveLength(2);
    expect(
      within(activeCards[0]).getByRole("heading", { name: "Пассивный доход" }),
    ).toBeInTheDocument();
    expect(activeCards[0]).toHaveClass("goal-card--main");

    const mainCard = cardFor("Пассивный доход");
    expect(await within(mainCard).findByText("80,0%")).toBeInTheDocument();
    const progress = within(mainCard).getByRole("progressbar", { name: /Пассивный доход/ });
    expect((progress as HTMLProgressElement).value).toBe(80);
    expect(within(mainCard).getByText(/80\s*000\s*₽/)).toBeInTheDocument();
    expect(within(mainCard).getByText(/100\s*000\s*₽/)).toBeInTheDocument();
    expect(within(mainCard).getByText(/20\s*000\s*₽/)).toBeInTheDocument();
    expect(within(mainCard).queryByText("Прогноз даты пока недоступен")).not.toBeInTheDocument();

    expect(within(mainCard).queryByRole("button", { name: /Действия для цели/ })).toBeNull();
    expect(within(mainCard).getByRole("button", { name: "Изменить" })).toBeInTheDocument();

    await user.click(await within(mainCard).findByText("Подробнее", { exact: true }));
    expect(
      within(mainCard).getByText(/Недостаточно данных, чтобы надёжно спрогнозировать будущую дату/),
    ).toBeInTheDocument();
    expect(screen.queryByText("no_trajectory_model")).toBeNull();
    expect(within(mainCard).getByText(/2031-01/)).toBeVisible();

    const summary = archiveSummary();
    const archive = summary.closest("details");
    if (!archive) throw new Error("expected goals archive");
    expect(archive).not.toHaveAttribute("open");
    await user.click(summary);
    expect(archive).toHaveAttribute("open");
    expect(within(archive).getByRole("heading", { name: "Капитал потом" })).toBeInTheDocument();

    expect(listGoalSummaryMock).toHaveBeenCalledWith(
      11,
      { includeInactive: true },
      expect.anything(),
    );
  });

  it("creates a goal with exact normalized money and the canonical calculation mode", async () => {
    const user = userEvent.setup();
    render(<GoalsWorkspace />);

    await screen.findByRole("heading", { level: 3, name: "Пассивный доход" });
    await user.click(screen.getByRole("button", { name: "Создать цель" }));
    await user.type(screen.getByLabelText("Название"), "Новая цель");
    await user.type(screen.getByLabelText("Целевое значение"), "250000,50");
    await user.click(screen.getByRole("button", { name: "Создать" }));

    await waitFor(() =>
      expect(createGoalMock).toHaveBeenCalledWith({
        name: "Новая цель",
        goal_type: "passive_income",
        target_value: { amount: "250000.50", currency: "RUB" },
        target_date: null,
        is_active: true,
        is_main: false,
        calculation_mode: "monthly_net_passive_income",
        notes: null,
      }),
    );
  });

  it("moves make-main and lifecycle actions into the overflow menu", async () => {
    const user = userEvent.setup();
    render(<GoalsWorkspace />);

    await screen.findByRole("heading", { level: 3, name: "Запасная цель" });
    const card = cardFor("Запасная цель");

    expect(within(card).queryByRole("button", { name: "Сделать основной" })).toBeNull();
    await user.click(
      within(card).getByRole("button", { name: "Действия для цели «Запасная цель»" }),
    );
    await user.click(screen.getByRole("menuitem", { name: "Сделать основной" }));

    await waitFor(() => expect(updateGoalMock).toHaveBeenCalledWith(2, { is_main: true }));
  });

  it("returns focus to the create trigger after Escape closes the goal dialog", async () => {
    const user = userEvent.setup();
    render(<GoalsWorkspace />);

    const create = await screen.findByRole("button", { name: "Создать цель" });
    await user.click(create);
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    await user.keyboard("{Escape}");

    expect(screen.queryByRole("dialog")).toBeNull();
    expect(create).toHaveFocus();
  });

  it("keeps edit visible and destructive actions unavailable for the main goal", async () => {
    const user = userEvent.setup();
    render(<GoalsWorkspace />);

    await screen.findByRole("heading", { level: 3, name: "Пассивный доход" });
    const mainCard = cardFor("Пассивный доход");
    expect(within(mainCard).getByRole("button", { name: "Изменить" })).toBeInTheDocument();
    expect(within(mainCard).queryByRole("button", { name: /Действия для цели/ })).toBeNull();

    const secondCard = cardFor("Запасная цель");
    await user.click(within(secondCard).getByRole("button", { name: "Изменить" }));
    const target = screen.getByLabelText("Целевое значение");
    await user.clear(target);
    await user.type(target, "175000");
    await user.click(screen.getByRole("button", { name: "Сохранить" }));

    await waitFor(() =>
      expect(updateGoalMock).toHaveBeenCalledWith(
        2,
        expect.objectContaining({
          target_value: { amount: "175000.00", currency: "RUB" },
          calculation_mode: "monthly_net_passive_income",
        }),
      ),
    );

    const refreshedCard = cardFor("Запасная цель");
    await user.click(
      within(refreshedCard).getByRole("button", {
        name: "Действия для цели «Запасная цель»",
      }),
    );
    await user.click(screen.getByRole("menuitem", { name: "Удалить" }));
    await user.click(
      within(screen.getByRole("alertdialog")).getByRole("button", { name: "Удалить" }),
    );
    await waitFor(() => expect(deleteGoalMock).toHaveBeenCalledWith(2));
  });

  it("can reactivate an archived goal from its overflow menu", async () => {
    const user = userEvent.setup();
    render(<GoalsWorkspace />);

    await screen.findByRole("heading", { level: 3, name: "Пассивный доход" });
    await user.click(archiveSummary());

    const archivedCard = cardFor("Капитал потом");
    await user.click(
      within(archivedCard).getByRole("button", {
        name: "Действия для цели «Капитал потом»",
      }),
    );
    await user.click(screen.getByRole("menuitem", { name: "Активировать" }));

    await waitFor(() => expect(updateGoalMock).toHaveBeenCalledWith(3, { is_active: true }));
  });

  it("renders the native v2 route and keeps the selected month in navigation and dialogs", async () => {
    const user = userEvent.setup();
    render(
      <QueryClientProvider client={createQueryClient()}>
        <MemoryRouter initialEntries={["/v2/income/goals?month=10"]}>
          <LocationProbe />
          <Routes>
            <Route path="/v2/income/goals" element={<UiV2GoalsPage />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await screen.findByRole("heading", { level: 3, name: "Пассивный доход" });
    expect(screen.getByRole("heading", { level: 1, name: "Доходы" })).toBeVisible();
    expect(
      within(screen.getByRole("navigation", { name: "Разделы дохода и планов" })).getByRole(
        "link",
        { name: "Обзор" },
      ),
    ).toHaveAttribute("href", "/v2/income?month=10");
    expect(await screen.findByTestId("test-location")).toHaveTextContent(
      "/v2/income/goals?month=10",
    );
    expect(listGoalSummaryMock).toHaveBeenCalledWith(
      10,
      { includeInactive: true },
      expect.anything(),
    );
    expect(screen.getByText("Архив").closest("details")).not.toHaveAttribute("open");

    const create = screen.getByRole("button", { name: "Создать цель" });
    await user.click(create);
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(create).toHaveFocus();

    await user.selectOptions(screen.getByRole("combobox", { name: "Оценка на месяц" }), "11");
    await waitFor(() =>
      expect(screen.getByTestId("test-location")).toHaveTextContent("/v2/income/goals?month=11"),
    );
    await waitFor(() =>
      expect(listGoalSummaryMock).toHaveBeenCalledWith(
        11,
        { includeInactive: true },
        expect.anything(),
      ),
    );
  });

  it.each([
    ["achieved", "100000.00", 1, "Цель достигнута на дату отчёта"],
    ["not_projectable", "0.00", 0, "Нет закрытой истории дохода"],
    ["not_projectable", "0.00", 1, "Для прогноза нужен положительный средний доход"],
    ["not_projectable", "-10.00", 1, "Для прогноза нужен положительный средний доход"],
  ] as const)(
    "keeps an attained or unprojectable goal separate from a trial (%s, %s, %s months)",
    async (status, current, count, label) => {
      const item = withForecast(mainGoal, status === "achieved" ? "100.00" : "0.00", status);
      item.achievement_forecast.passive_income_months_count = count;
      item.achievement_forecast.current_value = { amount: current, currency: "RUB" };
      listGoalSummaryMock.mockResolvedValue([item]);
      listGoalsMock.mockResolvedValue([mainGoal]);
      render(
        <QueryClientProvider client={createQueryClient()}>
          <MemoryRouter initialEntries={["/v2/income/goals?month=11"]}>
            <UiV2GoalsPage />
          </MemoryRouter>
        </QueryClientProvider>,
      );
      await screen.findByText(label);
      const card = cardFor(mainGoal.name);
      expect(card).not.toHaveTextContent(/Прогноз накопления|Отклонение от нужного|Нужно к сроку/);
      expect(within(card).queryByRole("textbox")).toBeNull();
      if (!count) {
        expect(within(card).queryByRole("progressbar")).toBeNull();
        expect(card).toHaveTextContent("Сейчас—");
      }
    },
  );

  it("does not date an attained passive goal to a snapshot preceding C03 observations", async () => {
    const item = withForecast(mainGoal, "100.00", "achieved");
    item.achievement_forecast.current_value = mainGoal.target_value;
    item.achievement_forecast.passive_income_months_used = ["2031-01", "2031-03"];
    item.achievement_forecast.passive_income_months_count = 2;
    listGoalSummaryMock.mockResolvedValue([item]);
    listGoalsMock.mockResolvedValue([mainGoal]);
    render(
      <QueryClientProvider client={createQueryClient()}>
        <MemoryRouter initialEntries={["/v2/income/goals?month=11"]}>
          <UiV2GoalsPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    await screen.findByText("Цель достигнута по среднему доходу");
    const card = cardFor(mainGoal.name);
    expect(card).toHaveTextContent("месяцы после снимка от 28.02.2031");
    expect(card).toHaveTextContent("Последний отчёт · Март 2031");
    expect(card).not.toHaveTextContent("достигнута на дату отчёта");
    expect(within(card).queryByRole("textbox")).toBeNull();
  });

  it("links the trial to its calculator without inferring a deadline, plan or writes", async () => {
    const user = userEvent.setup();
    const goal = { ...inactiveGoal, is_active: true };
    const base = {
      method_version: "goal_plan_v1" as const,
      as_of_date: "2031-02-28",
      reporting_month_id: 11,
      coverage: "complete",
      base_capital: "80000.00",
      deadline_status: "absent",
      required_contribution: null,
      contribution_difference: null,
      first_contribution_date: "2031-03-01",
      components: { liquid_assets: "80000.00", included_debts: "0.00" },
    };
    vi.mocked(getGoalPlan).mockImplementation(async (_, __, fields) =>
      !fields.monthly_contribution
        ? { ...base, status: "contribution_missing" }
        : fields.monthly_contribution === "0.00"
          ? { ...base, status: "not_reached" }
          : { ...base, status: "projected", achievement_date: "2035-09-01" },
    );
    listGoalsMock.mockResolvedValue([goal, secondGoal]);
    listGoalSummaryMock.mockResolvedValue([
      withForecast(goal, "1.14"),
      withForecast(secondGoal, "53.33"),
    ]);
    render(
      <QueryClientProvider client={createQueryClient()}>
        <MemoryRouter initialEntries={["/v2/income/goals?month=11"]}>
          <UiV2GoalsPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    await screen.findByText("Срок цели не задан.");
    const card = cardFor(goal.name);
    expect(card).toHaveTextContent("Срок не задан");
    expect(getGoalPlan).toHaveBeenCalledTimes(1);
    expect(card).not.toHaveTextContent(
      /Прогноз при этом взносе|Отклонение от нужного|Нужно к сроку/,
    );
    const field = within(card).getByRole("textbox");
    await user.type(field, "-100");
    expect(card).toHaveTextContent("Введи взнос от 0 ₽");
    expect(getGoalPlan).toHaveBeenCalledTimes(1);
    await user.clear(field);
    await user.type(field, "0");
    await within(card).findByText(/за 100 лет не достигается/);
    expect(card).not.toHaveTextContent("Прогноз при этом взносе");
    const calculator = screen.getByLabelText("Взнос в месяц");
    expect(calculator).toHaveValue("0");
    await user.clear(calculator);
    await user.type(calculator, "125819");
    await within(card).findByText("01.09.2035");
    expect(field).toHaveValue("125 819");
    expect(card).not.toHaveTextContent(/Отклонение от нужного|Нужно к сроку/);
    expect(screen.queryByText("Осталось накопить")).toBeNull();
    expect(updateGoalMock).not.toHaveBeenCalled();
    expect(createGoalMock).not.toHaveBeenCalled();
    expect(deleteGoalMock).not.toHaveBeenCalled();
  });

  it("opens the requested goal, moves the single trial plan and leaves stored goals unchanged", async () => {
    const user = userEvent.setup();
    render(
      <QueryClientProvider client={createQueryClient()}>
        <MemoryRouter initialEntries={["/v2/income/goals?month=11&goal=2"]}>
          <LocationProbe />
          <UiV2GoalsPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(
      await screen.findByRole("heading", { name: "План взносов · Запасная цель" }),
    ).toBeVisible();
    expect(screen.getAllByLabelText("Взнос в месяц")).toHaveLength(1);
    await user.click(
      screen.getByRole("button", { name: "План взносов для цели «Пассивный доход»" }),
    );
    expect(screen.getByTestId("test-location")).toHaveTextContent(
      "/v2/income/goals?month=11&goal=1",
    );
    expect(screen.getByRole("heading", { name: "План взносов · Пассивный доход" })).toBeVisible();
    expect(updateGoalMock).not.toHaveBeenCalled();
    expect(createGoalMock).not.toHaveBeenCalled();
  });

  it("defaults a missing month to the newest report and does not replace an invalid explicit month", async () => {
    const defaultRoute = render(
      <QueryClientProvider client={createQueryClient()}>
        <MemoryRouter initialEntries={["/v2/income/goals"]}>
          <LocationProbe />
          <Routes>
            <Route path="/v2/income/goals" element={<UiV2GoalsPage />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    await waitFor(() =>
      expect(screen.getByTestId("test-location")).toHaveTextContent("/v2/income/goals?month=11"),
    );
    defaultRoute.unmount();

    vi.clearAllMocks();
    listGoalsMock.mockResolvedValue([secondGoal, inactiveGoal, mainGoal]);
    listMonthsMock.mockResolvedValue([
      {
        id: 10,
        year: 2031,
        month: 1,
        status: "closed",
        snapshot_date: "2031-01-31",
        source: "manual",
      },
      {
        id: 11,
        year: 2031,
        month: 2,
        status: "draft",
        snapshot_date: "2031-02-28",
        source: "manual",
      },
    ]);
    render(
      <QueryClientProvider client={createQueryClient()}>
        <MemoryRouter initialEntries={["/v2/income/goals?month=not-a-month"]}>
          <LocationProbe />
          <Routes>
            <Route path="/v2/income/goals" element={<UiV2GoalsPage />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(
      await screen.findByText(
        "В ссылке указан некорректный месяц. Выбери доступный отчётный месяц.",
      ),
    ).toBeVisible();
    expect(screen.getByTestId("test-location")).toHaveTextContent(
      "/v2/income/goals?month=not-a-month",
    );
    expect(listGoalSummaryMock).not.toHaveBeenCalled();
  });
});
