import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { expect, test, vi } from "vitest";
import type { Metric } from "./model";
import { Explanation, Info, Value } from "./ReturnsInfo";

test("known reason renders a phrase, with its raw code only in closed details", () => {
  render(<Explanation codes={["missing_endpoint"]} />);
  expect(screen.getByText("Не хватает стоимости на границе периода.")).toBeVisible();
  expect(screen.getByText("missing_endpoint")).not.toBeVisible();
  fireEvent.click(screen.getByText("Подробности"));
  expect(screen.getByText("missing_endpoint")).toBeVisible();
});
test("account gift disclosure is quiet while a real missing endpoint remains explained", () => {
  const view = render(<Explanation codes={["broker_gift_external_flow", "missing_endpoint"]} />);
  expect(screen.getByText("Не хватает стоимости на границе периода.")).toBeVisible();
  expect(screen.queryByText(/Подарок был учтён/)).toBeNull();
  fireEvent.click(screen.getByText("Подробности"));
  expect(screen.getByText("missing_endpoint")).toBeVisible();
  expect(screen.queryByText("broker_gift_external_flow")).toBeNull();
  view.rerender(<Explanation codes={["broker_gift_external_flow"]} />);
  expect(view.container).toBeEmptyDOMElement();
});
test("unknown reason never diagnoses missing data or renders a guessed action", () => {
  render(
    <Explanation
      codes={["future_valuation_flow_error"]}
      context={{ actions: { month: { available: true, href: "/v2/close?month=1" } } }}
    />,
  );
  expect(screen.getByText("Значение сейчас недоступно")).toBeVisible();
  expect(screen.getByText("future_valuation_flow_error")).not.toBeVisible();
  expect(screen.queryByText(/не хватает проверенных данных/)).toBeNull();
  expect(screen.queryByRole("link", { name: "Исправить" })).toBeNull();
});
test.each([true, false])(
  "renders Исправить only when the supplied action is available: %s",
  (available) => {
    render(
      <MemoryRouter>
        <Explanation
          codes={["mapping_ambiguous"]}
          context={{
            month: "январь 2030",
            account: "Учебный счёт",
            instrument: "Учебная бумага",
            actions: { instrumentMapping: { available, href: "/v2/data/catalogs" } },
          }}
        />
      </MemoryRouter>,
    );
    expect(
      screen.getByText(/Месяц: январь 2030 · Счёт: Учебный счёт · Инструмент: Учебная бумага/),
    ).toBeVisible();
    if (available)
      expect(screen.getByRole("link", { name: "Исправить" })).toHaveAttribute(
        "href",
        "/v2/data/catalogs",
      );
    else expect(screen.queryByRole("link", { name: "Исправить" })).toBeNull();
  },
);
test("copy never hides a zero value or promotes unavailable data", () => {
  const metric: Metric = {
    value: "0",
    unit: "kopecks",
    method: "source_monthly",
    estimate: true,
    reason_codes: ["future_valuation_flow_error"],
  };
  const view = render(<Value metric={metric} label="Учебный результат" />);
  expect(screen.getByText(/0.*₽/)).toBeVisible();
  view.rerender(<Value metric={{ ...metric, value: null }} label="Учебный результат" />);
  expect(screen.getByText("—")).toBeVisible();
  expect(metric.value).toBe("0");
});

test("metric details close on Escape, outside activation and switching metrics", async () => {
  render(
    <>
      <Info label="А">
        <button type="button">Внутри</button>
      </Info>
      <Info label="Б">Вторая подсказка</Info>
      <button type="button">Снаружи</button>
    </>,
  );
  const first = screen.getByLabelText("Подробнее: А");
  const second = screen.getByLabelText("Подробнее: Б");
  const inside = screen.getByRole("button", { name: "Внутри", hidden: true });
  const outside = screen.getByRole("button", { name: "Снаружи" });
  const openFirst = async () => {
    fireEvent.click(first);
    await waitFor(() => expect(inside.parentElement?.style.top).toBeTruthy());
    // The toggle event attaches listeners asynchronously on each opening.
    await waitFor(() => expect(first.closest("details")).toHaveAttribute("open"));
  };
  await openFirst();
  fireEvent.click(inside);
  expect(inside).toBeVisible();
  inside.focus();
  fireEvent.keyDown(inside, { key: "Escape" });
  expect(inside).not.toBeVisible();
  expect(first).toHaveFocus();
  await openFirst();
  outside.focus();
  fireEvent.click(outside);
  expect(inside).not.toBeVisible();
  expect(outside).toHaveFocus();
  await openFirst();
  fireEvent.click(second);
  expect(inside).not.toBeVisible();
  expect(screen.getByText("Вторая подсказка")).toBeVisible();
});

test("moving an anchor inside the viewport repositions its panel, leaving closes it", async () => {
  render(<Info label="В">Пояснение</Info>);
  const trigger = screen.getByLabelText("Подробнее: В");
  const panel = screen.getByText("Пояснение");
  const bounds = vi.spyOn(trigger, "getBoundingClientRect");
  bounds.mockReturnValue(new DOMRect(300, 100, 16, 16));
  fireEvent.click(trigger);
  await waitFor(() => expect(panel.style.top).toBe("124px"));
  bounds.mockReturnValue(new DOMRect(300, 70, 16, 16));
  fireEvent.scroll(window);
  expect(panel.style.top).toBe("94px");
  bounds.mockReturnValue(new DOMRect(300, -60, 16, 16));
  fireEvent.scroll(window);
  expect(panel).not.toBeVisible();
});
