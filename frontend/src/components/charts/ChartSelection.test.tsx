import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { ChartSelection } from "./ChartSelection";

afterEach(cleanup);

const marks = [
  { key: "a", label: "Январь", content: "−20 ₽" },
  { key: "b", label: "Февраль", content: "Нет данных" },
  { key: "c", label: "Март", content: "0 ₽" },
];

it("updates the same tooltip immediately on a fast move and commits only on activation", async () => {
  const select = vi.fn();
  const user = userEvent.setup();
  render(
    <ChartSelection label="История" marks={marks} inset={{ left: 0, right: 0 }} onSelect={select}>
      {() => null}
    </ChartSelection>,
  );
  const [first, gap, last] = screen.getAllByRole("button");
  await user.tab();
  expect(first).toHaveFocus();
  const tip = screen.getByRole("tooltip");
  expect(tip).toHaveTextContent("−20 ₽");
  await user.keyboard("{ArrowRight}");
  expect(gap).toHaveFocus();
  expect(tip).toHaveTextContent("Нет данных");
  await user.keyboard("{End}");
  expect(last).toHaveFocus();
  expect(tip).toHaveTextContent("0 ₽");
  expect(select).not.toHaveBeenCalled();
  await user.keyboard("{Enter}");
  expect(select).toHaveBeenCalledExactlyOnceWith(2);
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("tooltip")).toBeNull();
  fireEvent.pointerEnter(last);
  const preview = screen.getByRole("tooltip");
  fireEvent.pointerLeave(last, { relatedTarget: first });
  fireEvent.pointerEnter(first);
  expect(screen.getByRole("tooltip")).toBe(preview);
  expect(preview).toHaveTextContent("−20 ₽");
  expect(select).toHaveBeenCalledTimes(1);
  fireEvent.pointerLeave(first);
  expect(screen.queryByRole("tooltip")).toBeNull();
});
