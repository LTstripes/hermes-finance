import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { MetricStrip } from "./MetricStrip";

it("distinguishes chart selection, ordinary actions and static facts", () => {
  const onSelect = vi.fn();
  render(
    <MetricStrip
      label="Сводка"
      items={[
        { label: "Капитал", value: "10 ₽", note: "Факт", selected: true, onSelect, icon: "line" },
        { label: "Доходы", value: "20 ₽", note: "За месяц", onSelect },
        { label: "Расходы", value: "—", note: "Нет данных" },
      ]}
    >
      Динамика
    </MetricStrip>,
  );
  expect(screen.getByRole("region", { name: "Сводка" })).toHaveTextContent("Динамика");
  expect(screen.getByRole("button", { name: /Капитал/, pressed: true })).toBeVisible();
  const action = screen.getByRole("button", { name: /Доходы/ });
  expect(action).not.toHaveAttribute("aria-pressed");
  fireEvent.click(action);
  expect(onSelect).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("button", { name: /Расходы/ })).toBeNull();
});
