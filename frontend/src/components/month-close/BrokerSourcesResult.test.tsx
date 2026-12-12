import { render, screen, within } from "@testing-library/react";
import { expect, it } from "vitest";
import { BrokerSourcesResult } from "./BrokerSourcesResult";

it("keeps funding and transfer review separate from accepted payout status", () => {
  render(
    <BrokerSourcesResult
      fileCount={2}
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

  const result = screen.getByRole("region", { name: "Результат" });
  expect(within(result).getByText("statement.xml")).toBeVisible();
  expect(within(result).getByText("income.pdf")).toBeVisible();
  expect(within(result).getByText("2 файла в месяце")).toBeVisible();
  const table = within(result).getByRole("table");
  const payouts = within(table).getByRole("row", { name: /Выплаты/ });
  const funding = within(table).getByRole("row", { name: /Пополнения и переводы/ });
  expect(payouts).toHaveTextContent("3 записано");
  expect(within(payouts).queryByText("Нужна проверка")).not.toBeInTheDocument();
  expect(within(funding).getByText("Нужна проверка")).toBeVisible();
});
