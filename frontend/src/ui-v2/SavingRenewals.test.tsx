import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { apiRequest } from "../api/client";
import { SavingRenewals } from "./SavingRenewals";
import type { MonthEditorContext } from "./UiV2MonthEditorPage";

vi.mock("../api/client", () => ({ apiRequest: vi.fn(), formatApiError: (e: Error) => e.message }));
const leg = {
  ordinal: 1,
  occurrences: 1,
  booked: "2030-05-01",
  amount: "101.50",
  account_key: "transit",
  suffix: "0022",
  reserved_by: null,
};
const bank = [
  {
    ...leg,
    key: "a",
    kind: "deposit_opening",
    account_key: "new",
    suffix: "0033",
    maturity: "2030-06-15",
  },
  { ...leg, key: "b", kind: "bridge" },
  { ...leg, key: "c", kind: "principal", booked: "2030-04-30", amount: "100.00" },
  { ...leg, key: "d", kind: "deposit_interest", booked: "2030-04-30", amount: "1.50" },
];
const proposal = {
  month_id: 2,
  token: "synthetic-receipt",
  item: {
    kind: "deposit",
    previous_id: 1,
    target_id: 1,
    opened: leg.booked,
    reference: "Договор А",
    source: "statement",
    maturity: "2030-06-15",
    rate: "12.55",
    legs: {},
    missing: [],
    amounts: {
      opening: "101.50",
      returned: "100.00",
      interest: "1.50",
      remaining: "0.00",
      unallocated: "0.00",
    },
    previous_terms: null,
  },
};
const state = {
  month_id: 2,
  start: leg.booked,
  end: "2030-05-31",
  editable: true,
  accounts: [
    { id: 1, name: "Пример А", kind: "deposit", status: "active", terms: null, snapshots: [] },
    { id: 2, name: "Пример Б", kind: "deposit", status: "active", terms: null, snapshots: [] },
    { id: 3, name: "Пример В", kind: "savings", status: "active", terms: null, snapshots: [] },
    { id: 4, name: "Пример Г", kind: "savings", status: "active", terms: null, snapshots: [] },
  ],
  legs: bank,
  history: [],
  context: "first",
  suggestions: [{ opening: "a", bridge: "b", principal: ["c"], interest: ["d"] }],
};
const saved = {
  ...state,
  context: "second",
  history: [{ ...proposal.item, id: 10, receipt: proposal.token }],
};
const api = vi.mocked(apiRequest);
const byButton = (name: string | RegExp) => screen.getByRole("button", { name });
const set = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
const applyCount = () => api.mock.calls.filter(([path]) => path.endsWith("/apply")).length;

function mount(locked = false) {
  const setDirty = vi.fn();
  const context = {
    month: { id: 2, status: locked ? "closed" : "draft" },
    readOnly: locked,
    setDirty,
    setPending: vi.fn(),
  } as unknown as MonthEditorContext;
  const client = new QueryClient();
  render(
    <QueryClientProvider client={client}>
      <SavingRenewals context={context} disabled={false} />
    </QueryClientProvider>,
  );
  expect(api).not.toHaveBeenCalled();
  fireEvent.click(byButton(locked ? "История переоткрытия вкладов" : "Переоткрыть вклад"));
  return setDirty;
}
async function check() {
  const setDirty = mount();
  await screen.findByLabelText("Прежний счёт");
  set("Прежний счёт", "1");
  fireEvent.click(byButton(/Подставить из выписки/));
  expect(screen.getByLabelText("Вернулось тело")).toHaveValue("100.00");
  expect(screen.getByLabelText("Дата возврата")).toHaveValue("2030-04-30");
  expect(screen.getByLabelText("Сумма открытия")).toHaveValue("101.50");
  expect(screen.getByLabelText("Дата окончания")).toHaveValue("2030-06-15");
  expect(screen.getByLabelText("Прежний счёт")).toBeDisabled();
  set("Метка документа", "Договор А");
  set("Новая ставка, % годовых", "12,55");
  fireEvent.click(byButton(/Перенести всё/));
  fireEvent.click(byButton("Сверить перенос"));
  await screen.findByText("Предложение до записи");
  expect(byButton("Подтвердить перенос")).toBeDisabled();
  expect(api.mock.calls[1][1]?.body).toMatchObject({
    previous_id: 1,
    target_id: 1,
    rate: "12.55",
    fresh: "0",
    principal_key: "c",
    interest_used: "1.50",
    source: "statement",
  });
  expect(setDirty).toHaveBeenCalledWith("renewals", true);
  fireEvent.click(screen.getByRole("checkbox"));
  return setDirty;
}
afterEach(() => {
  cleanup();
  vi.resetAllMocks();
});
it("только явное решение и обязательное чтение после потери ответа", async () => {
  api
    .mockResolvedValueOnce(state)
    .mockResolvedValueOnce(proposal)
    .mockRejectedValueOnce(new Error("response lost"))
    .mockResolvedValueOnce(saved);
  const setDirty = await check();
  fireEvent.click(byButton("Подтвердить перенос"));
  await screen.findByText(/сохранена и проверена/);
  expect(applyCount()).toBe(1);
  expect(api.mock.calls[3][0]).toBe("/api/owner-reference/renewals/2");
  await waitFor(() => expect(setDirty).toHaveBeenLastCalledWith("renewals", false));
  expect(screen.getByLabelText("Прежний счёт")).toHaveValue("");
});
it("после ошибки контрольного чтения разрешена только новая проверка", async () => {
  api
    .mockResolvedValueOnce(state)
    .mockResolvedValueOnce(proposal)
    .mockResolvedValueOnce({ receipt: proposal.token })
    .mockRejectedValueOnce(new Error("readback"))
    .mockResolvedValueOnce(saved);
  await check();
  fireEvent.click(byButton("Подтвердить перенос"));
  await screen.findByText(/Не получилось перечитать договоры/);
  expect(screen.queryByText("Подтвердить перенос")).toBeNull();
  fireEvent.click(byButton("Проверить сохранение"));
  await screen.findByText(/сохранена и проверена/);
  expect(applyCount()).toBe(1);
});
it("после изменения суммы прежнее согласие не применяется", async () => {
  api.mockResolvedValueOnce(state).mockResolvedValueOnce(proposal);
  await check();
  set("Из процентов", "1,49");
  expect(screen.queryByText("Подтвердить перенос")).toBeNull();
  expect(applyCount()).toBe(0);
});
it("несколько одинаковых возвратов не заполняются по сумме", async () => {
  api.mockResolvedValueOnce({
    ...state,
    legs: [...bank, { ...bank[2], key: "p", ordinal: 2, occurrences: 2 }],
    suggestions: [{ ...state.suggestions[0], principal: ["c", "p"] }],
  });
  mount();
  await screen.findByLabelText("Прежний счёт");
  set("Прежний счёт", "1");
  fireEvent.click(byButton(/нужно выбрать возврат/));
  expect(screen.getByLabelText("Вернулось тело")).toHaveValue("");
  expect(
    within(screen.getByRole("combobox", { name: "Возврат" })).getAllByRole("option"),
  ).toHaveLength(3);
});
it("для переезда доступны только подходящие проводки, неизвестное сохраняется", async () => {
  api.mockResolvedValueOnce(state).mockResolvedValueOnce(proposal);
  mount();
  await screen.findByLabelText("Прежний счёт");
  set("Прежний счёт", "3");
  expect(screen.getByLabelText("Новый договор на счёте")).toHaveValue("");
  set("Новый договор на счёте", "4");
  expect(screen.queryByLabelText("Дата окончания")).toBeNull();
  expect(screen.queryByText(/Подставить из выписки/)).toBeNull();
  set("Метка документа", "Фрагмент");
  set("Источник", "screenshot");
  set("Дата открытия", "2030-05-02");
  set("Сумма открытия", "100");
  fireEvent.click(byButton("Сверить перенос"));
  await waitFor(() => expect(api).toHaveBeenCalledTimes(2));
  const body = api.mock.calls[1][1]?.body;
  expect(body).toMatchObject({ kind: "savings", source: "screenshot", opening: "100" });
  expect(body).not.toHaveProperty("interest");
});
it("закрытый месяц оставляет историю без кнопок изменения", async () => {
  api.mockResolvedValueOnce({ ...saved, editable: false });
  mount(true);
  await screen.findByText(/только для просмотра/);
  expect(screen.queryByText("Уточнить перенос")).toBeNull();
  expect(screen.queryByText("Сверить перенос")).toBeNull();
});
it("после конфликта сохраняет ввод и сбрасывает согласие", async () => {
  api
    .mockResolvedValueOnce(state)
    .mockResolvedValueOnce(proposal)
    .mockRejectedValueOnce(new Error("409"))
    .mockResolvedValueOnce({ ...state, context: "new" });
  await check();
  fireEvent.click(byButton("Подтвердить перенос"));
  await screen.findByText(/нет такого подтверждения/);
  expect(screen.getByLabelText("Метка документа")).toHaveValue("Договор А");
  expect(screen.queryByText("Подтвердить перенос")).toBeNull();
  expect(applyCount()).toBe(1);
});
