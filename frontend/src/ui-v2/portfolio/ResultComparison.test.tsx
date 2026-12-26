import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { investmentResultsFixture } from "../../test/investmentResultsFixture";
import { ResultComparison } from "./ResultComparison";

afterEach(cleanup);

function quarter() {
  const selected = investmentResultsFixture({ reportingMonthId: 11, months: [3] }).windows[0];
  const bars = [9, 10, 11].map((id) => ({
    label: ["Сентябрь", "Октябрь", "Ноябрь"][id - 9],
    item: investmentResultsFixture({ reportingMonthId: id, months: [1], view: "summary" })
      .windows[0],
  }));
  return { selected, bars };
}

it("compares exact kopecks before rounding, including zero and amounts above safe integers", () => {
  const { selected, bars } = quarter();
  selected.totals.result.known_kopecks = "0";
  bars[0].item.totals.result.known_kopecks = "9007199254740993";
  bars[1].item.totals.result.known_kopecks = "-9007199254740993";
  bars[2].item.totals.result.known_kopecks = "0";
  const { rerender } = render(<ResultComparison window={selected} bars={bars} />);
  const control = screen.getByText("Итог совпадает с суммой столбцов до копейки");
  fireEvent.click(control);
  expect(screen.getByText(/31.08.2031 — 30.11.2031/)).toBeVisible();
  bars[0].item.totals.result.known_kopecks = "9007199254740992";
  rerender(<ResultComparison window={selected} bars={bars} />);
  expect(control).toHaveTextContent("Сумма столбцов отличается от итога");
  expect(selected.totals.result.known_kopecks).toBe("0");
});

it("names the absent report separately from missing period evidence", () => {
  const { selected, bars } = quarter();
  selected.missing_closed_months = ["2031-10"];
  selected.totals.result.coverage = "partial";
  selected.totals.result.reason_codes = ["clean_opening_value_missing"];
  render(
    <ResultComparison
      window={selected}
      bars={[bars[0], { label: "Октябрь", item: null }, bars[2]]}
    />,
  );
  fireEvent.click(screen.getByText("Почему итог и столбцы могут различаться"));
  expect(screen.getByText("За весь период · не хватает оценки на начало.")).toBeVisible();
  expect(screen.getByText("Октябрь · нет закрытого отчёта.")).toBeVisible();
  expect(screen.getByText(/В график входят только закрытые месяцы/)).toBeVisible();
});

it.each([
  ["unavailable", false, "нет результата"],
  ["partial", false, "известна только часть результата"],
  ["complete", true, "есть оценочные суммы"],
] as const)(
  "does not certify a %s bar with estimate=%s even if the numbers match",
  (coverage, estimate, note) => {
    const { selected, bars } = quarter();
    const result = bars[1].item.totals.result;
    result.coverage = coverage;
    result.estimate = estimate;
    result.known_kopecks = coverage === "unavailable" ? null : "0";
    bars[0].item.totals.result.known_kopecks = "0";
    render(<ResultComparison window={selected} bars={bars} />);
    fireEvent.click(screen.getByText("Почему итог и столбцы могут различаться"));
    expect(screen.getByText(`Октябрь · ${note}.`)).toBeVisible();
  },
);

it("requires adjacent monthly boundaries for an exact comparison", () => {
  const { selected, bars } = quarter();
  bars[1].item.period.start = "2031-09-29";
  render(<ResultComparison window={selected} bars={bars} />);
  expect(screen.getByText("Границы итога и столбцов не совпадают")).toBeVisible();
});

it("identifies a change of class membership instead of treating a missing class as zero", () => {
  const { selected, bars } = quarter();
  delete bars[1].item.class_results.bond;
  render(<ResultComparison window={selected} bars={bars} />);
  fireEvent.click(screen.getByText("Почему итог и столбцы могут различаться"));
  expect(screen.getByText("Состав классов различается · Облигации.")).toBeVisible();
});

it("shortens a run of missing months without bridging a known month", () => {
  const { selected, bars } = quarter();
  const missing = bars.map(({ label }) => ({ label, item: null }));
  const { rerender } = render(
    <ResultComparison window={selected} bars={[missing[0], missing[1], bars[2]]} />,
  );
  fireEvent.click(screen.getByText("Почему итог и столбцы могут различаться"));
  expect(screen.getByText("Сентябрь — Октябрь · нет закрытого отчёта.")).toBeVisible();
  rerender(<ResultComparison window={selected} bars={[missing[0], bars[1], missing[2]]} />);
  expect(screen.getByText("Сентябрь, Ноябрь · нет закрытого отчёта.")).toBeVisible();
});
