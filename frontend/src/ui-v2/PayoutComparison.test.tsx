import { fireEvent, render, screen } from "@testing-library/react";
import { expect, test } from "vitest";
import { ComparisonDetails } from "./PayoutComparison";

test.each(["included", "unknown"] as const)(
  "coupon ratios show dated market and purchase NKD basis %s",
  (basis) => {
    render(
      <ComparisonDetails
        kind="coupon"
        data={{
          quantity: "2",
          quantity_date: "2030-03-31",
          market_date: "2030-03-29",
          purchase_percent: "2.50",
          market_percent: "2.00",
          purchase_basis_kopecks: "80000",
          market_basis_kopecks: "100000",
          purchase_nkd_basis: basis,
          bond_nkd_basis: "excluded",
        }}
      />,
    );
    fireEvent.click(screen.getByText("Доли купона"));
    expect(screen.getByText(/К стоимости покупки/)).toHaveTextContent(/2,50%.*800/);
    expect(screen.getByText(/К рыночной оценке/)).toHaveTextContent(/29.03.2030.*2,00%.*1\s000/);
    expect(screen.getByText(/Расчётное количество/)).toHaveTextContent(/31.03.2030.*2 облигаций/);
    expect(
      screen.getByText(
        basis === "included"
          ? "НКД учтён в стоимости покупки."
          : /Полный учёт НКД в стоимости покупки неизвестен/,
      ),
    ).toBeVisible();
    expect(screen.getByText("Рыночная оценка без НКД.")).toBeVisible();
  },
);
