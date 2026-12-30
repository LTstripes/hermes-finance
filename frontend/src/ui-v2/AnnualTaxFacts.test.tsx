import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { describe, it, expect, vi } from "vitest";
import { ApiClientError, apiMultipart, apiRequest } from "../api/client";
import { AnnualTaxFacts } from "./AnnualTaxFacts";

vi.mock("../api/client", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/client")>()),
  apiRequest: vi.fn(),
  apiMultipart: vi.fn(),
}));
const request = vi.mocked(apiRequest);
const upload = vi.mocked(apiMultipart);
const accounts = [
  { id: 1, name: "Синтетика А", account_type: "iis" },
  { id: 2, name: "Синтетика Б", account_type: "brokerage" },
];
const replacement = [{ ...accounts[0], id: 7 }];
const reportForReplacement = { account_id: 7, account_name: accounts[0].name, account_type: "iis" };
function start() {
  upload.mockReset();
  request.mockReset().mockResolvedValueOnce(accounts);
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

const annual = { ...initial, annual: { checks: [], documents: [] } };
const preview = {
  document: {
    id: 0,
    year: 2031,
    format: "alfa_xml",
    values: [{ label: "Удержано", value: "0 ₽" }],
    versions: 1,
  },
  previous_id: null,
  token: "synthetic-preview-confirmation",
  duplicate: false,
  notice: "Проверь счёт",
};
async function chooseFile(file = new File(["data"], "source.xml")) {
  fireEvent.change(await screen.findByLabelText("Годовой документ Альфы"), {
    target: { files: [file] },
  });
}

describe("Годовые документы Альфы", () => {
  const revised = {
    ...annual,
    annual: {
      checks: [],
      documents: [
        {
          ...preview.document,
          id: 8,
          versions: 3,
          history: [
            { id: 4, values: [{ label: "Взнос", value: "17 ₽" }], withdrawn: false },
            { id: 5, values: [], withdrawn: true },
          ],
        },
      ],
    },
  };
  it("preserves prior values and withdraws only the current document after explicit consent", async () => {
    start();
    const confirm = vi
      .spyOn(window, "confirm")
      .mockReturnValueOnce(false)
      .mockReturnValueOnce(true);
    try {
      request
        .mockResolvedValueOnce(revised)
        .mockResolvedValueOnce({ id: 9 })
        .mockResolvedValueOnce(annual);
      fireEvent.click(await screen.findByText(/версий 3/));
      expect(screen.getByText("17 ₽")).not.toBeVisible();
      fireEvent.click(screen.getByText("Предыдущие версии"));
      expect(screen.getByText("17 ₽")).toBeVisible();
      expect(screen.getByText("Версия №5 · отозвана")).toBeVisible();
      const remove = screen.getByRole("button", { name: "Отозвать документ" });
      fireEvent.click(remove);
      expect(request).toHaveBeenCalledTimes(2);
      expect(confirm).toHaveBeenCalledWith(
        expect.stringMatching(/2031.*Синтетика А.*История версий сохранится/),
      );
      fireEvent.click(remove);
      expect(await screen.findByText("Документ отозван. История версий сохранена.")).toBeVisible();
      expect(request.mock.calls[2]).toEqual([
        "/api/annual-tax-facts/withdraw",
        { method: "POST", body: { account_id: 1, tax_year: 2031, scope: "epoch", previous_id: 8 } },
      ]);
      expect(screen.queryByText("Отозвать документ")).toBeNull();
      expect(request.mock.calls[3][1]?.method).toBe("GET");
    } finally {
      confirm.mockRestore();
    }
  });

  it("retires old actions and refreshes without another withdrawal after failed readback", async () => {
    start();
    const confirm = vi.spyOn(window, "confirm").mockReturnValueOnce(true);
    try {
      request
        .mockResolvedValueOnce(revised)
        .mockResolvedValueOnce({ id: 9 })
        .mockRejectedValueOnce(new Error("secret.file"))
        .mockResolvedValueOnce(accounts)
        .mockResolvedValueOnce(annual);
      fireEvent.click(await screen.findByText(/версий 3/));
      fireEvent.click(screen.getByText("Отозвать документ"));
      expect(await screen.findByRole("alert")).toHaveTextContent("Отзыв принят");
      expect(screen.queryByText("Отозвать документ")).toBeNull();
      fireEvent.click(screen.getByText("Перечитать"));
      await screen.findByText("Загрузить документ Альфы");
      expect(request.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(1);
    } finally {
      confirm.mockRestore();
    }
  });

  it("shows all four checks with their sources, distinct scopes, missing and actual zero", async () => {
    start();
    request.mockResolvedValueOnce({
      ...saved,
      annual: {
        documents: [{ ...preview.document, id: 3, versions: 2 }],
        checks: ["match", "different", "missing", "incomparable"].map((state, i) => ({
          state,
          code: state,
          label: `Проверка ${i}`,
          scope: i === 3 ? "agent" : "account",
          source: `Источник ${i}`,
          target: `Запись ${i}`,
          reason: `Причина ${i}`,
          document: i === 2 ? null : "0 ₽",
          record: "0 ₽",
        })),
      },
    });
    expect(await screen.findByText("Совпало 1 из 4")).toBeVisible();
    expect(screen.getByText("Расхождений 1")).toBeVisible();
    expect(screen.getByText("Не удалось сопоставить 2")).toBeVisible();
    expect(screen.getByRole("row", { name: /Проверка 2/ })).toHaveTextContent(
      /—0 ₽Нет подтверждения/,
    );
    expect(screen.getByRole("row", { name: /Проверка 3/ })).toHaveTextContent(
      /Сводно по Альфе.*Несравнимо.*Причина 3/,
    );
    expect(screen.getByText("Источник 1")).not.toBeVisible();
    fireEvent.click(screen.getAllByText("Источники")[1]);
    expect(screen.getByText("Источник 1")).toBeVisible();
    expect(screen.getByText("Запись 1")).toBeVisible();
    fireEvent.click(screen.getByText(/версий 2/));
    expect(screen.getByText("Удержано")).toBeVisible();
    fireEvent.click(screen.getByText(/Отдельные записи/));
    fireEvent.click(screen.getByText("Исправить"));
    expect(screen.getByLabelText("Сумма по документу, ₽")).toHaveValue("0.00");
    expect(screen.queryByText("Загрузить документ Альфы")).toBeNull();
  });

  it("previews the original file, requires explicit account consent and never resubmits after acceptance", async () => {
    start();
    const file = new File(["data"], "source.xml");
    request
      .mockResolvedValueOnce(annual)
      .mockRejectedValueOnce(new Error())
      .mockResolvedValueOnce({
        ...annual,
        annual: { checks: [], documents: [{ ...preview.document, id: 8 }] },
      });
    upload.mockResolvedValueOnce(preview).mockResolvedValueOnce({ id: 8 });
    await chooseFile(file);
    const save = await screen.findByText("Сохранить документ");
    expect(save).toBeDisabled();
    expect(screen.getByLabelText(/Счёт для сверки/)).toBeDisabled();
    expect(screen.getByLabelText("Год сверки")).toBeDisabled();
    expect(upload).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("checkbox", { name: /Синтетика А.*№1/ }));
    fireEvent.click(save);
    fireEvent.click(await screen.findByText("Повторить проверку"));
    expect(await screen.findByText("Документ сохранён. Сверка обновлена.")).toBeVisible();
    await waitFor(() => expect(screen.getByText("Загрузить документ Альфы")).toHaveFocus());
    expect(upload.mock.calls.map(([path]) => path)).toEqual([
      "/api/annual-tax-facts/preview",
      "/api/annual-tax-facts/confirm",
    ]);
    for (const [path, form] of upload.mock.calls) {
      expect(form.get("file")).toBe(file);
      expect(form.get("scope")).toBe("epoch");
      expect(form.get("account_id")).toBe("1");
      expect(form.get("tax_year")).toBe("2031");
      expect(form.has("previous_id")).toBe(false);
      expect(form.get("token")).toBe(path.endsWith("confirm") ? preview.token : null);
    }
  });

  it.each([
    ["alfa_xml", "source.xml", /сводный отчёт Альфы.*вне ИИС/],
    ["alfa_pdf", "source.pdf", /налоговому агенту в целом/],
    ["alfa_archive", "source.xml", /архивного счёта.*только для сверки/],
  ] as const)(
    "ties %s to the agent, requires replacement consent and retires a changed scope",
    async (format, name, consent) => {
      start();
      const broker = {
        ...annual,
        account_id: 2,
        account_name: accounts[1].name,
        account_type: "brokerage",
      };
      request
        .mockResolvedValueOnce(annual)
        .mockResolvedValueOnce(broker)
        .mockResolvedValueOnce(accounts);
      upload
        .mockResolvedValueOnce({
          ...preview,
          document: { ...preview.document, format, scope: "agent" },
          previous_id: 1,
        })
        .mockRejectedValueOnce(
          new ApiClientError(409, {
            code: "annual_tax_scope_changed",
            message: "secret.file",
            details: [],
          }),
        );
      await screen.findByText("Загрузить документ Альфы");
      fireEvent.change(screen.getByLabelText(/Счёт для сверки/), { target: { value: "2" } });
      await chooseFile(new File(["test"], name));
      const save = await screen.findByText("Заменить документ");
      expect(save).toBeDisabled();
      fireEvent.click(screen.getByRole("checkbox", { name: consent }));
      fireEvent.click(save);
      expect(await screen.findByText(/Выбери счёт снова/)).toBeVisible();
      expect(screen.getByLabelText(/Счёт для сверки/)).toHaveValue("0");
      expect(upload.mock.calls[1][1].has("previous_id")).toBe(false);
      expect(screen.queryByText(/secret.file/)).toBeNull();
    },
  );

  it.each([
    ["annual_tax_xml_scope", "другому виду счёта"],
    ["annual_tax_wrong_year", "Проверь год сверки"],
    ["annual_tax_archive_scope", "отдельного счёта"],
    ["annual_tax_other_account", "другому счёту"],
  ])("explains %s without exposing a private file name", async (code, label) => {
    start();
    request.mockResolvedValueOnce(annual);
    upload.mockRejectedValueOnce(
      new ApiClientError(422, { code, message: "secret.file", details: [] }),
    );
    await chooseFile();
    expect(await screen.findByRole("alert")).toHaveTextContent(label);
    expect(screen.queryByText(/secret.file/)).toBeNull();
    expect(screen.queryByRole("checkbox")).toBeNull();
  });

  it("skips oversized and duplicate files, and discards a late preview after cancellation", async () => {
    start();
    request.mockResolvedValueOnce(annual);
    let settle: (value: unknown) => void = () => {};
    upload
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            settle = resolve;
          }),
      )
      .mockResolvedValueOnce({ ...preview, duplicate: true });
    await chooseFile(new File([new Uint8Array(4 * 1024 * 1024 + 1)], "large.xml"));
    expect(await screen.findByRole("alert")).toHaveTextContent("до 4 МБ");
    expect(upload).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("Отмена"));
    await chooseFile();
    fireEvent.click(await screen.findByText("Отмена"));
    expect(upload.mock.calls[0][2]?.aborted).toBe(true);
    await chooseFile();
    await act(async () => settle(preview));
    expect(await screen.findByText(/Такой документ уже есть/)).toBeVisible();
    expect(screen.queryByRole("checkbox")).toBeNull();
    expect(upload).toHaveBeenCalledTimes(2);
  });

  it("never reuses a token after a lost response and offers only a fresh read", async () => {
    start();
    request
      .mockResolvedValueOnce(annual)
      .mockResolvedValueOnce(accounts)
      .mockResolvedValueOnce(annual);
    upload.mockResolvedValueOnce(preview).mockRejectedValueOnce(new Error("secret.file"));
    await chooseFile();
    fireEvent.click(await screen.findByRole("checkbox"));
    fireEvent.click(screen.getByText("Сохранить документ"));
    expect(await screen.findByRole("alert")).toHaveTextContent("Документ мог сохраниться");
    expect(screen.queryByText(/secret.file/)).toBeNull();
    expect(screen.queryByText("Сохранить документ")).toBeNull();
    fireEvent.click(screen.getByText("Перечитать"));
    expect(await screen.findByText("Загрузить документ Альфы")).toBeVisible();
    expect(upload).toHaveBeenCalledTimes(2);
  });
});

describe("Годовая сверка", () => {
  it("requires reselection when a reused id points at another name or type", async () => {
    start();
    const other = { ...initial, account_name: "Новый счёт", account_type: "brokerage" };
    request
      .mockResolvedValueOnce(initial)
      .mockResolvedValueOnce(accounts)
      .mockResolvedValueOnce(other)
      .mockResolvedValueOnce([
        { ...accounts[0], name: other.account_name, account_type: other.account_type },
      ])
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
      .mockResolvedValueOnce(accounts)
      .mockResolvedValueOnce({ ...initial, scope: "replacement" })
      .mockResolvedValueOnce(accounts);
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
      .mockResolvedValueOnce(replacement)
      .mockResolvedValueOnce({ ...initial, ...reportForReplacement, scope: "replacement" });
    fireEvent.click(await screen.findByText("Исправить"));
    fireEvent.change(screen.getByLabelText("Сумма по документу, ₽"), { target: { value: "1,25" } });
    fireEvent.click(screen.getByText("Сохранить строку"));
    expect(await screen.findByRole("alert")).toHaveTextContent("Проверь период");
    expect(screen.getByLabelText("Сумма по документу, ₽")).toHaveValue("1,25");
    fireEvent.click(screen.getByText("Сохранить строку"));
    await screen.findByText(/Выбери счёт снова/);
    expect(screen.queryByText("Сохранить строку")).toBeNull();
    expect(screen.queryByText("Добавить строку документа")).toBeNull();
    const select = screen.getByLabelText(/Счёт для сверки/);
    expect(select).toHaveValue("0");
    expect(screen.queryByRole("option", { name: /№1$/ })).toBeNull();
    fireEvent.change(select, { target: { value: "7" } });
    fireEvent.click(await screen.findByText("Добавить строку документа"));
    expect(request.mock.calls.at(-1)?.[0]).toBe("/api/annual-tax-facts?account_id=7&tax_year=2031");
    expect(screen.getByLabelText("Сумма по документу, ₽")).toHaveValue("");
  });
  it("refreshes a missing account, handles failure and an empty list, and never chooses its replacement", async () => {
    start();
    request
      .mockRejectedValueOnce(
        new ApiClientError(404, { code: "not_found", message: "deleted", details: [] }),
      )
      .mockRejectedValueOnce(new Error())
      .mockResolvedValueOnce([{ id: 9, name: "Другой", account_type: "cash" }])
      .mockResolvedValueOnce(replacement);
    await screen.findByText(/Не удалось получить счета/);
    expect(screen.getByLabelText(/Счёт для сверки/)).toBeDisabled();
    fireEvent.click(screen.getByText("Перечитать"));
    await screen.findByText(/пока нет брокерских/);
    fireEvent.click(screen.getByText("Перечитать"));
    await screen.findByRole("option", { name: /№7$/ });
    expect(screen.getByLabelText(/Счёт для сверки/)).toHaveValue("0");
    expect(request.mock.calls.slice(2).map(([path]) => path)).toEqual([
      "/api/accounts",
      "/api/accounts",
      "/api/accounts",
    ]);
    expect(screen.queryByText("Добавить строку документа")).toBeNull();
  });
  it("drops deleted accounts on manual refresh while retaining the year", async () => {
    start();
    request
      .mockResolvedValueOnce(initial)
      .mockResolvedValueOnce({ ...initial, tax_year: 2032 })
      .mockResolvedValueOnce(replacement);
    await screen.findByText("Добавить строку документа");
    fireEvent.change(screen.getByLabelText("Год сверки"), { target: { value: "2032" } });
    await screen.findByText("Добавить строку документа");
    fireEvent.click(screen.getByText("Перечитать"));
    await screen.findByRole("option", { name: /№7$/ });
    expect(screen.getByLabelText("Год сверки")).toHaveValue(2032);
    expect(screen.getByLabelText(/Счёт для сверки/)).toHaveValue("0");
    expect(screen.queryByText("Добавить строку документа")).toBeNull();
  });
  it("restores the withdrawn head as a new revision", async () => {
    start();
    request
      .mockResolvedValueOnce({
        ...initial,
        withdrawn: [[{ id: 2, document: { ...doc, withdrawn: true } }]],
      })
      .mockResolvedValueOnce({ id: 3 })
      .mockRejectedValueOnce(new Error())
      .mockResolvedValueOnce(saved);
    fireEvent.click(await screen.findByText("Восстановить или исправить"));
    expect(screen.queryByText("Отозвать строку")).toBeNull();
    fireEvent.click(screen.getByText("Сохранить строку"));
    fireEvent.click(await screen.findByText("Повторить проверку"));
    await screen.findByText("Расходится");
    expect(request.mock.calls[2][1]).toMatchObject({
      method: "POST",
      body: { previous_id: 2, document: doc },
    });
  });

  it("replays only the exact withdrawal on lost POST, then uses GET only for failed verification", async () => {
    start();
    const confirm = vi.spyOn(window, "confirm").mockReturnValueOnce(true);
    request
      .mockResolvedValueOnce(saved)
      .mockRejectedValueOnce(
        new ApiClientError(0, { code: "network_error", message: "offline", details: [] }),
      )
      .mockResolvedValueOnce({ id: 4 })
      .mockRejectedValueOnce(new Error())
      .mockResolvedValueOnce({
        ...initial,
        withdrawn: [[...saved.rows[0].history, { id: 4, document: { ...doc, withdrawn: true } }]],
      });
    fireEvent.click(await screen.findByText("Исправить"));
    fireEvent.click(screen.getByText("Отозвать строку"));
    confirm.mockReturnValueOnce(false);
    fireEvent.click(await screen.findByText("Отменить ввод и перечитать"));
    expect(confirm).toHaveBeenLastCalledWith(
      expect.stringContaining("Изменение могло сохраниться. Черновик будет сброшен"),
    );
    expect(request).toHaveBeenCalledTimes(3);
    expect(screen.getByLabelText("Сумма по документу, ₽")).toHaveValue("0.00");
    confirm.mockRestore();
    fireEvent.click(await screen.findByText("Повторить отзыв"));
    const check = await screen.findByText("Повторить проверку");
    expect(screen.getByText("Перечитать")).toBeVisible();
    expect(screen.queryByText("Отменить ввод и перечитать")).toBeNull();
    expect(screen.queryByText("Сохранить строку")).toBeNull();
    fireEvent.click(check);
    await screen.findByText("Строка отозвана.");
    await waitFor(() => expect(screen.getByText("Добавить строку документа")).toHaveFocus());
    expect(request.mock.calls[2][1]).toMatchObject({
      body: { previous_id: 3, document: { withdrawn: true } },
    });
    expect(request.mock.calls[3]).toEqual(request.mock.calls[2]);
    expect(request.mock.calls.slice(2).map(([, init]) => init?.method)).toEqual([
      "POST",
      "POST",
      "GET",
      "GET",
    ]);
  });
  it.each([true, false])(
    "requires discard confirmation only before POST acknowledgement (%s)",
    async (lostAck) => {
      start();
      const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);
      try {
        request.mockResolvedValueOnce(saved);
        if (!lostAck) request.mockResolvedValueOnce({ id: 4 });
        request.mockRejectedValueOnce(new Error()).mockRejectedValueOnce(new Error());
        fireEvent.click(await screen.findByText("Исправить"));
        fireEvent.click(screen.getByText("Сохранить строку"));
        fireEvent.click(
          await screen.findByText(lostAck ? "Отменить ввод и перечитать" : "Перечитать"),
        );
        await screen.findByText(/Не удалось получить счета/);
        expect(confirm).toHaveBeenCalledTimes(lostAck ? 1 : 0);
        expect(screen.queryByLabelText("Сумма по документу, ₽")).toBeNull();
        expect(request.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(1);
      } finally {
        confirm.mockRestore();
      }
    },
  );
  it.each(["scope", "version"])(
    "does not confirm a stale %s after readback retry",
    async (reason) => {
      start();
      const history = [
        ...saved.rows[0].history,
        { id: 4, document: doc },
        { id: 5, document: doc },
      ];
      request
        .mockResolvedValueOnce(saved)
        .mockResolvedValueOnce({ id: 4 })
        .mockRejectedValueOnce(new Error())
        .mockResolvedValueOnce({
          ...saved,
          scope: reason === "scope" ? "changed" : "epoch",
          rows: [{ ...saved.rows[0], history }],
        })
        .mockResolvedValueOnce(replacement);
      fireEvent.click(await screen.findByText("Исправить"));
      fireEvent.click(screen.getByText("Сохранить строку"));
      fireEvent.click(await screen.findByText("Повторить проверку"));
      await screen.findByText(
        reason === "scope" ? /Выбери счёт снова/ : /После записи строка изменилась/,
      );
      expect(screen.queryByText("Строка сохранена.")).toBeNull();
      expect(request.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(1);
    },
  );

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
      .mockResolvedValueOnce(accounts)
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
    await act(async () => complete(saved));
    await waitFor(() => expect(request).toHaveBeenCalledTimes(5));
    expect(screen.queryByText("Справка А")).toBeNull();
    expect(request.mock.calls[4][0]).toBe("/api/annual-tax-facts?account_id=2&tax_year=2031");
  });
  it("retains the exact draft after failed readback and confirms the retry", async () => {
    start();
    request
      .mockResolvedValueOnce(initial)
      .mockResolvedValueOnce({ id: 3 })
      .mockRejectedValueOnce(new Error())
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
    fireEvent.click(await screen.findByText("Повторить проверку"));
    await screen.findByText("Расходится");
    expect(screen.getByText("0 ₽")).toBeVisible();
    expect(request.mock.calls.slice(2).map(([, init]) => init?.method)).toEqual([
      "POST",
      "GET",
      "GET",
    ]);
    expect(request.mock.calls[2][1]).toMatchObject({
      method: "POST",
      body: { account_id: 1, tax_year: 2031, scope: "epoch", document: doc },
    });
  });
});
