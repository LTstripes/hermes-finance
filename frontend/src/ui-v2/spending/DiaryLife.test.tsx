import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useSearchParams } from "react-router";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { DiaryLine, FullAnalysis } from "../../api/diaryAnalysis";
import { ReviewLink, ReviewProgress } from "./ReviewProgress";
import { DiaryLife } from "./DiaryLife";

beforeEach(() => {
  if (!HTMLElement.prototype.scrollIntoView) HTMLElement.prototype.scrollIntoView = vi.fn();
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
  description: "Магазин",
  selectable: true,
  impact: "25000.01",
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
function RoutedLife({ data }: { data: FullAnalysis }) {
  const [params] = useSearchParams();
  const month = params.get("month") ?? data.month;
  return <DiaryLife key={month} data={{ ...data, month }} previous={params.get("previous")} />;
}
function setup(
  line: DiaryLine = row,
  safeName: string | null = null,
  editor?: Partial<FullAnalysis["editor"]>,
  life?: Partial<FullAnalysis["life"]>,
) {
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
      ...life,
    },
    editor: {
      revision: "before",
      rows: [line],
      labels: [
        { ref: "c1", category: line.category, label: safeName ?? "Категория 1", choice: safeName },
      ],
      safe_labels: ["Спорт", "Здоровье"],
      queue: ["e1"],
      impact_queue: ["e1"],
      coverage: {
        total: row.amount,
        covered: "0.00",
        remaining: row.amount,
        remaining_count: 1,
        percent: "0",
      },
      mortgage_review: [],
      events: [],
      groups: ["Техника", "Связь"],
      purchases: [],
      ...editor,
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
  const tree = (current: FullAnalysis) => (
    <QueryClientProvider client={cache}>
      <MemoryRouter initialEntries={["/v2/spending/analysis?month=2026-01"]}>
        <RoutedLife data={current} />
      </MemoryRouter>
    </QueryClientProvider>
  );
  const view = render(tree(data));
  const update = (current: FullAnalysis) => view.rerender(tree(current));
  return { calls, user: userEvent.setup(), cache, data, update };
}

function setupReview() {
  const rows = [
    { ...row, ref: "e1", amount: "195.00", impact: "195.00", description: "Филиал А" },
    { ...row, ref: "e2", amount: "105.00", impact: "105.00", description: "Филиал Б" },
    { ...row, ref: "e3", amount: "100.00", impact: "100.00" },
    {
      ...row,
      ref: "e4",
      amount: "600.00",
      selectable: false,
      impact: "0.00",
      event: "Поездка",
      bucket: "events" as const,
    },
  ];
  const { user, data, cache } = setup(row, null, {
    rows,
    queue: ["e4", "e3", "e2", "e1"],
    impact_queue: ["e1", "e2", "e3", "e4"],
    coverage: {
      total: "1000.00",
      covered: "600.00",
      remaining: "400.00",
      remaining_count: 3,
      percent: "60",
    },
  });
  const after = {
    total: "1000.00",
    covered: "900.00",
    remaining: "100.00",
    remaining_count: 1,
    percent: "90",
  };
  const fresh = {
    ...data,
    editor: {
      ...data.editor,
      revision: "after",
      coverage: after,
      rows: rows.map((r) =>
        ["e1", "e2"].includes(r.ref) ? { ...r, edit: { ...r.edit, cadence: "subscription" } } : r,
      ),
    },
  };
  const preview = { amount: "300.00", impact: "300.00", after, refunds: [] };
  const requests = vi.fn(async (_path: string, init: RequestInit) => {
    if (init.method === "POST") return Response.json(preview);
    if (init.method === "PUT") return Response.json({ revision: "after" });
    return Response.json(fresh);
  });
  vi.stubGlobal("fetch", requests);
  async function open() {
    await user.click(screen.getByRole("button", { name: /Крупные и неразобранные/ }));
    await user.click(screen.getByRole("button", { name: "Разметить несколько" }));
    return within(screen.getByRole("dialog", { name: "Регулярность покупок" }));
  }
  return { user, open, cache, requests, preview, fresh };
}

it("uses review amounts for unclassified rows and signed spending for the other filters", async () => {
  const purchase = { ...row, amount: "1000.00", impact: "1000.00", large: false };
  const refund = {
    ...purchase,
    ref: "e2",
    description: "Возврат",
    amount: "-100.00",
    impact: "100.00",
    selectable: false,
  };
  const trip = {
    ...row,
    ref: "e3",
    description: "Билет",
    amount: "26000.00",
    impact: "0.00",
    bucket: "events" as const,
    event: "Отпуск",
    selectable: false,
  };
  const { user } = setup(
    purchase,
    null,
    {
      rows: [purchase, refund, trip],
      queue: ["e3", "e1", "e2"],
      impact_queue: ["e1", "e2", "e3"],
      coverage: {
        total: "27100.00",
        covered: "26000.00",
        remaining: "1100.00",
        remaining_count: 2,
        percent: "95.9",
      },
    },
    {
      known: "26900.00",
      unknown: "900.00",
      events: "26000.00",
      unclassified_count: 2,
      classified_count: 1,
    },
  );
  expect(screen.getByText(/Разобрано 95,9%/)).toHaveTextContent("26 000 ₽ из 27 100 ₽");
  const unknown = screen.getByRole("button", { name: /Не разобрано/ });
  const all = screen.getByRole("button", { name: /Все расходы/ });
  const queue = screen.getByRole("button", { name: /Крупные и неразобранные/ });
  const lines = () => screen.getAllByRole("button", { name: /Разобрать операцию/ });
  expect(all).toHaveTextContent("26 900 ₽");
  expect(unknown).toHaveTextContent("1 100 ₽ · 2 операции");
  await user.click(unknown);
  expect(lines()).toHaveLength(2);
  expect(screen.getByText(/В выборке/)).toHaveTextContent("расходы 900 ₽ · к разбору 1 100 ₽");
  expect(screen.getByText(/Возврат за другой месяц/)).not.toBeVisible();
  await user.click(screen.getByText("Как возвраты влияют на разбор"));
  expect(screen.getByText(/Возврат за другой месяц/)).toBeVisible();
  const search = screen.getByLabelText("Поиск операций");
  await user.type(search, "возврат");
  expect(unknown).toHaveTextContent("100 ₽ · 1 операция");
  expect(queue).toHaveTextContent("· 1");
  expect(all).toHaveTextContent("−100 ₽");
  expect(lines()).toHaveLength(1);
  expect(screen.getByText(/Осталось разобрать/)).toHaveTextContent("1 100 ₽ · 2 операции");
  await user.clear(search);
  expect(lines()).toHaveLength(2);
  await user.click(queue);
  expect(screen.getByText(/Уже разобрано/)).toHaveTextContent("Уже разобрано · 1");
  expect(screen.getByText("Учтено как событие")).toBeVisible();
  expect(screen.getAllByText("Не разобрана")).toHaveLength(2);
  expect(lines()).toHaveLength(3);
  await user.click(all);
  expect(lines()).toHaveLength(3);
  expect(screen.queryByText(/Уже разобрано/)).not.toBeInTheDocument();
});

it("sorts by impact and lets the owner cancel without saving any choice", async () => {
  const { user, requests } = setupReview();
  expect(screen.getByText(/Разобрано 60,0%/)).toHaveTextContent(/600 ₽ из 1 000 ₽/);
  expect(screen.getByText(/Осталось разобрать/)).toHaveTextContent("400 ₽ · 3 операции");
  expect(screen.getByText("Обычные · известная часть")).toBeVisible();
  await user.click(screen.getByRole("button", { name: /Крупные и неразобранные/ }));
  const order = screen.getByLabelText("Сортировка очереди");
  expect(screen.getAllByRole("button", { name: /Разобрать операцию/ })[0]).toHaveAccessibleName(
    "Разобрать операцию 1",
  );
  await user.selectOptions(order, "priority");
  expect(screen.getAllByRole("button", { name: /Разобрать операцию/ })[0]).toHaveAccessibleName(
    "Разобрать операцию 4",
  );
  await user.click(screen.getByRole("button", { name: "Разметить несколько" }));
  const dialog = within(screen.getByRole("dialog"));
  expect(dialog.queryByLabelText("Выбрать операцию 4")).not.toBeInTheDocument();
  await user.type(dialog.getByLabelText("Найти покупку"), "филиал");
  expect(dialog.getAllByLabelText(/Выбрать операцию/)).toHaveLength(2);
  await user.click(dialog.getByLabelText("Выбрать операцию 1"));
  await user.click(dialog.getByLabelText("Выбрать операцию 2"));
  expect(await dialog.findByText(/После разметки 90,0%/)).toBeVisible();
  expect(dialog.getByRole("button", { name: "Подтвердить пометки" })).toBeDisabled();
  await user.click(dialog.getByRole("button", { name: "Отменить" }));
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(
    requests.mock.calls.every(
      ([path, init]) => path.endsWith("/preview") && init.method === "POST",
    ),
  ).toBe(true);
});

it("excludes one purchase, confirms only cadence once and retries independent readback", async () => {
  const { user, open, requests, cache, fresh } = setupReview();
  const dialog = await open();
  for (const ref of [1, 2, 3]) await user.click(dialog.getByLabelText(`Выбрать операцию ${ref}`));
  await user.click(dialog.getByLabelText(/Только выбранные/));
  await user.click(dialog.getByLabelText("Выбрать операцию 3"));
  expect(dialog.getAllByLabelText(/Выбрать операцию/)).toHaveLength(2);
  expect(await dialog.findByText(/Выбрано 2 на 300/)).toBeVisible();
  expect(dialog.getByText(/Останется разобрать/)).toHaveTextContent("100 ₽ · 1 операция");
  const payload = { kind: "cadence", revision: "before", refs: ["e1", "e2"] };
  expect(JSON.parse(String(requests.mock.calls.at(-1)?.[1].body))).toEqual(payload);
  await user.selectOptions(dialog.getByLabelText("Регулярность для выбранных"), "subscription");
  requests.mockClear();
  requests
    .mockResolvedValueOnce(Response.json({ revision: "after" }))
    .mockRejectedValueOnce(new Error("offline"));
  await user.click(dialog.getByRole("button", { name: "Подтвердить пометки" }));
  expect(await dialog.findByRole("alert")).toHaveTextContent(/приняты/);
  expect(dialog.getByLabelText("Выбрать операцию 2")).toBeDisabled();
  expect(JSON.parse(String(requests.mock.calls[0][1].body))).toEqual({
    ...payload,
    cadence: "subscription",
  });
  await user.click(dialog.getByRole("button", { name: "Проверить сохранение" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Изменения сохранены");
  expect(requests.mock.calls.map(([, init]) => init.method ?? "GET")).toEqual([
    "PUT",
    "GET",
    "GET",
  ]);
  expect(cache.getQueryData(["spending", "analysis", "2026-01", null])).toEqual(fresh);
});

it("discards stale coverage and refreshes without writing or reusing the selected row numbers", async () => {
  const { user, open, requests } = setupReview();
  const dialog = await open();
  requests.mockResolvedValueOnce(
    Response.json({ error: { code: "preview_changed", message: "changed" } }, { status: 409 }),
  );
  await user.click(dialog.getByLabelText("Выбрать операцию 1"));
  expect(await dialog.findByRole("alert")).toHaveTextContent(/выбери покупки заново/);
  expect(dialog.queryByText(/После разметки/)).not.toBeInTheDocument();
  await user.click(dialog.getByRole("button", { name: "Перечитать разбор" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  expect(requests.mock.calls.map(([, init]) => init.method ?? "GET")).toEqual(["POST", "GET"]);
  expect(screen.queryByText("Изменения сохранены")).not.toBeInTheDocument();
});

it.each(["lost response", "different revision", "missing cadence"])(
  "never reports success or resends a batch after %s",
  async (failure) => {
    const { user, open, requests, fresh } = setupReview();
    const dialog = await open();
    await user.click(dialog.getByLabelText("Выбрать операцию 1"));
    await user.click(dialog.getByLabelText("Выбрать операцию 2"));
    await user.selectOptions(dialog.getByLabelText("Регулярность для выбранных"), "subscription");
    expect(await dialog.findByText(/После разметки 90,0%/)).toBeVisible();
    requests.mockClear();
    if (failure === "lost response") requests.mockRejectedValueOnce(new Error("offline"));
    else {
      const editor =
        failure === "different revision"
          ? { ...fresh.editor, revision: "newer" }
          : { ...fresh.editor, rows: fresh.editor.rows.filter((r) => r.ref !== "e2") };
      requests
        .mockResolvedValueOnce(Response.json({ revision: "after" }))
        .mockResolvedValueOnce(Response.json({ ...fresh, editor }));
    }
    await user.click(dialog.getByRole("button", { name: "Подтвердить пометки" }));
    expect(await dialog.findByRole("alert")).toHaveTextContent(
      failure === "lost response" ? /Не удалось подтвердить запись/ : /Разбор изменился/,
    );
    expect(dialog.queryByText(/После разметки/)).not.toBeInTheDocument();
    expect(dialog.getByLabelText("Выбрать операцию 1")).toBeDisabled();
    await user.click(dialog.getByRole("button", { name: "Перечитать разбор" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.queryByText("Изменения сохранены")).not.toBeInTheDocument();
    expect(requests.mock.calls.map(([, init]) => init.method ?? "GET")).toEqual(
      failure === "lost response" ? ["PUT", "GET"] : ["PUT", "GET", "GET"],
    );
  },
);

it("drops a late preview when the selection changes", async () => {
  const { user, open, requests, preview } = setupReview();
  const dialog = await open();
  let resolveOld: (response: Response) => void = () => {};
  requests.mockReturnValueOnce(
    new Promise<Response>((resolve) => {
      resolveOld = resolve;
    }),
  );
  await user.selectOptions(dialog.getByLabelText("Регулярность для выбранных"), "regular");
  await user.click(dialog.getByLabelText("Выбрать операцию 1"));
  expect(dialog.getByRole("button", { name: "Подтвердить пометки" })).toBeDisabled();
  await user.click(dialog.getByLabelText("Выбрать операцию 2"));
  expect(await dialog.findByText(/Выбрано 2 на 300/)).toBeVisible();
  resolveOld(Response.json({ ...preview, amount: "195.00" }));
  await user.click(dialog.getByLabelText(/Только выбранные/));
  expect(requests.mock.calls[0][1].signal?.aborted).toBe(true);
  expect(dialog.getByText(/Выбрано 2 на 300/)).toBeVisible();
  await user.click(dialog.getByRole("button", { name: "Отменить" }));
});

it.each(["2026-01", "2025-12"])(
  "reveals and focuses the refund's purchase beyond row 25 in %s",
  async (month) => {
    const refund: DiaryLine = {
      ...row,
      amount: "-100.00",
      reason: "refund",
      selectable: false,
      edit: { ...row.edit, refund_of: `${month}:e26` },
    };
    const rows = [refund, ...Array.from({ length: 25 }, (_, i) => ({ ...row, ref: `e${i + 2}` }))];
    const { user, calls } = setup(refund, null, { rows, impact_queue: rows.map((r) => r.ref) });
    await user.click(screen.getByRole("button", { name: /Крупные и неразобранные/ }));
    expect(screen.queryByLabelText("Разобрать операцию 26")).not.toBeInTheDocument();
    await user.click(screen.getByRole("link", { name: /Покупка № 26/ }));
    await waitFor(() => expect(screen.getByLabelText("Разобрать операцию 26")).toHaveFocus());
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(calls).toHaveLength(0);
  },
);

it("links the month to unclassified rows even if they net to zero, and distinguishes missing data", () => {
  function month(value: FullAnalysis["editor"]["coverage"]) {
    return (
      <MemoryRouter>
        <ReviewLink month="2026-01" value={value} incomplete />
      </MemoryRouter>
    );
  }
  const zero = {
    total: "0.00",
    covered: "0.00",
    remaining: "0.00",
    remaining_count: 0,
    percent: null,
  };
  const view = render(month({ ...zero, total: null, covered: null, remaining: null }));
  expect(screen.queryByRole("link")).not.toBeInTheDocument();
  view.rerender(month(zero));
  const link = screen.getByRole("link");
  expect(link).toHaveTextContent("по известным данным");
  expect(link).toHaveAttribute("href", "/v2/spending/analysis?month=2026-01");
  view.rerender(month({ ...zero, remaining_count: 2 }));
  expect(link).toHaveTextContent("Не разобрано · 0 ₽ · 2 операции");
  expect(link).not.toHaveTextContent("%");
  expect(link).toHaveAttribute("href", "/v2/spending/analysis?month=2026-01&bucket=unknown");
  view.rerender(
    month({
      total: "1000.00",
      covered: "999.99",
      remaining: "0.01",
      remaining_count: 1,
      percent: "100",
    }),
  );
  expect(link).toHaveTextContent(">99,9%");
  expect(link).toHaveTextContent("0,01 ₽ · 1 операция");
});

it("keeps tiny covered amounts, a tiny remainder and unresolved fully refunded rows visible", () => {
  const value = {
    total: "1000.00",
    covered: "999.99",
    remaining: "0.01",
    remaining_count: 1,
    percent: "100",
  };
  const view = render(<ReviewProgress value={value} />);
  expect(screen.getByText(/Разобрано/)).toHaveTextContent(">99,9%");
  expect(screen.getByText(/Осталось/)).toHaveTextContent("0,01 ₽ · 1 операция");
  view.rerender(
    <ReviewProgress value={{ ...value, covered: "0.01", remaining: "999.99", percent: "0" }} />,
  );
  expect(screen.getByText(/Разобрано/)).toHaveTextContent("<0,1%");
  expect(screen.getByText(/Осталось/)).toHaveTextContent("999,99 ₽ · 1 операция");
  view.rerender(
    <ReviewProgress
      value={{
        total: "0.00",
        covered: "0.00",
        remaining: "0.00",
        remaining_count: 2,
        percent: null,
      }}
    />,
  );
  expect(screen.queryByText(/%/)).not.toBeInTheDocument();
  expect(screen.getByText(/Осталось/)).toHaveTextContent("0 ₽ · 2 операции");
});

it.each([
  ["already reordered", ["e2", "e1"]],
  ["reordered after close", ["e2", "e1"]],
  ["filtered out", ["e2"]],
  ["empty", []],
  ["user moved", ["e2", "e1"]],
])(
  "returns focus to the right place after retrying the verified read: %s",
  async (scenario, queue) => {
    const other = { ...row, ref: "e2", amount: "500.00", impact: "500.00" };
    const { user, data, update, calls } = setup(row, null, {
      rows: [row, other],
      queue: ["e1", "e2"],
      impact_queue: ["e1", "e2"],
    });
    await user.click(screen.getByRole("button", { name: /Крупные и неразобранные/ }));
    const trigger = screen.getByLabelText("Разобрать операцию 1");
    trigger.focus();
    await user.keyboard("{Enter}");
    const dialog = within(screen.getByRole("dialog"));
    await user.selectOptions(dialog.getByLabelText("Регулярность"), "one_off");
    await user.click(dialog.getByRole("button", { name: "Сохранить" }));
    expect(await dialog.findByRole("alert")).toHaveTextContent(/приняты/);

    // The query observer can render the new order before or after dialog.close().
    const fresh = {
      ...data,
      editor: {
        ...data.editor,
        revision: "after",
        rows: scenario === "empty" ? [] : data.editor.rows,
        queue,
        impact_queue: queue,
      },
    };
    if (scenario === "already reordered") update(fresh);
    await user.click(dialog.getByRole("button", { name: "Проверить сохранение" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(calls.map((call) => call.method)).toEqual(["PUT", "GET", "GET"]);
    const search = screen.getByLabelText("Поиск операций");
    if (scenario === "user moved") search.focus();
    if (scenario !== "already reordered") update(fresh);
    if (scenario === "empty")
      expect(screen.getByText("За месяц нет учтённых расходов.")).toHaveFocus();
    else if (scenario === "filtered out")
      expect(screen.getByLabelText("Категория разбора")).toHaveFocus();
    else if (scenario === "user moved") expect(search).toHaveFocus();
    else {
      expect(screen.getAllByLabelText(/Разобрать операцию/)[1]).toBe(trigger);
      expect(trigger).toHaveFocus();
    }
  },
);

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
  await user.click(screen.getByText(/Крупные покупки и порог/));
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

it("offers a refund match with a remaining balance without preselecting or saving", async () => {
  const { calls, user } = setup(
    {
      ...row,
      amount: "-39.00",
      selectable: false,
      recurring_hint: false,
      refund_candidates: [
        { ref: "2025-12:e2", reason: "merchant", available: "40.00", after: "1.00" },
      ],
    },
    null,
    {
      purchases: [
        {
          ref: "2025-12:e2",
          date: "2025-12-31",
          group: "Другое",
          category: "Транспорт",
          amount: "100.00",
        },
      ],
    },
  );
  await user.click(screen.getByRole("button", { name: "Разобрать операцию 1" }));
  const select = screen.getByLabelText("Вернули за покупку");
  expect(select).toHaveValue("");
  expect(screen.getByRole("option", { name: /совпадает получатель/ })).toHaveTextContent(
    /доступно 40\s₽/,
  );
  await user.selectOptions(select, "2025-12:e2");
  expect(screen.getByText(/Можно вернуть/)).toHaveTextContent(/останется 1\s₽/);
  expect(calls).toHaveLength(0);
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
