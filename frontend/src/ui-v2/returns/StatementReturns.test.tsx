import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { type StatementMonth, StatementReturns } from "./StatementReturns";

const example: StatementMonth = {
  scope: "statement_accounts",
  opening_date: "2030-04-30",
  closing_date: "2030-05-31",
  account_count: 2,
  currency: "RUB",
  status: "partial",
  flow_dates: ["2030-05-12"],
  reason_codes: ["source_control_mismatch"],
  opening_kopecks: "100000",
  closing_kopecks: "105000",
  net_flow_kopecks: "10000",
  analytical_closing_adjustment_kopecks: "0",
  pnl_kopecks: "-5000",
  modified_dietz_return: "-0.047113",
  xirr_period_return: "-0.047081",
  xirr_annualized_return: "-0.432",
  xirr_reason_codes: [],
};

it("keeps monthly estimates distinct from TWRR and from annualization", () => {
  const { rerender } = render(<StatementReturns month={example} />);
  expect(screen.getByText("Метод Дитца · оценка").nextElementSibling).toHaveTextContent("−4,71%");
  expect(screen.getByText("Результат по выпискам").nextElementSibling).toHaveTextContent("−50 ₽");
  expect(screen.getByText(/Итоги XML и PDF/)).toBeVisible();
  expect(screen.getByText(/12.05.2030/)).not.toBeVisible();
  screen.getByText("Как посчитано").click();
  expect(screen.getByText(/12.05.2030/)).toBeVisible();
  expect(screen.getByText(/в пересчёте на год/)).toHaveTextContent("−43,20%");
  rerender(
    <StatementReturns
      month={{
        ...example,
        modified_dietz_return: null,
        xirr_period_return: "0",
        xirr_annualized_return: "0",
        reason_codes: ["non_positive_dietz_denominator"],
      }}
    />,
  );
  expect(screen.getByText("Метод Дитца · оценка").nextElementSibling).toHaveTextContent("—");
  expect(screen.getByText("XIRR за месяц").nextElementSibling).toHaveTextContent("0,00%");
  rerender(
    <StatementReturns
      month={{ ...example, status: "unavailable", reason_codes: ["investment_proof_stale"] }}
    />,
  );
  expect(screen.getByText(/Повтори сверку/)).toBeVisible();
  expect(screen.queryByText(/метод дитца/i)).toBeNull();
});
