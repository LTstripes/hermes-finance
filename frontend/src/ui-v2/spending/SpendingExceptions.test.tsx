import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { SpendingException } from "../../api/spending";
import { SpendingExceptions } from "./SpendingExceptions";

function renderException(group: "refund" | "transfer", saved: boolean) {
  const item: SpendingException = {
    id: "row-1",
    group,
    description: "Тестовый магазин",
    bank_category: "Покупки",
    candidates: [],
    remember_key: "Тестовый магазин",
    remember_default: false,
    carried_over_failed: false,
    counted_now: false,
    kind_hint: null,
    recurring: false,
  };
  const onResolve = vi.fn();
  render(
    <SpendingExceptions
      items={[item]}
      categories={[{ id: 1, name: "Продукты", expense_type: "mandatory" }]}
      month="2026-11"
      saved={saved}
      disabled={false}
      onResolve={onResolve}
    />,
  );
  return { user: userEvent.setup(), item, onResolve };
}

describe.each([
  { mode: "preview", saved: false },
  { mode: "saved review", saved: true },
])("spending decisions in $mode", ({ saved }) => {
  it.each([
    { group: "refund", remember: false },
    { group: "transfer", remember: true },
  ] as const)("sets remember=$remember for not_spending on $group", async ({ group, remember }) => {
    const { user, item, onResolve } = renderException(group, saved);
    await user.click(screen.getByRole("radio", { name: "Не трата" }));
    expect(onResolve).toHaveBeenCalledExactlyOnceWith(item, {
      id: item.id,
      action: "not_spending",
      remember,
    });
  });

  it.each([false, true])("respects the refund category checkbox (%s)", async (remember) => {
    const { user, item, onResolve } = renderException("refund", saved);
    await user.click(screen.getByRole("radio", { name: "Возврат…" }));
    await user.selectOptions(screen.getByRole("combobox"), "Продукты");
    const checkbox = screen.getByRole("checkbox", { name: /Всегда относить/ });
    expect(checkbox).not.toBeChecked();
    if (remember) await user.click(checkbox);
    await user.click(screen.getByRole("button", { name: "Подтвердить" }));
    expect(onResolve).toHaveBeenCalledExactlyOnceWith(item, {
      id: item.id,
      action: "refund",
      category: "Продукты",
      remember,
    });
  });
});
