import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { DiaryLine, FullAnalysis } from "../../api/diaryAnalysis";
import { DiaryLife } from "./DiaryLife";

beforeEach(() => {
  if (!HTMLDialogElement.prototype.showModal) {
    HTMLDialogElement.prototype.showModal = function () {
      this.open = true;
    };
    HTMLDialogElement.prototype.close = function () {
      this.open = false;
    };
  }
});
afterEach(() => vi.unstubAllGlobals());

const row: DiaryLine = {
  ref: "e1",
  category: "Телефон",
  base_category: "Телефон",
  expense_type: "other",
  source_type: "other",
  report_type: null,
  payment: null,
  large: true,
  usual: null,
  original: "Телефон",
  amount: "25000.01",
  source: "alfa_csv",
  date: "2026-01-19",
  cadence: "unknown",
  reason: "unclassified",
  event: null,
  pending: false,
  mortgage: null,
  group: "Без группы",
  alias_group: null,
  bucket: "unknown",
  recurring_hint: true,
  suggestions: ["Техника", "Связь"],
  edit: {
    cadence: null,
    event: null,
    group_name: null,
    refund_of: null,
    mortgage: null,
    category: null,
    expense_type: null,
    payment_part: null,
  },
};
function setup(line: DiaryLine = row, safeName: string | null = null) {
  const data = {
    month: "2026-01",
    limits: [],
    comparison: { comparable: false },
    life: {
      classified_count: 0,
      unclassified_count: 1,
      known: row.amount,
      ordinary: "0.00",
      unknown: row.amount,
      one_off: "0.00",
      events: "0.00",
      subscriptions: "0.00",
      threshold: "25000.00",
      large: [
        {
          ...row,
          description: "Покупка",
          refunds: [{ month: "2026-02", ref: "e2", amount: "-500.00" }],
          net: "24500.01",
        },
      ],
      groups: [],
      event_totals: [],
    },
    editor: {
      revision: "before",
      rows: [line],
      labels: [
        { ref: "c1", category: line.category, label: safeName ?? "Категория 1", choice: safeName },
      ],
      safe_labels: ["Спорт", "Здоровье"],
      queue: ["e1"],
      mortgage_review: [],
      events: [],
      groups: ["Техника", "Связь"],
      purchases: [],
    },
  } as unknown as FullAnalysis;
  const calls: { method: string; payload: Record<string, unknown> }[] = [];
  const cache = new QueryClient();
  let read = false;
  vi.stubGlobal("fetch", async (path: string, init: RequestInit) => {
    calls.push({
      method: init.method ?? "GET",
      payload: init.body ? JSON.parse(String(init.body)) : null,
    });
    if (path.endsWith("preview") && calls.at(-1)?.payload.kind === "label")
      return Response.json({
        labels: [{ ...data.editor.labels[0], label: calls.at(-1)?.payload.label ?? "Категория 1" }],
      });
    if (path.endsWith("preview"))
      return Response.json({
        target: "Техника",
        refs: ["e1"],
        months: 1,
        count: 1,
        amount: row.amount,
        before: "0.00",
        after: row.amount,
      });
    if (init.method === "PUT") return Response.json({ revision: "after" });
    if (!read) {
      read = true;
      throw new Error("read failed");
    }
    return Response.json({ ...data, editor: { ...data.editor, revision: "after" } });
  });
  render(
    <QueryClientProvider client={cache}>
      <MemoryRouter initialEntries={["/v2/spending/analysis?month=2026-01"]}>
        <DiaryLife data={data} previous={null} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { calls, user: userEvent.setup(), cache };
}

it("previews a mapping with source and sum, then retries readback without writing twice", async () => {
  const { calls, user, cache } = setup();
  expect(screen.getByText(/24\s500,01/)).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Разобрать операцию 1" }));
  const dialog = within(screen.getByRole("dialog", { name: "Настройки разбора" }));
  await user.selectOptions(dialog.getByLabelText("Область изменения"), "alias");
  await user.click(dialog.getByRole("button", { name: "Техника" }));
  await user.click(dialog.getByRole("button", { name: "Показать изменения" }));
  expect(await dialog.findByText(/Общая сумма не изменится/)).toHaveTextContent(/25\s000,01/);
  expect(calls.map((c) => c.method)).toEqual(["POST"]);
  await user.click(dialog.getByRole("button", { name: "Сохранить" }));
  expect(await dialog.findByRole("alert")).toHaveTextContent(/приняты/);
  await user.click(dialog.getByRole("button", { name: "Проверить сохранение" }));
  expect(await screen.findByRole("status")).toHaveTextContent(/сохранены/);
  expect(calls.map((c) => c.method)).toEqual(["POST", "PUT", "GET", "GET"]);
  expect(calls[1].payload).toEqual({
    revision: "before",
    kind: "alias",
    ref: "e1",
    group_name: "Техника",
  });
  expect(
    cache.getQueryData<FullAnalysis>(["spending", "analysis", "2026-01", null])?.editor.revision,
  ).toBe("after");
});

it("keeps the subscription, event and individual group independent", async () => {
  const { calls, user } = setup();
  await user.click(screen.getByRole("button", { name: /Покупка · № 1/ }));
  await user.selectOptions(screen.getByLabelText("Регулярность"), "subscription");
  await user.type(within(screen.getByRole("dialog")).getByLabelText("Событие"), "Поездка");
  await user.click(screen.getByRole("button", { name: "Связь" }));
  await user.click(screen.getByRole("button", { name: "Сохранить" }));
  expect(calls[0].payload).toMatchObject({
    kind: "mark",
    cadence: "subscription",
    event: "Поездка",
    group_name: "Связь",
  });
});

it("explains a disputed refund and lets the owner remove the suspended link", async () => {
  const { calls, user } = setup({
    ...row,
    amount: "-80.00",
    recurring_hint: false,
    reason: "refund_excess",
  });
  expect(screen.getByText(/Сумма возвратов больше стоимости покупки/)).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Разобрать операцию 1" }));
  const save = screen.getByRole("button", { name: "Сохранить" });
  expect(save).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "Снять спорную связь с покупкой" }));
  expect(save).toBeEnabled();
  expect(calls).toHaveLength(0);
  await user.click(save);
  expect(calls[0]).toEqual({
    method: "PUT",
    payload: { kind: "mark", ref: "e1", revision: "before", ...row.edit },
  });
});

it("keeps a choice about the payment separate from a personal type and occasion", async () => {
  const { user, calls } = setup({
    ...row,
    usual: "130.01",
    payment: {
      category: "Связь",
      report: "500.00",
      paid: "25500.01",
      count: 2,
      difference: "25000.01",
      recurring: true,
      automatic: true,
    },
  });
  expect(screen.getByText(/Обычно 130,01/)).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Разобрать операцию 1" }));
  const dialog = within(screen.getByRole("dialog"));
  expect(dialog.getByText(/По запомненному получателю/)).toHaveTextContent(/разница 25\s000,01/);
  await user.selectOptions(dialog.getByLabelText("Запись отчёта «Связь»"), "false");
  await user.selectOptions(dialog.getByLabelText("Регулярность"), "one_off");
  await user.selectOptions(dialog.getByLabelText("Тип для разбора"), "comfortable");
  await user.type(dialog.getByLabelText("Категория для разбора"), "Техника");
  await user.type(dialog.getByLabelText("Событие"), "День рождения");
  await user.click(dialog.getByRole("button", { name: "Сохранить" }));
  expect(calls[0].payload).toMatchObject({
    payment_part: false,
    cadence: "one_off",
    expense_type: "comfortable",
    category: "Техника",
    event: "День рождения",
  });
});

it("previews removing the approved name without sending the original category", async () => {
  const { user, calls } = setup({ ...row, category: "Личное название" }, "Здоровье");
  await user.click(screen.getByText(/Проверить названия/));
  await user.click(screen.getByRole("button", { name: "Изменить выбор" }));
  const dialog = within(screen.getByRole("dialog"));
  await user.click(dialog.getByRole("button", { name: "Отменить свой выбор" }));
  await user.click(dialog.getByRole("button", { name: "Показать изменения" }));
  expect(await dialog.findByRole("status")).toHaveTextContent("Личное название → Категория 1");
  expect(calls).toEqual([
    { method: "POST", payload: { kind: "label", label: null, ref: "c1", revision: "before" } },
  ]);
  await user.selectOptions(dialog.getByLabelText("Безопасное название"), "Спорт");
  expect(dialog.queryByRole("status")).not.toBeInTheDocument();
  expect(dialog.getByRole("button", { name: "Показать изменения" })).toBeEnabled();
});
