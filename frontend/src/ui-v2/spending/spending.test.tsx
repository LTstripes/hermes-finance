import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type {
  ExceptionGroup,
  SpendingException,
  SpendingHistoryItem,
  SpendingMonth,
} from "../../api/spending";
import { pluralRu } from "../../lib/format";
import { comparisonFor } from "../spendingComparison";
import { spendingComparisonNote, spendingMonthForm } from "../uiV2Copy";
import { comparisonPeriod, coverageLabel, signedPercent } from "./common";
import { HistoryChart } from "./SpendingCharts";
import { SpendingExceptions } from "./SpendingExceptions";
import { previewProblem } from "./previewCopy";

vi.mock("../../components/charts/CssResponsiveContainer", () => ({
  CssResponsiveContainer: () => null,
}));

const history: SpendingHistoryItem = {
  month: "2026-10",
  loaded: true,
  total: null,
  partial: false,
  has_statement: true,
  has_manual: true,
  statement_account_count: 2,
  included_sources: ["alfa_csv", "manual_md"],
  coverage: { from: null, to: null, full: true },
  by_type: { mandatory: null, comfortable: null, other: null },
  refunds_total: null,
  month_entries_total: { amount: "0.00", currency: "RUB" },
};

describe("spending status and comparison", () => {
  it("uses the server's comparable sample and keeps missing percentages and coverage explicit", () => {
    const zero = { amount: "0.00", currency: "RUB" };
    const sample = {
      average_total: zero,
      delta_percent: null,
      months: [{ ...history, month: "2026-09", same_accounts: true }],
    };
    const current: SpendingMonth = {
      ...history,
      total: zero,
      known_subtotal: zero,
      processing_count: 0,
      processing_total: zero,
      by_source: {},
      categories: [],
      categories_by_type: { mandatory: [], comfortable: [], other: [] },
      positive_categories: [],
      entry_links: [],
      top_purchases: [],
      open_exceptions: { count: 0, excluded_count: 0, double_risk_count: 0 },
      cash: { withdrawn: null, recorded: zero },
      comparison: {
        ...sample,
        months: [{ ...sample.months[0], same_accounts: false }],
        same_accounts: sample,
      },
      daily: {
        current: [],
        previous: null,
        previous_unavailable_reason: "not_loaded",
        undated_total: zero,
        month_entries_total: zero,
      },
    };
    expect(comparisonFor(current)).toBe(sample);
    expect(comparisonFor(current)?.delta_percent).toBeNull();
    for (const change of [
      { has_manual: false },
      { included_sources: ["expense_entries"] },
      { partial: true },
      { processing_count: 1 },
      { open_exceptions: { ...current.open_exceptions, count: 1 } },
      {
        comparison: {
          ...sample,
          months: [{ ...sample.months[0], same_accounts: false }],
          same_accounts: null,
        },
      },
    ] satisfies Partial<SpendingMonth>[])
      expect(comparisonFor({ ...current, ...change })).toBeNull();
  });
  it("keeps exact totals, unrecorded months and keyboard selection in a single history tooltip", async () => {
    const select = vi.fn();
    const user = userEvent.setup();
    const amount = { amount: "-123.45", currency: "RUB" };
    const items = [
      { ...history, month: "2026-08", loaded: false },
      { ...history, month: "2026-09", total: amount, refunds_total: amount },
      { ...history, total: history.month_entries_total },
    ];
    render(<HistoryChart items={items} selected={history.month} selectMonth={select} />);
    const september = screen.getByRole("button", { name: /Сентябрь/ });
    fireEvent.pointerEnter(september);
    expect(screen.getByRole("tooltip")).toHaveTextContent(/Возвраты.*−123,45/);
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("tooltip")).toBeNull();
    fireEvent.pointerEnter(september);
    fireEvent.pointerLeave(september);
    expect(screen.queryByRole("tooltip")).toBeNull();
    await user.tab();
    expect(screen.getByRole("tooltip")).toHaveTextContent("Нет данных");
    await user.keyboard("{ArrowRight}{ArrowRight}");
    expect(screen.getByRole("tooltip")).toHaveTextContent(/Октябрь.*Итого.*0 ₽/);
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("tooltip")).toBeNull();
    await user.keyboard("{ArrowLeft}{Enter}");
    expect(september).toHaveFocus();
    expect(select).toHaveBeenCalledWith("2026-09");
  });

  it("distinguishes zero change from a small change", () => {
    expect(signedPercent("0.00")).toBe("0,0%");
    expect(signedPercent("-0.25", true)).toBe("▼ 0,3%");
  });

  it.each([
    [{}, "Альфа + ручной файл"],
    [
      { included_sources: ["alfa_csv", "expense_entries"], has_manual: false },
      "Альфа + записи отчёта",
    ],
    [{ included_sources: ["manual_md"], has_statement: false }, "Ручной файл"],
    [{ included_sources: ["alfa_csv"] }, "Альфа"],
    [{ included_sources: [] }, "Нет учтённых операций"],
    [
      { partial: true, coverage: { from: "2026-10-01", to: "2026-10-16", full: false } },
      "Альфа + ручной файл · частично · 01.10–16.10",
    ],
    [{ loaded: false }, "Нет данных"],
  ] as [Partial<SpendingHistoryItem>, string][])(
    "reads coverage from backend (%j)",
    (patch, label) => {
      expect(coverageLabel({ ...history, ...patch })).toBe(label);
    },
  );

  it.each([
    [["2026-01"], "1 месяц · январь 2026"],
    [["2026-01", "2026-02"], "2 месяца · январь–февраль 2026"],
    [["2025-11", "2025-12", "2026-01"], "3 месяца · ноябрь 2025–январь 2026"],
    [["2026-03", "2026-05", "2026-08"], "3 месяца · март, май, август 2026"],
  ] as [string[], string][])("shows the actual months %j", (months, label) => {
    expect(comparisonPeriod(months.map((month) => ({ month }))).replaceAll("\u00a0", " ")).toEqual(
      label,
    );
  });

  it("declines every month and reports exactly one comparison gap", () => {
    const forms = [
      "январе",
      "феврале",
      "марте",
      "апреле",
      "мае",
      "июне",
      "июле",
      "августе",
      "сентябре",
      "октябре",
      "ноябре",
      "декабре",
    ];
    expect(
      forms.map((_, index) =>
        spendingMonthForm(`2026-${String(index + 1).padStart(2, "0")}`, "prepositional"),
      ),
    ).toEqual(forms);
    expect(
      spendingComparisonNote(true, [
        { month: "2026-06", has_manual: false },
        { month: "2026-09", has_manual: false },
      ]),
    ).toBe("В июне и сентябре нет ручного файла.");
    expect(spendingComparisonNote(false, [{ month: "2026-06", has_manual: true }])).toBe(
      "В этом месяце нет ручного файла.",
    );
    expect(spendingComparisonNote(true, [{ month: "2026-06", has_manual: true }])).toBeNull();
    expect(spendingComparisonNote(false, [{ month: "2026-06", has_manual: false }])).toBeNull();
    expect(
      [1, 3, 16, 21, 112].map((value) => pluralRu(value, ["операция", "операции", "операций"])),
    ).toEqual(["операция", "операции", "операций", "операция", "операций"]);
  });
});

describe("spending upload copy", () => {
  it.each([
    [
      { file: "statement", code: "csv_headers" },
      "Не удалось прочитать выписку",
      "В файле нет колонок выписки Альфа-Банка.",
    ],
    [
      { file: "statement", code: "invalid_encoding" },
      "Не удалось прочитать выписку",
      "Файл пустой или в неизвестной кодировке.",
    ],
    [
      { file: "statement", code: "no_month_rows", from: "2026-08-16", to: "2026-09-16" },
      "В выписке нет операций за октябрь",
      "Файл покрывает 16.08–16.09.2026.",
    ],
    [
      { file: "statement", code: "invalid_amount", line: 7 },
      "Выписку нельзя применить",
      "2 строки не прочитаны.",
    ],
    [
      { file: "manual", code: "manual_version" },
      "Не удалось прочитать ручной файл",
      "В начале файла нет блока finance_expenses.",
    ],
    [
      { file: "manual", code: "month_mismatch", file_month: "2026-11" },
      "Ручной файл за другой месяц",
      "В файле указан ноябрь",
    ],
    [
      { file: "manual", code: "manual_table_missing" },
      "Не удалось прочитать ручной файл",
      "В файле не найдена таблица трат.",
    ],
  ] as const)("maps file error %j", (problem, title, copy) => {
    const result = previewProblem(problem, "2026-10", 2);
    expect(result.title).toContain(title);
    expect(result.text).toContain(copy);
  });
});

describe("spending exceptions", () => {
  const groups: ExceptionGroup[] = [
    "transfer",
    "possible_duplicate",
    "refund",
    "entry_link",
    "foreign_currency",
    "unknown_debit",
    "new_category",
    "uncategorized",
  ];
  it.each(groups)("%s offers no preselected answer", (group) => {
    const item: SpendingException = {
      id: group,
      group,
      description: "Тестовая операция",
      category: "Тестовая категория",
      candidates: [],
      remember_key: null,
      remember_default: false,
      carried_over_failed: false,
      counted_now: false,
      kind_hint: null,
      recurring: false,
    };
    render(
      <SpendingExceptions
        items={[item]}
        categories={[]}
        month="2026-10"
        disabled={false}
        onResolve={() => undefined}
      />,
    );
    for (const radio of screen.queryAllByRole("radio")) expect(radio).not.toBeChecked();
    expect(screen.getByText("осталось 1 из 1")).toBeVisible();
    if (group !== "uncategorized") expect(screen.getAllByRole("radio").length).toBeGreaterThan(0);
    if (group === "foreign_currency") {
      const choice = screen.getByRole("radio", { name: "Исключить из расчёта" });
      expect(choice).toBeEnabled();
      expect(screen.getByText("Исключить из расчёта")).toBeVisible();
    }
  });
});

it("lets a single entry replace two explicit payment parts, without selecting a third", async () => {
  const user = userEvent.setup();
  const onResolve = vi.fn();
  const item: SpendingException = {
    id: "entry",
    group: "entry_link",
    expense_entry_id: 7,
    category: "Покупка",
    candidates: [4000, 6000, 6000].map((value, index) => ({
      id: index + 1,
      source: "sber_pdf",
      operation_date: "2026-10-20",
      description: `Платёж ${index + 1}`,
      fingerprint: `part-${index}`,
      ordinal: 1,
      amount_kopecks: value,
      currency: "RUR",
    })),
    remember_key: null,
    remember_default: false,
    carried_over_failed: false,
    counted_now: true,
    kind_hint: null,
    recurring: false,
  };
  render(
    <SpendingExceptions
      items={[item]}
      categories={[]}
      month="2026-10"
      disabled={false}
      onResolve={onResolve}
    />,
  );
  const boxes = screen.getAllByRole("checkbox");
  expect(boxes).toHaveLength(3);
  await user.click(boxes[0]);
  await user.click(boxes[1]);
  await user.click(screen.getByRole("radio", { name: "Это она" }));
  expect(onResolve).not.toHaveBeenCalled();
  await user.click(screen.getByRole("button", { name: "Подтвердить" }));
  expect(onResolve).toHaveBeenCalledWith(
    item,
    expect.objectContaining({ action: "link", operation_ids: [1, 2] }),
  );
});

it("uses the refund sign when confirming a new category", async () => {
  const user = userEvent.setup();
  const onResolve = vi.fn();
  const item: SpendingException = {
    id: "new",
    group: "new_category",
    category: "Аксессуары",
    amount: { amount: "-10.00", currency: "RUB" },
    candidates: [],
    remember_key: null,
    remember_default: false,
    carried_over_failed: false,
    counted_now: true,
    kind_hint: null,
    recurring: false,
  };
  render(
    <SpendingExceptions
      items={[item]}
      categories={[]}
      month="2026-10"
      disabled={false}
      onResolve={onResolve}
    />,
  );
  await user.click(screen.getByRole("radio", { name: /Создать категорию/ }));
  await user.click(screen.getByRole("button", { name: "Подтвердить" }));
  expect(onResolve).toHaveBeenCalledWith(
    item,
    expect.objectContaining({ action: "refund", category: "Аксессуары" }),
  );
});
