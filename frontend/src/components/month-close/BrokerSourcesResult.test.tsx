import { fireEvent, render, screen, within } from "@testing-library/react";
import { expect, it } from "vitest";
import { BrokerSourcesResult } from "./BrokerSourcesResult";

it("keeps funding and transfer review separate from accepted payout status", () => {
  render(
    <BrokerSourcesResult
      files={[
        {
          name: "statement.xml",
          status: "processed",
          summary: "",
          accountId: 41,
          accountName: "Synthetic account",
          payouts: "3 записано",
          payoutsStatus: "ready",
          fundingTransferStatus: "none",
        },
        {
          name: "income.pdf",
          status: "processed",
          summary: "",
          accountId: 41,
          accountName: "Synthetic account",
          payouts: "3 записано",
          payoutsStatus: "ready",
          fundingTransferStatus: "needs_review",
        },
      ]}
    />,
  );

  const details = screen.getByTestId("broker-sources-result-details");
  expect(details).not.toHaveAttribute("open");
  expect(
    within(details).getByText(
      /Счета: 1 · позиций: не подтверждено · сделок: не подтверждено · выплат: 3/,
    ),
  ).toBeVisible();
  fireEvent.click(within(details).getByText(/Подробная сводка по счетам/));
  const result = screen.getByRole("region", { name: "Результат" });
  const table = within(result).getByRole("table");
  const positions = within(table).getByRole("row", { name: /Позиций/ });
  const payouts = within(table).getByRole("row", { name: /Выплаты/ });
  const funding = within(table).getByRole("row", { name: /Пополнения и переводы/ });
  expect(positions).toHaveTextContent("Не подтверждено");
  expect(positions).not.toHaveTextContent("0");
  expect(payouts).toHaveTextContent("3 записано");
  expect(within(payouts).queryByText("Нужна проверка")).not.toBeInTheDocument();
  expect(within(funding).getByText("Нужна проверка")).toBeVisible();
});

it("sums only confirmed account counters in the collapsed summary", () => {
  render(
    <BrokerSourcesResult
      files={[
        {
          name: "broker-a.xml",
          status: "processed",
          summary: "",
          accountId: 41,
          accountName: "Account A",
          positions: 2,
          trades: 0,
          endingCash: "100.00",
          payouts: "0",
          payoutsStatus: "ready",
          fundingTransferStatus: "none",
        },
        {
          name: "broker-b.xml",
          status: "processed",
          summary: "",
          accountId: 42,
          accountName: "Account B",
          positions: 3,
          trades: 1,
          endingCash: "200.00",
          payouts: "0",
          payoutsStatus: "ready",
          fundingTransferStatus: "none",
        },
      ]}
    />,
  );

  expect(screen.getByTestId("broker-sources-result-details")).not.toHaveAttribute("open");
  expect(screen.getByText(/Счета: 2 · позиций: 5 · сделок: 1 · выплат: 0/)).toBeVisible();
});
