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

it("labels the previous account and PDF result when the current source read failed", () => {
  render(
    <BrokerSourcesResult
      readError
      files={[
        {
          name: "statement.xml",
          status: "processed",
          summary: "Старый результат",
          accountId: 41,
          accountName: "Synthetic account",
          positions: 3,
          trades: 1,
          endingCash: "100.00",
          payouts: "0",
          payoutsStatus: "ready",
          fundingTransferStatus: "none",
        },
      ]}
    >
      <section aria-label="Сверка выплат">
        <h4>Сверка выплат</h4>
        <p>✓ 10 из 10 совпали</p>
      </section>
    </BrokerSourcesResult>,
  );

  const details = screen.getByTestId("broker-sources-result-details");
  expect(details.querySelector(":scope > summary")).toHaveTextContent("Данные не обновлены");
  fireEvent.click(details.querySelector(":scope > summary") as HTMLElement);
  expect(within(details).getByRole("status")).toHaveTextContent("проверить его актуальность");
  expect(within(details).getByRole("region", { name: "Сверка выплат" })).toHaveTextContent(
    "✓ 10 из 10 совпали",
  );
});

it("renders accepted XML facts with unavailable payouts instead of a zero or success count", () => {
  render(
    <BrokerSourcesResult
      files={[
        {
          name: "statement.xml",
          identityKey: "intake:81",
          uploadIndex: 0,
          documentSha256: "xml-digest",
          filenameDigest: "filename-digest",
          status: "unconfirmed",
          unconfirmed: "списка источников",
          summary: "Повторное чтение списка источников не подтвердило актуальность операций.",
          accountId: 41,
          accountName: "Synthetic account",
          positions: 3,
          trades: 2,
          endingCash: "1200.00",
          payouts: "не подтверждены чтением",
          payoutsStatus: "unavailable",
          fundingTransferStatus: "none",
        },
      ]}
    />,
  );

  const details = screen.getByTestId("broker-sources-result-details");
  fireEvent.click(details.querySelector(":scope > summary") as HTMLElement);
  const table = within(within(details).getByRole("region", { name: "Результат" })).getByRole(
    "table",
  );
  expect(within(table).getByRole("row", { name: /Позиций/ })).toHaveTextContent("3");
  expect(within(table).getByRole("row", { name: /Сделок/ })).toHaveTextContent("2");
  const payouts = within(table).getByRole("row", { name: /Выплаты/ });
  expect(payouts).toHaveTextContent("Нет данных");
  expect(payouts).not.toHaveTextContent("0");
  expect(payouts).not.toHaveTextContent("записано");
});

it("renders the payout count confirmed after a depositary PDF apply", () => {
  render(
    <BrokerSourcesResult
      files={[
        {
          name: "statement.xml",
          status: "processed",
          summary: "Выплаты перечитаны после применения PDF.",
          accountId: 41,
          accountName: "Synthetic account",
          positions: 3,
          trades: 2,
          endingCash: "1200.00",
          confirmedPayoutCount: 1,
          payouts: "1 записано",
          payoutsStatus: "ready",
          fundingTransferStatus: "none",
        },
      ]}
    />,
  );

  const details = screen.getByTestId("broker-sources-result-details");
  expect(within(details).getByText(/выплат: 1/)).toBeVisible();
  fireEvent.click(details.querySelector(":scope > summary") as HTMLElement);
  const payouts = within(within(details).getByRole("region", { name: "Результат" })).getByRole(
    "row",
    { name: /Выплаты/ },
  );
  expect(payouts).toHaveTextContent("1 записано");
});

it("keeps accepted account facts when a newer replacement XML has no receipt", () => {
  render(
    <BrokerSourcesResult
      files={[
        {
          name: "accepted.xml",
          status: "processed",
          summary: "Подтверждённая версия.",
          intakeId: 81,
          accountId: 41,
          accountName: "Synthetic account",
          positions: 3,
          trades: 2,
          endingCash: "1200.00",
          payouts: "1 записано",
          payoutsStatus: "ready",
          fundingTransferStatus: "none",
        },
        {
          name: "replacement.xml",
          status: "partial",
          summary: "Новая версия ожидает решения.",
          intakeId: 82,
          accountId: 41,
          accountName: "Synthetic account",
        },
      ]}
    />,
  );

  const details = screen.getByTestId("broker-sources-result-details");
  expect(within(details).getByText(/Счета: 1 · позиций: 3 · сделок: 2 · выплат: 1/)).toBeVisible();
  fireEvent.click(details.querySelector(":scope > summary") as HTMLElement);
  const table = within(within(details).getByRole("region", { name: "Результат" })).getByRole(
    "table",
  );
  expect(within(table).getByRole("row", { name: /Позиций/ })).toHaveTextContent("3");
  expect(within(table).getByRole("row", { name: /Выплаты/ })).toHaveTextContent("1 записано");
});
