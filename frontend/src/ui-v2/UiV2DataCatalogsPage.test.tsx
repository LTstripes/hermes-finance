import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { createAccount, deleteAccount, listAccounts, updateAccount } from "../api/accounts";
import { subscribeApiWrites } from "../api/client";
import { discoverInstrumentMapping, getInstrumentMapping } from "../api/instrumentMappings";
import { listMonths } from "../api/months";
import { deleteInstrument, getInstrumentCleanup, listInstruments } from "../api/instruments";
import type { BrokerIdentityMapping } from "../api/brokerIdentityMappings";
import type { InstrumentCleanup, InstrumentMarketMapping } from "../api/types";
import UiV2DataCatalogsPage from "./UiV2DataCatalogsPage";

vi.mock("../api/accounts", () => ({
  createAccount: vi.fn(),
  deleteAccount: vi.fn(),
  listAccounts: vi.fn(),
  updateAccount: vi.fn(),
}));

vi.mock("../api/instrumentMappings", () => ({
  deleteInstrumentMapping: vi.fn(),
  deleteInstrumentMappingExclusion: vi.fn(),
  discoverInstrumentMapping: vi.fn(),
  getInstrumentMapping: vi.fn(),
  putInstrumentMapping: vi.fn(),
  putInstrumentMappingExclusion: vi.fn(),
}));

vi.mock("../api/months", () => ({ listMonths: vi.fn() }));

vi.mock("../api/instruments", () => ({
  createInstrument: vi.fn(),
  deleteInstrument: vi.fn(),
  getInstrumentCleanup: vi.fn(),
  listInstruments: vi.fn(),
  updateInstrument: vi.fn(),
}));

const account = {
  id: 1,
  name: "Синтетический брокерский счёт",
  account_type: "brokerage",
  status: "active",
  external_code: null,
  include_in_capital: true,
  include_in_returns: false,
  notes: null,
};

const hiddenAccount = {
  ...account,
  id: 2,
  name: "Синтетический закрытый счёт",
  status: "hidden",
};

const instrument = {
  id: 10,
  name: "Синтетическая облигация",
  instrument_type: "bond",
  isin: "RU000A000001",
  ticker: "SYNB",
  moex_secid: null,
  currency: "RUB",
  nominal_value: { amount: "1000.00", currency: "RUB" },
  is_active: true,
  manual_price_allowed: true,
  notes: null,
};

function mappingView(overrides: Partial<InstrumentMarketMapping> = {}): InstrumentMarketMapping {
  return {
    instrument_id: instrument.id,
    state: "unmapped",
    identity: null,
    instrument_isin: instrument.isin,
    legacy_moex_secid: instrument.moex_secid,
    ...overrides,
  };
}

function cleanupView(overrides: Partial<InstrumentCleanup> = {}): InstrumentCleanup {
  return {
    instrument_id: instrument.id,
    can_delete: true,
    status: "deletable",
    reason_code: "unused",
    message: "Инструмент не используется. Его можно удалить после явного подтверждения.",
    references: [],
    active_duplicates: [],
    ...overrides,
  };
}

function brokerMapping(): BrokerIdentityMapping {
  return {
    mapping_id: 20,
    provider: "alfa_pro",
    subject_kind: "account",
    provider_identity: "SYN-CATALOG-ACCOUNT-001",
    hermes_target_id: account.id,
    status: "effective",
    observed_isin: null,
    confirmed_at: "2031-08-31T12:00:00Z",
    source_as_of: null,
    captured_at: null,
    predecessor_mapping_id: null,
    successor_mapping_id: null,
    revoked_at: null,
    revoke_reason: null,
  };
}

const listAccountsMock = vi.mocked(listAccounts);
const createAccountMock = vi.mocked(createAccount);
const updateAccountMock = vi.mocked(updateAccount);
const deleteAccountMock = vi.mocked(deleteAccount);
const listInstrumentsMock = vi.mocked(listInstruments);
const deleteInstrumentMock = vi.mocked(deleteInstrument);
const getInstrumentCleanupMock = vi.mocked(getInstrumentCleanup);
const getInstrumentMappingMock = vi.mocked(getInstrumentMapping);
const discoverInstrumentMappingMock = vi.mocked(discoverInstrumentMapping);
const listMonthsMock = vi.mocked(listMonths);

const brokerFetchMock = vi.fn();

function renderPage(
  path = "/v2/data/catalogs",
  queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  }),
) {
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[path]}>
        <UiV2DataCatalogsPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("UiV2DataCatalogsPage", () => {
  afterEach(() => vi.unstubAllGlobals());
  beforeEach(() => {
    vi.clearAllMocks();
    brokerFetchMock.mockImplementation(async () => new Response(JSON.stringify([])));
    vi.stubGlobal("fetch", brokerFetchMock);
    listMonthsMock.mockResolvedValue([
      {
        id: 12,
        year: 2031,
        month: 8,
        status: "draft",
        snapshot_date: "2031-08-30",
        source: "manual",
      },
    ]);
    listAccountsMock.mockResolvedValue([account, hiddenAccount]);
    createAccountMock.mockResolvedValue(account);
    updateAccountMock.mockResolvedValue(account);
    deleteAccountMock.mockResolvedValue(undefined);
    listInstrumentsMock.mockResolvedValue([instrument]);
    getInstrumentMappingMock.mockImplementation(async (id) => mappingView({ instrument_id: id }));
    getInstrumentCleanupMock.mockResolvedValue(cleanupView());
    deleteInstrumentMock.mockResolvedValue(undefined);
    discoverInstrumentMappingMock.mockResolvedValue({
      status: "ok",
      message: null,
      candidates: [],
      rejected: [],
    });
  });

  it("renders native catalog semantics without probing a provider", async () => {
    renderPage();

    expect(await screen.findByTestId("catalog-accounts")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Счета и инструменты" })).toBeInTheDocument();
    expect(screen.getAllByRole("columnheader", { name: "Учёт" })).toHaveLength(2);
    expect(screen.getByRole("row", { name: /Синтетический закрытый счёт/ })).toBeVisible();
    expect(screen.queryByRole("columnheader", { name: "В капитале" })).toBeNull();
    expect(screen.queryByRole("columnheader", { name: "В доходности" })).toBeNull();
    const activeRow = screen.getByRole("row", { name: /Синтетический брокерский счёт/ });
    expect(within(activeRow).getByText("не в доходности")).toBeInTheDocument();
    expect(within(activeRow).getAllByRole("button")).toHaveLength(2);
    expect(screen.queryByRole("menuitem")).toBeNull();
    expect(discoverInstrumentMappingMock).not.toHaveBeenCalled();
  });

  it("opens mappings from a deep link and preserves the selected month", async () => {
    renderPage("/v2/data/catalogs?month=12&tab=mappings");
    expect(await screen.findByTestId("catalog-mappings")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Постоянные сопоставления" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(screen.getByTestId("data-month-context")).toHaveTextContent("Август 2031");
  });

  it("omits accounting defaults and legacy import captions", async () => {
    listAccountsMock.mockResolvedValue([
      { ...account, include_in_returns: true, external_code: "legacy:synthetic" },
    ]);
    renderPage();
    await screen.findByTestId("catalog-accounts");
    expect(screen.queryByRole("columnheader", { name: "Учёт" })).toBeNull();
    expect(screen.queryByText("Импортирован из прежней версии")).toBeNull();
    expect(screen.queryByText("Изменяет данные")).toBeNull();
  });

  it("clears a comment without review and lets the owner cancel an affected account edit", async () => {
    const user = userEvent.setup();
    const confirm = vi.fn(() => false);
    vi.stubGlobal("confirm", confirm);
    listAccountsMock.mockResolvedValue([{ ...account, notes: "Подушка" }]);
    renderPage();
    const row = await screen.findByRole("row", { name: /Синтетический брокерский счёт/ });
    await user.click(within(row).getByRole("button", { name: "Изменить" }));
    await user.clear(screen.getByLabelText("Заметка"));
    await user.click(screen.getByRole("button", { name: "Сохранить" }));
    await waitFor(() =>
      expect(updateAccountMock).toHaveBeenCalledWith(
        account.id,
        expect.objectContaining({ notes: "" }),
      ),
    );
    expect(confirm).not.toHaveBeenCalled();
    brokerFetchMock.mockImplementation(
      async () =>
        new Response(
          JSON.stringify([{ account: account.name, date: "2030-01-17", role: "account_funding" }]),
        ),
    );
    await user.click(
      await screen.findByRole("button", { name: `Действия для счёта ${account.name}` }),
    );
    await user.click(screen.getByRole("menuitem", { name: "Скрыть" }));
    await waitFor(() =>
      expect(confirm).toHaveBeenCalledWith(expect.stringContaining("2030-01-17 · пополнение")),
    );
    expect(updateAccountMock).toHaveBeenCalledTimes(1);
  });

  it("requires explicit account mutations and confirmation for deletion", async () => {
    const user = userEvent.setup();
    renderPage();

    await user.click(await screen.findByRole("button", { name: "Создать счёт" }));
    await user.type(screen.getByLabelText("Название"), "Новый синтетический счёт");
    await user.click(screen.getByRole("button", { name: "Создать" }));
    await waitFor(() =>
      expect(createAccountMock).toHaveBeenCalledWith(
        expect.objectContaining({
          name: "Новый синтетический счёт",
          include_in_capital: true,
          include_in_returns: true,
        }),
      ),
    );

    await user.click(screen.getByRole("button", { name: `Действия для счёта ${account.name}` }));
    await user.click(screen.getByRole("menuitem", { name: "Скрыть" }));
    await waitFor(() =>
      expect(updateAccountMock).toHaveBeenCalledWith(account.id, { status: "hidden" }),
    );

    const accountRow = screen.getByRole("row", { name: /Синтетический брокерский счёт/ });
    await user.click(within(accountRow).getByRole("button", { name: /Действия для счёта/ }));
    await user.click(screen.getByRole("menuitem", { name: "Удалить" }));
    const dialog = screen.getByRole("alertdialog");
    expect(dialog).toHaveTextContent("явное удаление записи справочника");
    expect(deleteAccountMock).not.toHaveBeenCalled();
    await user.click(within(dialog).getByRole("button", { name: "Удалить" }));
    await waitFor(() => expect(deleteAccountMock).toHaveBeenCalledWith(account.id));
  });

  it("keeps instrument cleanup fail-closed and discovery explicit", async () => {
    const user = userEvent.setup();
    getInstrumentCleanupMock.mockResolvedValue(
      cleanupView({
        can_delete: false,
        status: "protected",
        reason_code: "historical_referenced",
        message: "Нельзя удалить: инструмент используется в закрытой истории.",
      }),
    );
    discoverInstrumentMappingMock.mockResolvedValue({
      status: "ok",
      message: "Синтетических кандидатов не найдено.",
      candidates: [],
      rejected: [],
    });
    renderPage();

    await user.click(await screen.findByRole("tab", { name: /Инструменты/ }));
    expect(await screen.findByText("Синтетическая облигация")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Действия для инструмента/ }));
    await user.click(screen.getByRole("menuitem", { name: "Настроить источник" }));
    expect(discoverInstrumentMappingMock).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Найти в T-Invest" }));
    await waitFor(() =>
      expect(discoverInstrumentMappingMock).toHaveBeenCalledWith(10, { provider: "t_invest" }),
    );

    await user.click(screen.getByRole("button", { name: "Закрыть" }));
    const instrumentRow = screen.getByRole("row", { name: /Синтетическая облигация/ });
    await user.click(
      within(instrumentRow).getByRole("button", { name: /Действия для инструмента/ }),
    );
    await user.click(screen.getByRole("menuitem", { name: "Удалить" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).toHaveTextContent("Нельзя удалить");
    await user.click(within(dialog).getByRole("button", { name: "Понятно" }));
    expect(deleteInstrumentMock).not.toHaveBeenCalled();
  });

  it("reads historical broker mappings without offering mutations", async () => {
    brokerFetchMock.mockImplementation(async () => new Response(JSON.stringify([brokerMapping()])));
    const user = userEvent.setup();
    renderPage();

    await user.click(await screen.findByRole("tab", { name: /Постоянные сопоставления/ }));
    expect(await screen.findByText("SYN-CATALOG-ACCOUNT-001")).toBeInTheDocument();
    expect(brokerFetchMock.mock.calls.map(([url, options]) => [url, options.method])).toEqual([
      ["/api/broker-identity-mappings", "GET"],
    ]);
  });
  describe("регистрационные номера", () => {
    const path = "/v2/data/catalogs?month=12&tab=registrations";
    const endpoint = "/api/security-reg-isin-mappings";
    const previous = {
      id: 5,
      reg_number: "1-01-00001-A",
      isin: "RU000A000002",
      updated_at: "2031-08-01T12:00:00Z",
      instrument_id: 7,
      instrument_name: "Прежняя бумага",
      note: "Назначено вручную",
    };
    const target = {
      instrument_id: instrument.id,
      instrument_name: instrument.name,
      isin: instrument.isin,
    };
    const current = { ...previous, ...target, updated_at: "2031-08-02T12:00:00Z" };
    const draft = {
      id: 4,
      date: "2031-08-01",
      amount_kopecks: "123456",
      currency: "RUB",
      classification: "coupon",
      instrument_name: previous.instrument_name,
      will_link: true,
    };
    const preview = {
      current: previous,
      target,
      preview_token: "synthetic",
      reference_conflict: true,
      drafts: [draft, { ...draft, id: 6, classification: "dividend", will_link: false }],
    };
    const body = {
      reg_number: previous.reg_number,
      expected_isin: previous.isin,
      expected_updated_at: previous.updated_at,
      instrument_id: instrument.id,
      isin: instrument.isin,
    };
    const list = () => Response.json({ mappings: [previous] });
    const refreshed = () => Response.json({ mappings: [current] });
    const rejection = (message: string) =>
      Response.json({ error: { code: "conflict", message, details: [] } }, { status: 409 });

    beforeEach(() => {
      // jsdom does not implement the native modal dialog methods.
      const prototype = HTMLDialogElement.prototype;
      if (typeof prototype.showModal === "function") return;
      prototype.showModal = function () {
        this.open = true;
      };
      prototype.close = function () {
        this.open = false;
      };
      return () => {
        Reflect.deleteProperty(prototype, "showModal");
        Reflect.deleteProperty(prototype, "close");
      };
    });

    async function check(user: ReturnType<typeof userEvent.setup>) {
      await user.click(await screen.findByRole("button", { name: "Исправить" }));
      await user.selectOptions(await screen.findByLabelText("Новая бумага"), String(instrument.id));
      await user.click(screen.getByRole("button", { name: "Проверить изменения" }));
    }

    it("shows only the affected drafts, requires confirmation, refreshes suggestions and verifies GET", async () => {
      const user = userEvent.setup();
      const query = new QueryClient();
      const key = ["source-intakes", 12];
      query.setQueryData(key, ["old suggestion"]);
      const write = vi.fn();
      const unsubscribe = subscribeApiWrites(write);
      brokerFetchMock
        .mockResolvedValueOnce(list())
        .mockResolvedValueOnce(Response.json(preview))
        .mockResolvedValueOnce(Response.json({ mapping: current, changed: 2 }))
        .mockResolvedValueOnce(refreshed());
      try {
        renderPage(path, query);
        expect(await screen.findByText(previous.note)).toBeInTheDocument();
        expect(screen.getByRole("tab", { name: "Регистрационные номера" })).toHaveAttribute(
          "aria-selected",
          "true",
        );
        expect(screen.getByTestId("data-month-context")).toHaveTextContent("Август 2031");
        await check(user);
        const dialog = screen.getByRole("dialog");
        expect(await within(dialog).findByText(/Будет ·/)).toHaveFocus();
        expect(dialog).toHaveTextContent(previous.isin);
        expect(dialog).toHaveTextContent(instrument.isin);
        expect(dialog).toHaveTextContent("T-Invest предлагает другой ISIN");
        expect(dialog).toHaveTextContent("01.08.2031 · Купон");
        expect(dialog).toHaveTextContent("1 234,56 ₽");
        expect(dialog).toHaveTextContent("Дивиденд");
        expect(dialog).toHaveTextContent("Нужно выбрать бумагу вручную");
        expect(dialog).toHaveTextContent("Закрытые месяцы");
        expect(write).not.toHaveBeenCalled();
        expect(query.getQueryData(key)).toBeDefined();
        await user.click(screen.getByRole("button", { name: "Подтвердить исправление" }));
        expect(await screen.findByText(/Исправление сохранено/)).toHaveFocus();
        expect(screen.getByRole("row", { name: /1-01-00001-A/ })).toHaveTextContent(
          instrument.name,
        );
        expect(query.getQueryData(key)).toBeUndefined();
        expect(write).toHaveBeenCalledTimes(1);
        expect(
          brokerFetchMock.mock.calls.map(([url, options]) => [
            url,
            options.method,
            options.body && JSON.parse(options.body),
          ]),
        ).toEqual([
          [endpoint, "GET", undefined],
          [`${endpoint}/5/preview`, "POST", body],
          [`${endpoint}/5`, "PUT", { ...body, preview_token: "synthetic" }],
          [endpoint, "GET", undefined],
        ]);
      } finally {
        unsubscribe();
      }
    });

    it("reads again on entry after restore and hides a failed or empty list", async () => {
      const user = userEvent.setup();
      const query = new QueryClient({ defaultOptions: { queries: { retry: false } } });
      brokerFetchMock
        .mockResolvedValueOnce(list())
        .mockResolvedValueOnce(Response.json(preview))
        .mockRejectedValueOnce(new Error("offline"))
        .mockResolvedValueOnce(Response.json({ mappings: [] }))
        .mockResolvedValueOnce(refreshed());
      const page = renderPage(path, query);
      await check(user);
      expect(await screen.findByText("Подтвердить исправление")).toBeInTheDocument();
      page.unmount();
      query.clear();
      renderPage(path, query);
      expect(await screen.findByText("Не удалось загрузить связи")).toBeInTheDocument();
      expect(screen.queryByText("Подтвердить исправление")).toBeNull();
      expect(screen.queryByText(previous.isin)).toBeNull();
      await user.click(screen.getByRole("button", { name: "Повторить" }));
      expect(await screen.findByText(/Пока нет сохранённых связей/)).toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: "Обновить" }));
      expect(await screen.findByText(current.isin)).toBeInTheDocument();
    });

    it("never offers confirmation for a preview with a different target", async () => {
      const user = userEvent.setup();
      brokerFetchMock
        .mockResolvedValueOnce(list())
        .mockResolvedValueOnce(
          Response.json({ ...preview, target: { ...target, instrument_id: 89 } }),
        );
      renderPage(path);
      await check(user);
      expect(await screen.findByText(/Проверка не подтвердила/)).toBeInTheDocument();
      expect(screen.queryByText("Подтвердить исправление")).toBeNull();
      await user.click(screen.getByRole("button", { name: "Отмена" }));
      await user.click(screen.getByRole("button", { name: "Закрыть" }));
    });

    it("guards dirty edits and retires consent when the target changes", async () => {
      const user = userEvent.setup();
      listInstrumentsMock.mockResolvedValue([
        instrument,
        { ...instrument, id: 8, isin: "RU000A000003" },
        { ...instrument, id: 9, isin: previous.isin },
      ]);
      brokerFetchMock
        .mockResolvedValueOnce(list())
        .mockResolvedValueOnce(Response.json({ ...preview, drafts: [] }));
      renderPage(path);
      await check(user);
      expect(await screen.findByText(/нет строк для изменения/)).toBeInTheDocument();
      expect(screen.getAllByRole("option")).toHaveLength(3);
      await user.selectOptions(screen.getByLabelText("Новая бумага"), "8");
      expect(screen.queryByText("Подтвердить исправление")).toBeNull();
      const unload = new Event("beforeunload", { cancelable: true });
      window.dispatchEvent(unload);
      expect(unload.defaultPrevented).toBe(true);
      await user.click(screen.getByRole("button", { name: "Отмена" }));
      await user.click(screen.getByRole("button", { name: "Остаться" }));
      expect(screen.getByLabelText("Новая бумага")).toHaveValue("8");
      await user.click(screen.getByRole("button", { name: "Отмена" }));
      await user.click(screen.getByRole("button", { name: "Закрыть" }));
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(brokerFetchMock).toHaveBeenCalledTimes(2);
    });

    it("allows only GET recovery after a lost reply and failed readback", async () => {
      const user = userEvent.setup();
      brokerFetchMock
        .mockResolvedValueOnce(list())
        .mockResolvedValueOnce(Response.json(preview))
        .mockRejectedValueOnce(new Error("lost"))
        .mockRejectedValueOnce(new Error("offline"))
        .mockResolvedValueOnce(refreshed());
      renderPage(path);
      await check(user);
      await user.click(await screen.findByText("Подтвердить исправление"));
      expect(await screen.findByText(/Результат не подтверждён/)).toBeInTheDocument();
      expect(screen.queryByText("Подтвердить исправление")).toBeNull();
      await user.click(screen.getByText("Перечитать связи"));
      expect(await screen.findByText(/уже указан выбранный ISIN/)).toHaveTextContent(
        instrument.isin,
      );
      expect(screen.queryByText(/Исправление сохранено/)).toBeNull();
      expect(brokerFetchMock.mock.calls.map(([, options]) => options.method)).toEqual([
        "GET",
        "POST",
        "PUT",
        "GET",
        "GET",
      ]);
    });

    it.each(["conflict", "revision"])("does not confirm a raced correction (%s)", async (kind) => {
      const user = userEvent.setup();
      brokerFetchMock
        .mockResolvedValueOnce(list())
        .mockResolvedValueOnce(Response.json(preview))
        .mockResolvedValueOnce(
          kind === "conflict"
            ? rejection("security_reg_mapping_stale")
            : Response.json({ mapping: current, changed: 2 }),
        )
        .mockResolvedValueOnce(
          Response.json({ mappings: [{ ...current, updated_at: "2031-08-03T12:00:00Z" }] }),
        );
      renderPage(path);
      await check(user);
      await user.click(await screen.findByText("Подтвердить исправление"));
      expect(
        await screen.findByText(
          kind === "conflict" ? /Данные изменились/ : /Исправление не подтверждено/,
        ),
      ).toHaveTextContent(current.isin);
      expect(screen.queryByText(/Исправление сохранено/)).toBeNull();
      expect(screen.queryByText("Подтвердить исправление")).toBeNull();
    });

    it.each(["Остаться", "Перейти без проверки"])(
      "keeps Back truthful after readback failure — %s",
      async (choice) => {
        const user = userEvent.setup();
        let release!: (response: Response) => void;
        const pending = new Promise<Response>((resolve) => {
          release = resolve;
        });
        brokerFetchMock
          .mockResolvedValueOnce(list())
          .mockResolvedValueOnce(Response.json(preview))
          .mockReturnValueOnce(pending)
          .mockRejectedValueOnce(new Error("offline"));
        if (choice === "Остаться") brokerFetchMock.mockResolvedValueOnce(refreshed());
        renderPage(path);
        await check(user);
        await user.click(await screen.findByText("Подтвердить исправление"));
        await screen.findByText("Сохраняем исправление…");
        window.history.back();
        expect(await screen.findByText("Сохранение ещё не подтверждено")).toBeVisible();
        release(Response.json({ mapping: current, changed: 2 }));
        await screen.findByText(/Не удалось перечитать справочник/);
        expect(screen.getByRole("alertdialog")).toHaveTextContent("Результат не подтверждён");
        if (choice === "Перейти без проверки") {
          const go = vi.spyOn(window.history, "go").mockImplementation(() => {});
          try {
            await user.click(screen.getByRole("button", { name: choice }));
            await waitFor(() => expect(go).toHaveBeenCalledWith(-2));
            expect(brokerFetchMock.mock.calls.map(([, options]) => options.method)).toEqual([
              "GET",
              "POST",
              "PUT",
              "GET",
            ]);
          } finally {
            go.mockRestore();
          }
          return;
        }
        await user.click(screen.getByRole("button", { name: "Остаться" }));
        await user.click(screen.getByText("Перечитать связи"));
        expect(await screen.findByText(/Исправление сохранено/)).toHaveFocus();
        expect(brokerFetchMock.mock.calls.map(([, options]) => options.method)).toEqual([
          "GET",
          "POST",
          "PUT",
          "GET",
          "GET",
        ]);
      },
    );

    it.each(["PUT", "GET"])(
      "dismisses Back during %s when the independent read succeeds",
      async (step) => {
        const user = userEvent.setup();
        let release!: (response: Response) => void;
        const pending = new Promise<Response>((resolve) => {
          release = resolve;
        });
        const ack = Response.json({ mapping: current, changed: 2 });
        brokerFetchMock
          .mockResolvedValueOnce(list())
          .mockResolvedValueOnce(Response.json(preview))
          .mockReturnValueOnce(step === "PUT" ? pending : Promise.resolve(ack))
          .mockReturnValueOnce(step === "GET" ? pending : Promise.resolve(refreshed()));
        renderPage(path);
        await check(user);
        await user.click(await screen.findByText("Подтвердить исправление"));
        await screen.findByText(
          step === "PUT" ? "Сохраняем исправление…" : "Проверяем сохранённую связь…",
        );
        const protectedEntry = window.history.state.monthNavigationGuard;
        expect(protectedEntry).toBeTruthy();
        window.history.back();
        expect(await screen.findByText("Сохранение ещё не подтверждено")).toBeVisible();
        release(step === "PUT" ? ack : refreshed());
        expect(await screen.findByText(/Исправление сохранено/)).toHaveFocus();
        await waitFor(() =>
          expect(window.history.state?.monthNavigationGuard).not.toBe(protectedEntry),
        );
        await user.tab();
        const edit = screen.getByRole("button", { name: "Исправить" });
        expect(edit).toHaveFocus();
        await user.click(edit);
        expect(screen.queryByRole("alertdialog")).toBeNull();
        await user.click(screen.getByRole("button", { name: "Отмена" }));
      },
    );

    it.each([
      ["security_reg_mapping_in_use", /подтверждённую выплату или её сверку/],
      [
        "payout_involved_scope_requires_reopen",
        /закрытый период сверки выплат. Повторная проверка не поможет/,
      ],
    ] as const)("explains %s and does not offer a write", async (code, message) => {
      const user = userEvent.setup();
      brokerFetchMock
        .mockResolvedValueOnce(list())
        .mockResolvedValueOnce(rejection(code))
        .mockResolvedValueOnce(list());
      renderPage(path);
      await check(user);
      expect(await screen.findByText(message)).toBeInTheDocument();
      expect(brokerFetchMock.mock.calls.map(([, options]) => options.method)).toEqual([
        "GET",
        "POST",
        "GET",
      ]);
    });
  });

  it("scrolls the IIS forms into view when Данные ИИС is pressed", async () => {
    const scrollIntoView = vi.fn();
    Element.prototype.scrollIntoView = scrollIntoView;
    listAccountsMock.mockResolvedValue([
      { ...account, id: 7, name: "Синтетический ИИС", account_type: "iis" },
      hiddenAccount,
    ]);
    renderPage();
    const button = await screen.findByRole("button", { name: "Данные ИИС" });
    await userEvent.click(button);
    await waitFor(() => expect(scrollIntoView).toHaveBeenCalled());
    expect(scrollIntoView.mock.calls[0][0]).toEqual({ behavior: "smooth", block: "start" });
  });
});
