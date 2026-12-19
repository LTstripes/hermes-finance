import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, it, expect, vi } from "vitest";
import { ApiClientError, apiRequest } from "../api/client";
import { AnnualTaxFacts } from "./AnnualTaxFacts";

vi.mock("../api/client", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/client")>()),
  apiRequest: vi.fn(),
}));
const request = vi.mocked(apiRequest);
function start() {
  request.mockReset().mockResolvedValueOnce([
    { id: 1, name: "Синтетика А", account_type: "iis" },
    { id: 2, name: "Синтетика Б", account_type: "brokerage" },
  ]);
  render(
    <MemoryRouter>
      <AnnualTaxFacts year={2031} />
    </MemoryRouter>,
  );
  fireEvent.click(screen.getByText("Открыть сверку"));
}
const initial = {
  account_id: 1,
  account_name: "Синтетика А",
  account_type: "iis",
  tax_year: 2031,
  scope: "epoch",
  rows: [],
  withdrawn: [],
  payments: {},
};
const doc = {
  source: "A",
  document_type: "Справка",
  line: "1",
  amount: "0.00",
  currency: "RUB",
  kind: "contribution",
  start: "2031-01-01",
  end: "2031-12-31",
  payment: null,
  payment_date: null,
  coverage: "annual",
  status: null,
  withdrawn: false,
};
const saved = {
  ...initial,
  rows: [
    {
      field: "contribution",
      record: "1.00",
      document: "0.00",
      origin: "Справка А",
      reference: "Взнос",
      state: "different",
      reason: "Разные суммы",
      history: [{ id: 3, document: doc }],
    },
  ],
};

describe("Годовая сверка", () => {
  it("requires reselection when a reused id points at another name or type", async () => {
    start();
    const other = { ...initial, account_name: "Новый счёт", account_type: "brokerage" };
    request
      .mockResolvedValueOnce(initial)
      .mockResolvedValueOnce(other)
      .mockResolvedValueOnce(other);
    await screen.findByText("Добавить строку документа");
    fireEvent.click(screen.getByText("Перечитать"));
    expect(await screen.findByRole("alert")).toHaveTextContent("Выбери счёт снова");
    expect(screen.queryByText("Добавить строку документа")).toBeNull();
    fireEvent.change(screen.getByLabelText(/Счёт для сверки/), { target: { value: "1" } });
    await screen.findByText("Добавить строку документа");
    expect(screen.getByLabelText(/Счёт для сверки/)).toHaveDisplayValue(/Новый счёт/);
  });
  it("requires fresh selection when only the opaque account scope changes", async () => {
    start();
    request
      .mockResolvedValueOnce(initial)
      .mockResolvedValueOnce({ ...initial, scope: "replacement" });
    await screen.findByText("Добавить строку документа");
    fireEvent.click(screen.getByText("Перечитать"));
    expect(await screen.findByRole("alert")).toHaveTextContent("Выбери счёт снова");
    expect(screen.queryByText("Добавить строку документа")).toBeNull();
  });
  it("preserves input on a version conflict, but clears the form for another account", async () => {
    start();
    request
      .mockResolvedValueOnce(saved)
      .mockRejectedValueOnce(
        new ApiClientError(409, { code: "conflict", message: "conflict", details: [] }),
      )
      .mockRejectedValueOnce(
        new ApiClientError(409, {
          code: "annual_tax_scope_changed",
          message: "scope",
          details: [],
        }),
      )
      .mockResolvedValueOnce({ ...initial, scope: "replacement" });
    fireEvent.click(await screen.findByText("Исправить"));
    fireEvent.change(screen.getByLabelText("Сумма по документу, ₽"), { target: { value: "1,25" } });
    fireEvent.click(screen.getByText("Сохранить строку"));
    expect(await screen.findByRole("alert")).toHaveTextContent("Проверь период");
    expect(screen.getByLabelText("Сумма по документу, ₽")).toHaveValue("1,25");
    fireEvent.click(screen.getByText("Сохранить строку"));
    await screen.findByText(/Выбери счёт снова/);
    expect(screen.queryByText("Сохранить строку")).toBeNull();
    expect(screen.queryByText("Добавить строку документа")).toBeNull();
    fireEvent.change(screen.getByLabelText(/Счёт для сверки/), { target: { value: "1" } });
    fireEvent.click(await screen.findByText("Добавить строку документа"));
    expect(screen.getByLabelText("Сумма по документу, ₽")).toHaveValue("");
  });
  it("restores the withdrawn head as a new revision", async () => {
    start();
    request
      .mockResolvedValueOnce({
        ...initial,
        withdrawn: [[{ id: 2, document: { ...doc, withdrawn: true } }]],
      })
      .mockResolvedValueOnce({ id: 3 })
      .mockResolvedValueOnce(saved);
    fireEvent.click(await screen.findByText("Восстановить или исправить"));
    expect(screen.queryByText("Отозвать строку")).toBeNull();
    fireEvent.click(screen.getByText("Сохранить строку"));
    await screen.findByText("Расходится");
    expect(request.mock.calls[2][1]).toMatchObject({
      method: "POST",
      body: { previous_id: 2, document: doc },
    });
  });

  it("shows only the selected account and rejects a mismatched year", async () => {
    start();
    let complete: (value: unknown) => void = () => {};
    request
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            complete = resolve;
          }),
      )
      .mockResolvedValueOnce({ ...initial, account_id: 2, tax_year: 2032 })
      .mockResolvedValueOnce({
        ...initial,
        account_id: 2,
        account_name: "Синтетика Б",
        account_type: "brokerage",
      });
    fireEvent.change(await screen.findByLabelText(/Счёт для сверки/), { target: { value: "2" } });
    expect(await screen.findByRole("alert")).toHaveTextContent("Не удалось загрузить сверку");
    fireEvent.click(screen.getByText("Перечитать"));
    await screen.findByText(/За этот год нет поддерживаемых/);
    complete(saved);
    await waitFor(() => expect(request).toHaveBeenCalledTimes(4));
    expect(screen.queryByText("Справка А")).toBeNull();
    expect(request.mock.calls[3][0]).toBe("/api/annual-tax-facts?account_id=2&tax_year=2031");
  });
  it("retains the exact draft after failed readback and confirms the retry", async () => {
    start();
    request
      .mockResolvedValueOnce(initial)
      .mockResolvedValueOnce({ id: 3 })
      .mockRejectedValueOnce(new Error())
      .mockResolvedValueOnce({ id: 3 })
      .mockResolvedValueOnce(saved);
    fireEvent.click(await screen.findByText("Добавить строку документа"));
    for (const [name, value] of [
      ["Тип документа", "Справка"],
      ["Источник и номер документа", "A"],
      ["Раздел или строка", "1"],
      ["Охват", "annual"],
      ["Сумма по документу, ₽", "0,00"],
    ]) {
      fireEvent.change(screen.getByLabelText(name), { target: { value } });
    }
    fireEvent.click(screen.getByText("Сохранить строку"));
    expect(await screen.findByRole("alert")).toHaveTextContent("Не удалось подтвердить");
    expect(screen.getByLabelText("Год сверки")).toBeDisabled();
    expect(screen.getByLabelText("Сумма по документу, ₽")).toHaveValue("0,00");
    fireEvent.click(screen.getByText("Сохранить строку"));
    await screen.findByText("Расходится");
    expect(screen.getByText("0 ₽")).toBeVisible();
    expect(request.mock.calls[2]).toEqual(request.mock.calls[4]);
    expect(request.mock.calls[2][1]).toMatchObject({
      method: "POST",
      body: { account_id: 1, tax_year: 2031, scope: "epoch", document: doc },
    });
  });
});
