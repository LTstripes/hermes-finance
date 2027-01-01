import { QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { BrowserRouter, MemoryRouter } from "react-router";
import { beforeEach, expect, it, vi } from "vitest";

import { listAccounts } from "../api/accounts";
import { getCashFlowLadder } from "../api/cashFlowLadder";
import { ApiClientError } from "../api/client";
import { listExpectedFlows } from "../api/expectedFlows";
import { getInstrumentMapping } from "../api/instrumentMappings";
import { listInstruments } from "../api/instruments";
import { getCloseReadiness, getMonth, listMonths } from "../api/months";
import {
  applyPayouts,
  getCalendarComparison,
  getDraftPayoutContext,
  getPayoutRefreshStatus,
  listPayoutCalendar,
  type PayoutApplyItem,
  type PayoutBatchPreview,
  type PayoutPreview,
  previewPayouts,
  previewPayoutsBatch,
  refreshDraftPayouts,
} from "../api/payouts";
import { listPositions } from "../api/positions";
import type { CloseReadiness, PositionSnapshot, ReportingMonth } from "../api/types";
import { createQueryClient } from "../queryClient";
import UiV2PayoutForecastPage from "./UiV2PayoutForecastPage";
import { localDay } from "./payoutPeriod";

vi.mock("../api/accounts", () => ({ listAccounts: vi.fn() }));
vi.mock("../api/cashFlowLadder", () => ({ getCashFlowLadder: vi.fn() }));
vi.mock("../api/instrumentMappings", () => ({ getInstrumentMapping: vi.fn() }));
vi.mock("../api/instruments", () => ({ listInstruments: vi.fn() }));
vi.mock("../api/months", () => ({
  listMonths: vi.fn(),
  getMonth: vi.fn(),
  getCloseReadiness: vi.fn(),
}));
vi.mock("../api/positions", () => ({ listPositions: vi.fn() }));
vi.mock("../api/expectedFlows", () => ({ listExpectedFlows: vi.fn() }));
vi.mock("../api/payouts", () => ({
  getCalendarComparison: vi.fn(),
  getDraftPayoutContext: vi.fn(),
  previewPayouts: vi.fn(),
  previewPayoutsBatch: vi.fn(),
  applyPayouts: vi.fn(),
  listPayoutCalendar: vi.fn(),
  getPayoutRefreshStatus: vi.fn(),
  refreshDraftPayouts: vi.fn(),
}));

const draftMonth = {
  id: 7,
  year: 2026,
  month: 8,
  status: "draft",
  snapshot_date: "2026-08-31",
  source: "manual",
} as ReportingMonth;

const closedMonth = {
  id: 8,
  year: 2026,
  month: 7,
  status: "closed",
  snapshot_date: "2026-07-31",
  source: "manual",
} as ReportingMonth;

const position = {
  id: 11,
  reporting_month_id: 7,
  account_id: 1,
  instrument_id: 10,
  quantity: "10",
} as PositionSnapshot;

const secondPosition = {
  id: 12,
  reporting_month_id: 7,
  account_id: 1,
  instrument_id: 10,
  quantity: "5",
} as PositionSnapshot;

function money(amount: string) {
  return { amount, currency: "RUB" };
}

const calendarFixture = [
  {
    year: 2026,
    month: 9,
    coupon: money("100.00"),
    dividend: money("200.00"),
    interest: money("0.00"),
    redemption: money("1000.00"),
    other: money("0.00"),
    passive_net: money("300.00"),
    total_net: money("1300.00"),
    items: [
      {
        source_kind: "manual",
        source_id: 1,
        expected_date: "2026-09-10",
        flow_type: "dividend",
        account_id: 1,
        account_name: "Synthetic",
        instrument_id: 20,
        instrument_name: "Stock",
        expected_net_amount: money("200.00"),
        is_confirmed: false,
        is_approximate: false,
        manual_source: "manual",
        provider: null,
        provider_instrument_uid: null,
        provider_identity_key: null,
        provider_lifecycle: null,
        reconciliation_id: null,
        counting_decision: null,
        linked_manual_id: null,
        linked_provider_payout_id: null,
      },
      {
        source_kind: "provider",
        source_id: 2,
        expected_date: "2026-09-10",
        flow_type: "coupon",
        account_id: 1,
        account_name: "Synthetic",
        instrument_id: 10,
        instrument_name: "Bond",
        expected_net_amount: money("100.00"),
        is_confirmed: null,
        is_approximate: false,
        manual_source: null,
        provider: "t_invest",
        provider_instrument_uid: "UID-1",
        provider_identity_key: "K-1",
        provider_lifecycle: "active",
        reconciliation_id: null,
        counting_decision: null,
        linked_manual_id: null,
        linked_provider_payout_id: null,
      },
    ],
  },
];
calendarFixture[0].items.push({
  ...calendarFixture[0].items[0],
  source_id: 3,
  flow_type: "redemption",
  instrument_id: 10,
  instrument_name: "Bond",
  expected_date: "2026-09-15",
  expected_net_amount: money("1000.00"),
});

const previewFixture: PayoutPreview = {
  reporting_month_id: 7,
  account_id: 1,
  instrument_id: 10,
  position_snapshot_id: 11,
  quantity: "10",
  provider: "t_invest",
  instrument_uid: "UID-1",
  rows: [
    {
      status: "new",
      reporting_month_id: 7,
      account_id: 1,
      instrument_id: 10,
      position_snapshot_id: 11,
      quantity: "10",
      provider: "t_invest",
      instrument_uid: "UID-1",
      event_kind: "coupon",
      identity_key: "K-1",
      payment_date: "2026-09-10",
      per_unit_amount: "10.00",
      currency: "RUB",
      total_amount: money("100.00"),
      provider_status: "ok",
      source_method: "GetBondCoupons",
      applied_payout_id: null,
      applied_lifecycle: null,
      manual_candidate_ids: [],
      reconciliation: null,
      selectable: true,
      default_selected: true,
      fingerprint: "fp-1",
      message: null,
    },
  ],
};

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(getCashFlowLadder).mockRejectedValue(new Error("No synthetic ladder"));
  vi.mocked(getDraftPayoutContext).mockImplementation(async (monthId) => ({
    reporting_month_id: monthId,
    snapshot_date:
      monthId === closedMonth.id ? closedMonth.snapshot_date : draftMonth.snapshot_date,
    status: monthId === closedMonth.id ? "closed" : "draft",
    context_digest: "a".repeat(64),
    view_digest: "b".repeat(64),
    eligible_positions: 0,
    items: [],
  }));
  vi.mocked(listMonths).mockResolvedValue([draftMonth, closedMonth]);
  vi.mocked(getMonth).mockImplementation(async (id: number) =>
    id === 8 ? closedMonth : draftMonth,
  );
  vi.mocked(getCloseReadiness).mockResolvedValue({
    ...draftMonth,
    can_close: false,
    items: [],
  } as CloseReadiness);
  vi.mocked(listAccounts).mockResolvedValue([
    { id: 1, name: "Synthetic", status: "active" },
  ] as never);
  vi.mocked(getInstrumentMapping).mockResolvedValue({
    instrument_id: 10,
    state: "mapped",
    identity: { provider: "t_invest", provider_instrument_id: "UID-1", provider_venue_id: null },
    instrument_isin: "RU000SYNTH01",
    legacy_moex_secid: null,
  });
  vi.mocked(listInstruments).mockResolvedValue([
    { id: 10, name: "Bond", ticker: "B", instrument_type: "bond", status: "active" },
  ] as never);
  vi.mocked(listPositions).mockImplementation(async (monthId: number) =>
    monthId === 7 ? [position] : [],
  );
  vi.mocked(listPayoutCalendar).mockResolvedValue(structuredClone(calendarFixture) as never);
  vi.mocked(getPayoutRefreshStatus).mockResolvedValue({
    reporting_month_id: 7,
    positions_changed: 0,
    forecast_as_of: "2026-08-31T12:00:00Z",
    automatic_refresh: { status: "completed", message: "", reason_codes: [] },
    items: [],
  } as never);
  vi.mocked(listExpectedFlows).mockResolvedValue([]);
  vi.mocked(previewPayouts).mockResolvedValue(structuredClone(previewFixture) as never);
  vi.mocked(previewPayoutsBatch).mockResolvedValue({
    reporting_month_id: 7,
    forecast_version: "v1",
    summary: {
      total_positions: 1,
      eligible_positions: 1,
      with_events: 1,
      without_events: 0,
      errors: 0,
      skipped: 0,
    },
    items: [
      {
        account_id: 1,
        instrument_id: 10,
        position_snapshot_id: 11,
        provider: "t_invest",
        instrument_uid: "UID-1",
        status: "previewed",
        message: null,
        preview: structuredClone(previewFixture),
      },
    ],
  } as never);
  vi.mocked(applyPayouts).mockResolvedValue({
    success: true,
    selected_count: 1,
    items: [
      {
        payout_id: 2,
        revision_id: 1,
        revision_kind: "APPLY",
        provider: "t_invest",
        instrument_uid: "UID-1",
        event_kind: "coupon",
        identity_key: "K-1",
        lifecycle: "active",
        total_amount: money("100.00"),
        reconciliation_id: null,
        counting_decision: null,
        expected_cash_flow_id: null,
      },
    ],
    error_code: null,
    message: null,
  } as never);
});

async function openDetails() {
  const button = await screen.findByRole("button", { name: "Подробности" });
  if (button.getAttribute("aria-expanded") === "false") fireEvent.click(button);
}

function deferredRead(month: number, version: string, current = false, from?: string) {
  return [month, version, undefined, current, from, "deferred"] as const;
}

function show(query: string) {
  return render(
    <QueryClientProvider client={createQueryClient()}>
      <MemoryRouter initialEntries={[`/v2/data/payouts${query}`]}>
        <UiV2PayoutForecastPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

it("does not ask for provider mapping for accounts excluded in this period", async () => {
  vi.mocked(getPayoutRefreshStatus).mockResolvedValue({
    reporting_month_id: 7,
    excluded_account_ids: [1],
    positions_changed: 0,
    items: [],
  });
  vi.mocked(listPayoutCalendar).mockResolvedValue([]);
  show("?month=7");
  await waitFor(() => expect(getCloseReadiness).toHaveBeenCalled());
  expect(getInstrumentMapping).not.toHaveBeenCalled();
  expect(screen.queryByText(/нет сопоставления с T-Invest/)).not.toBeInTheDocument();
});

it("uses the exact month and preserves the selected month in income navigation", async () => {
  show("?month=7&from=monthly-close-v2&monthId=7&step=future_payouts&scope=synthetic#target");
  await openDetails();
  expect(getMonth).toHaveBeenCalledWith(7);
  expect(listAccounts).toHaveBeenCalledTimes(1);
  expect(listInstruments).toHaveBeenCalledTimes(1);
  expect(screen.getByRole("link", { name: "Вернуться к закрытию" })).toHaveAttribute(
    "href",
    "/v2/close?month=7&step=future_payouts",
  );
  const incomeTabs = within(screen.getByRole("navigation", { name: "Разделы дохода и планов" }));
  expect(incomeTabs.getByRole("link", { name: "Обзор" })).toHaveAttribute(
    "href",
    "/v2/income?month=7",
  );
  // Mixed calendar: passive income and principal stay distinct.
  expect(
    within(screen.getByRole("region", { name: "Основной прогноз" })).getByText(
      "возврат капитала, не доход",
    ),
  ).toBeInTheDocument();
});

it.each([
  "?month=",
  "?month=bad",
  "?month=999",
  "?month=7&month=7",
  "?month=07",
  "?month=999#statement-import",
])("rejects invalid explicit scope %s", async (query) => {
  show(query);
  expect(await screen.findByText("Месяц не выбран")).toBeInTheDocument();
  expect(getMonth).not.toHaveBeenCalled();
  expect(document.getElementById("statement-import")).toBeNull();
  expect(screen.queryByLabelText("PDF отчёта Alfa")).toBeNull();
  expect(previewPayouts).not.toHaveBeenCalled();
  expect(previewPayoutsBatch).not.toHaveBeenCalled();
  expect(applyPayouts).not.toHaveBeenCalled();
});

it.each(["", "#statement-import", "?from=monthly-close-v2&monthId=7&step=future_payouts#target"])(
  "selects the latest CLOSED month automatically without provider calls %s",
  async (query) => {
    show(query);
    await screen.findByRole("region", { name: "Основной прогноз" });
    expect(getMonth).toHaveBeenCalledWith(closedMonth.id);
    expect(screen.getByLabelText("Отчётный месяц")).toHaveValue(String(closedMonth.id));
    expect(screen.getByRole("navigation", { name: "Разделы дохода и планов" })).toBeVisible();
    expect(previewPayouts).not.toHaveBeenCalled();
    expect(previewPayoutsBatch).not.toHaveBeenCalled();
    expect(applyPayouts).not.toHaveBeenCalled();
  },
);

it("does not call the provider on mount; local calendar loads without preview", async () => {
  show("?month=7");
  await openDetails();
  await waitFor(() => expect(listPayoutCalendar).toHaveBeenCalledWith(...deferredRead(7, "v1")));
  expect(getPayoutRefreshStatus).toHaveBeenCalledWith(7);
  expect(previewPayouts).not.toHaveBeenCalled();
  expect(previewPayoutsBatch).not.toHaveBeenCalled();
  expect(applyPayouts).not.toHaveBeenCalled();
  // Preview is still idle: explicit button is required.
  expect(screen.getByRole("button", { name: "Проверить выплаты T-Invest" })).toBeInTheDocument();
});

it.each([14, 30])(
  "reopens the refreshed %i-day window on the same client without a global write notification",
  async (days) => {
    const client = createQueryClient();
    const route = `/v2/data/payouts?month=8&payoutStart=report&payoutRange=${days}`;
    window.history.replaceState(null, "", route);
    const mount = () =>
      render(
        <QueryClientProvider client={client}>
          <BrowserRouter>
            <UiV2PayoutForecastPage />
          </BrowserRouter>
        </QueryClientProvider>,
      );
    let amount = "100.00";
    const item = () => ({
      ...calendarFixture[0].items[1],
      expected_date: "2026-08-02",
      expected_net_amount: money(amount),
    });
    vi.mocked(listPayoutCalendar).mockImplementation(
      async () =>
        [
          {
            ...calendarFixture[0],
            month: 8,
            coupon: money(amount),
            dividend: money("0.00"),
            redemption: money("0.00"),
            total_net: money(amount),
            passive_net: money(amount),
            items: [item()],
          },
        ] as never,
    );
    vi.mocked(getCashFlowLadder).mockImplementation(async () => {
      const window = {
        from_date: closedMonth.snapshot_date,
        to_date: days === 14 ? "2026-08-14" : "2026-08-30",
        passive_income: money(amount),
        redemption_principal: money("0.00"),
        items: [item()],
      };
      return {
        as_of_date: closedMonth.snapshot_date,
        forecast_version: "v1",
        months: [],
        upcoming_14_days: window,
        upcoming_30_days: window,
      } as never;
    });
    vi.mocked(getDraftPayoutContext).mockResolvedValue({
      reporting_month_id: 8,
      status: "closed",
      snapshot_date: closedMonth.snapshot_date,
      eligible_positions: 1,
      items: [],
      context_digest: "a",
      view_digest: "b",
    });
    vi.mocked(refreshDraftPayouts).mockImplementation(async () => {
      amount = "300.00";
      return {
        reporting_month_id: 8,
        readback_digest: "b",
        items: [],
        summary: { updated: 1, unchanged: 0, unsupported: 0, needs_review: 0, error: 0 },
      };
    });
    const first = mount();
    const total = () =>
      screen.getByRole("region", { name: "Основной прогноз" }).querySelector("dd");
    await waitFor(() => expect(total()).toHaveTextContent("100 ₽"));
    fireEvent.click(screen.getByRole("button", { name: "Обновить прогноз Т-Инвест" }));
    await waitFor(() => expect(total()).toHaveTextContent("300 ₽"));
    first.unmount();
    mount();
    expect(await screen.findByRole("table", { name: /Выплаты за/ })).toHaveTextContent("300 ₽");
    expect(total()).toHaveTextContent("300 ₽");
    expect(refreshDraftPayouts).toHaveBeenCalledTimes(1);
  },
);

it.each(["principal", "zero", "outside", "later"] as const)(
  "only shows supported calendar amounts for %s",
  async (mode) => {
    const hasCoupon = mode === "zero";
    const item = {
      ...calendarFixture[0].items[hasCoupon ? 1 : 2],
      expected_date: "2026-08-02",
      expected_net_amount: money(hasCoupon ? "0.00" : "1000.00"),
    };
    const disputed = mode === "outside" ? [] : [mode === "later" ? "2026-08-14" : "2026-08-13"];
    const principal = money(hasCoupon ? "0.00" : "1000.00");
    const window = {
      from_date: closedMonth.snapshot_date,
      to_date: "2026-08-14",
      passive_income: money("0.00"),
      redemption_principal: principal,
      items: [item],
    };
    vi.mocked(listPayoutCalendar).mockResolvedValue([
      {
        ...calendarFixture[0],
        month: 8,
        items: [item],
        actual_attribution_coverage: disputed.length ? "unknown" : "complete",
        coupon: money("0.00"),
        dividend: money("0.00"),
        total_net: principal,
        passive_net: money("0.00"),
        redemption: principal,
      },
    ] as never);
    vi.mocked(getCashFlowLadder).mockResolvedValue({
      as_of_date: closedMonth.snapshot_date,
      forecast_version: "v1",
      months: [],
      upcoming_14_days: window,
      upcoming_30_days: window,
      period: {
        from_date: closedMonth.snapshot_date,
        to_date: "2027-07-31",
        source_to_date: mode === "outside" ? "2026-08-05" : "2027-07-31",
        unknown_months: disputed.length ? ["2026-08"] : [],
        unresolved_dates: disputed,
        earlier_items: [],
        final_month_items: [],
      },
    } as never);
    show("?month=8&payoutStart=report&payoutRange=14");
    await screen.findByRole("table", { name: /за 14 дней/ });
    const main = screen.getByRole("region", { name: "Основной прогноз" });
    const totals = main.querySelectorAll("dd");
    expect(totals[0]).toHaveTextContent(hasCoupon || mode === "later" ? "≈ 0 ₽" : "—");
    expect(totals[2]).toHaveTextContent(hasCoupon ? "—" : "1 000 ₽");
    if (mode === "later")
      expect(main).not.toHaveTextContent(
        /Полнота выплат неизвестна|Часть выплат требует сверки|Полнота неизвестна/,
      );
  },
);

it("opens another saved version without changing origin or range and carries it back to Income", async () => {
  show("?month=8&payoutRange=14");
  await openDetails();
  fireEvent.change(screen.getByLabelText("Версия прогноза"), { target: { value: "v2" } });
  await waitFor(() =>
    expect(listPayoutCalendar).toHaveBeenLastCalledWith(
      ...deferredRead(8, "v2", false, localDay()),
    ),
  );
  await waitFor(() =>
    expect(getCashFlowLadder).toHaveBeenLastCalledWith(
      8,
      expect.anything(),
      false,
      localDay(),
      "v2",
    ),
  );
  expect(screen.getByRole("button", { name: "14 дней" })).toHaveAttribute("aria-pressed", "true");
  expect(screen.getByRole("button", { name: "От сегодня" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  expect(screen.getByText(/Сохранённая версия «v2»/)).toBeVisible();
  const overview = within(
    screen.getByRole("navigation", { name: "Разделы дохода и планов" }),
  ).getByRole("link", { name: "Обзор" });
  const params = new URL(overview.getAttribute("href") ?? "", "http://localhost").searchParams;
  expect(Object.fromEntries(params)).toEqual({
    month: "8",
    forecast: "history",
    payoutStart: "today",
    payoutRange: "14",
    payoutVersion: "v2",
  });
  expect(applyPayouts).not.toHaveBeenCalled();
});

it("keeps the selected range but starts another saved report on its own date", async () => {
  show("?month=8&payoutRange=14&payoutStart=today");
  await screen.findByRole("region", { name: "Основной прогноз" });
  fireEvent.change(screen.getByLabelText("Отчётный месяц"), { target: { value: "7" } });
  await waitFor(() =>
    expect(listPayoutCalendar).toHaveBeenLastCalledWith(...deferredRead(7, "v1")),
  );
  expect(await screen.findByRole("button", { name: "14 дней" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  expect(screen.getByRole("button", { name: "От даты отчёта" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
});

it("ignores a late report-date calendar after returning to today", async () => {
  vi.mocked(getPayoutRefreshStatus).mockResolvedValue({
    reporting_month_id: 8,
    positions_changed: 0,
    items: [],
  });
  show("?month=8");
  await screen.findByRole("table", { name: /^Выплаты/ });
  let finish!: (rows: Awaited<ReturnType<typeof listPayoutCalendar>>) => void;
  vi.mocked(listPayoutCalendar)
    .mockReturnValueOnce(
      new Promise((resolve) => {
        finish = resolve;
      }),
    )
    .mockResolvedValueOnce([]);
  fireEvent.click(screen.getByRole("button", { name: "От даты отчёта" }));
  await waitFor(() =>
    expect(listPayoutCalendar).toHaveBeenLastCalledWith(...deferredRead(8, "v1", true)),
  );
  expect(screen.queryByRole("table", { name: /^Выплаты/ })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "От сегодня" }));
  await waitFor(() => expect(listPayoutCalendar).toHaveBeenCalledTimes(3));
  expect(listPayoutCalendar).toHaveBeenLastCalledWith(...deferredRead(8, "v1", true, localDay()));
  await act(async () => finish(structuredClone(calendarFixture) as never));
  expect(screen.getByRole("button", { name: "От сегодня" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  expect(screen.queryByRole("table", { name: /^Выплаты/ })).toBeNull();
  expect(previewPayouts).not.toHaveBeenCalled();
  expect(applyPayouts).not.toHaveBeenCalled();
});

it("shows payments while status is pending and ignores it after a report change", async () => {
  let finish!: (value: Awaited<ReturnType<typeof getPayoutRefreshStatus>>) => void;
  vi.mocked(getPayoutRefreshStatus)
    .mockReturnValueOnce(
      new Promise((resolve) => {
        finish = resolve;
      }),
    )
    .mockResolvedValueOnce({ reporting_month_id: 8, positions_changed: 0, items: [] });
  show("?month=7");
  const calendar = await screen.findByRole("table", { name: /^Выплаты/ });
  expect(calendar).toBeVisible();
  expect(screen.getByText(/Уточняем дату прогноза/)).toBeVisible();
  expect(screen.getByRole("button", { name: "Обновить прогноз Т-Инвест" })).toBeDisabled();
  vi.mocked(listPayoutCalendar).mockResolvedValueOnce([]);
  fireEvent.change(screen.getByLabelText("Отчётный месяц"), { target: { value: "8" } });
  await screen.findByRole("button", { name: "Перечитать календарь" });
  await act(async () => finish({ reporting_month_id: 7, positions_changed: 999, items: [] }));
  expect(screen.queryByRole("table", { name: /^Выплаты/ })).toBeNull();
  expect(screen.queryByText(/999/)).toBeNull();
  expect(screen.getByLabelText("Отчётный месяц")).toHaveValue("8");
  expect(applyPayouts).not.toHaveBeenCalled();
  expect(previewPayouts).not.toHaveBeenCalled();
});

it("runs explicit preview, then cancel leaves no write, confirm applies and rereads", async () => {
  const user = userEvent.setup();
  show("?month=7");
  await openDetails();

  await user.click(screen.getByRole("button", { name: "Проверить выплаты T-Invest" }));
  expect(await screen.findByText("Новая")).toBeInTheDocument();
  expect(previewPayouts).toHaveBeenCalledTimes(1);
  expect(applyPayouts).not.toHaveBeenCalled();

  // Apply is a separate explicit choice behind a confirm dialog.
  await user.click(screen.getByRole("button", { name: /Применить выбранные \(1\)/ }));
  const confirmation = await screen.findByRole("alertdialog");
  expect(confirmation).toHaveTextContent("Август 2026");
  expect(confirmation).not.toHaveTextContent(/месяц #/i);
  await user.click(screen.getByRole("button", { name: "Отмена" }));
  expect(applyPayouts).not.toHaveBeenCalled();
  expect(screen.queryByText(/Применено выплат/)).not.toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: /Применить выбранные \(1\)/ }));
  await user.click(screen.getByRole("button", { name: /Применить \(1\)/ }));
  expect(await screen.findByText(/Применено выплат: 1/)).toBeInTheDocument();
  expect(applyPayouts).toHaveBeenCalledTimes(1);
  // Authoritative readback for the same exact month/version.
  await waitFor(() => expect(listPayoutCalendar).toHaveBeenCalledTimes(3));
  expect(getPayoutRefreshStatus).toHaveBeenCalledTimes(3);
  expect(listExpectedFlows).toHaveBeenCalledWith(7, "v1");
});

it("treats version change as stale preview that cannot apply", async () => {
  show("?month=7");
  await openDetails();
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: "Проверить выплаты T-Invest" }));
  expect(await screen.findByText("Новая")).toBeInTheDocument();

  const versionInput = screen.getByLabelText("Версия прогноза");
  fireEvent.change(versionInput, { target: { value: "v2" } });
  await waitFor(() => expect(listPayoutCalendar).toHaveBeenCalledWith(...deferredRead(7, "v2")));
  expect(screen.queryByText("Новая")).not.toBeInTheDocument();
  expect(applyPayouts).not.toHaveBeenCalled();
});

it("keeps CLOSED fail-closed: preview stays readable, apply is blocked", async () => {
  const user = userEvent.setup();
  show("?month=8");
  await openDetails();
  await user.click(screen.getByRole("button", { name: "Проверить выплаты T-Invest" }));
  // Preview itself is allowed on CLOSED; the panel explains read-only.
  expect(await screen.findByText(/Месяц закрыт\. Предпросмотр доступен/)).toBeInTheDocument();
  expect(applyPayouts).not.toHaveBeenCalled();
});

it("does not offer a return to a different close month", async () => {
  show("?month=7&from=monthly-close-v2&monthId=8&step=future_payouts");
  await openDetails();
  expect(screen.queryByRole("link", { name: "Вернуться к закрытию" })).not.toBeInTheDocument();
  expect(screen.getByText(/другому месяцу/)).toBeInTheDocument();
});

it("shows provider error without claiming success", async () => {
  const user = userEvent.setup();
  vi.mocked(previewPayouts).mockRejectedValue(new Error("synthetic provider failure"));
  show("?month=7");
  await openDetails();
  await user.click(screen.getByRole("button", { name: "Проверить выплаты T-Invest" }));
  expect(await screen.findByText(/synthetic provider failure/)).toBeInTheDocument();
  expect(applyPayouts).not.toHaveBeenCalled();
  expect(screen.queryByText(/Применено выплат/)).not.toBeInTheDocument();
});

it("clears preview when the backend reports preview_changed", async () => {
  const user = userEvent.setup();
  vi.mocked(applyPayouts).mockResolvedValue({
    success: false,
    selected_count: 1,
    items: [],
    error_code: "preview_changed",
    message: "refresh preview before applying",
  } as never);
  show("?month=7");
  await openDetails();
  await user.click(screen.getByRole("button", { name: "Проверить выплаты T-Invest" }));
  expect(await screen.findByText("Новая")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: /Применить выбранные \(1\)/ }));
  await user.click(screen.getByRole("button", { name: /Применить \(1\)/ }));
  expect(await screen.findByText(/Предпросмотр изменился/)).toBeInTheDocument();
  expect(screen.queryByText("Новая")).not.toBeInTheDocument();
  expect(screen.queryByText(/Применено выплат/)).not.toBeInTheDocument();
});

it("rejects a single preview for a foreign position/account/instrument", async () => {
  const user = userEvent.setup();
  vi.mocked(previewPayouts).mockResolvedValue({
    ...structuredClone(previewFixture),
    account_id: 999,
    position_snapshot_id: 999,
  } as never);
  show("?month=7");
  await openDetails();
  await user.click(screen.getByRole("button", { name: "Проверить выплаты T-Invest" }));
  expect(await screen.findByText(/не соответствует выбранной позиции/)).toBeInTheDocument();
  expect(screen.queryByText("Новая")).not.toBeInTheDocument();
  expect(applyPayouts).not.toHaveBeenCalled();
});

it("rejects a batch response with the wrong forecast version", async () => {
  const user = userEvent.setup();
  vi.mocked(previewPayoutsBatch).mockResolvedValue({
    reporting_month_id: 7,
    forecast_version: "foreign",
    summary: {
      total_positions: 1,
      eligible_positions: 1,
      with_events: 1,
      without_events: 0,
      errors: 0,
      skipped: 0,
    },
    items: [],
  } as never);
  show("?month=7");
  await openDetails();
  await user.click(screen.getByRole("button", { name: "Проверить в Т-Инвестициях" }));
  expect(await screen.findByText(/не соответствует выбранной позиции/)).toBeInTheDocument();
  expect(applyPayouts).not.toHaveBeenCalled();
});

it("rejects a batch response with a foreign embedded item identity", async () => {
  const user = userEvent.setup();
  vi.mocked(previewPayoutsBatch).mockResolvedValue({
    reporting_month_id: 7,
    forecast_version: "v1",
    summary: {
      total_positions: 1,
      eligible_positions: 1,
      with_events: 1,
      without_events: 0,
      errors: 0,
      skipped: 0,
    },
    items: [
      {
        account_id: 999,
        instrument_id: 999,
        position_snapshot_id: 999,
        provider: "t_invest",
        instrument_uid: "UID-1",
        status: "previewed",
        message: null,
        preview: structuredClone(previewFixture),
      },
    ],
  } as never);
  show("?month=7");
  await openDetails();
  await user.click(screen.getByRole("button", { name: "Проверить в Т-Инвестициях" }));
  expect(await screen.findByText(/не соответствует выбранной позиции/)).toBeInTheDocument();
  expect(applyPayouts).not.toHaveBeenCalled();
});

it("a refreshed batch item cannot replace another position", async () => {
  const user = userEvent.setup();
  show("?month=7");
  await openDetails();
  await user.click(screen.getByRole("button", { name: "Проверить в Т-Инвестициях" }));
  expect(await screen.findByText("Проверка завершена")).toBeInTheDocument();
  // A foreign refresh response for the same requested position is rejected
  // and the original batch item keeps its own preview.
  vi.mocked(previewPayouts).mockResolvedValue({
    ...structuredClone(previewFixture),
    position_snapshot_id: 999,
    account_id: 999,
  } as never);
  await user.click(screen.getByRole("button", { name: "Развернуть всё" }));
  const refreshButtons = screen.getAllByRole("button", { name: "Обновить preview" });
  await user.click(refreshButtons[0]);
  expect(await screen.findByText(/не соответствует выбранной позиции/)).toBeInTheDocument();
  expect(screen.getByText("Проверка завершена")).toBeInTheDocument();
  expect(applyPayouts).not.toHaveBeenCalled();
});

it("an open single confirm cannot POST after the position changes", async () => {
  const user = userEvent.setup();
  vi.mocked(listPositions).mockResolvedValue([position, secondPosition]);
  show("?month=7");
  await openDetails();
  await user.click(screen.getByRole("button", { name: "Проверить выплаты T-Invest" }));
  expect(await screen.findByText("Новая")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: /Применить выбранные \(1\)/ }));
  expect(await screen.findByRole("alertdialog")).toBeInTheDocument();
  // Changing the selected position invalidates the pending single confirm.
  await user.selectOptions(screen.getByLabelText("Позиция"), "12");
  // The dialog closes on position change; confirming the old payload is impossible.
  expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  expect(applyPayouts).not.toHaveBeenCalled();
});

it("does not confirm an apply whose items mismatch the selected count", async () => {
  const user = userEvent.setup();
  vi.mocked(applyPayouts).mockResolvedValue({
    success: true,
    selected_count: 2,
    items: [
      {
        payout_id: 2,
        revision_id: 1,
        revision_kind: "APPLY",
        provider: "t_invest",
        instrument_uid: "UID-1",
        event_kind: "coupon",
        identity_key: "K-1",
        lifecycle: "active",
        total_amount: money("100.00"),
        reconciliation_id: null,
        counting_decision: null,
        expected_cash_flow_id: null,
      },
    ],
    error_code: null,
    message: null,
  } as never);
  show("?month=7");
  await openDetails();
  await user.click(screen.getByRole("button", { name: "Проверить выплаты T-Invest" }));
  expect(await screen.findByText("Новая")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: /Применить выбранные \(1\)/ }));
  await user.click(screen.getByRole("button", { name: /Применить \(1\)/ }));
  expect(await screen.findByText(/не подтверждены повторной загрузкой/)).toBeInTheDocument();
  expect(screen.queryByText(/Применено выплат: 2/)).not.toBeInTheDocument();
});

it("does not confirm when the applied payout id is absent from the reread calendar", async () => {
  const user = userEvent.setup();
  vi.mocked(applyPayouts).mockResolvedValue({
    success: true,
    selected_count: 1,
    items: [
      {
        payout_id: 9999,
        revision_id: 1,
        revision_kind: "APPLY",
        provider: "t_invest",
        instrument_uid: "UID-1",
        event_kind: "coupon",
        identity_key: "K-1",
        lifecycle: "active",
        total_amount: money("100.00"),
        reconciliation_id: null,
        counting_decision: null,
        expected_cash_flow_id: null,
      },
    ],
    error_code: null,
    message: null,
  } as never);
  show("?month=7");
  await openDetails();
  await user.click(screen.getByRole("button", { name: "Проверить выплаты T-Invest" }));
  expect(await screen.findByText("Новая")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: /Применить выбранные \(1\)/ }));
  await user.click(screen.getByRole("button", { name: /Применить \(1\)/ }));
  expect(await screen.findByText(/не подтверждены повторной загрузкой/)).toBeInTheDocument();
  expect(screen.queryByText(/Применено выплат: 1/)).not.toBeInTheDocument();
});

it("does not confirm on foreign refresh status", async () => {
  const user = userEvent.setup();
  vi.mocked(getPayoutRefreshStatus).mockResolvedValue({
    reporting_month_id: 999,
    positions_changed: 0,
    items: [],
  } as never);
  show("?month=7");
  await openDetails();
  await user.click(screen.getByRole("button", { name: "Проверить выплаты T-Invest" }));
  expect(await screen.findByText("Новая")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: /Применить выбранные \(1\)/ }));
  await user.click(screen.getByRole("button", { name: /Применить \(1\)/ }));
  expect(await screen.findByText(/не подтверждены повторной загрузкой/)).toBeInTheDocument();
  expect(screen.queryByText(/Применено выплат: 1/)).not.toBeInTheDocument();
});

it("does not confirm on wrong-version expected rows", async () => {
  const user = userEvent.setup();
  vi.mocked(listExpectedFlows).mockResolvedValue([
    { reporting_month_id: 7, forecast_version: "foreign" },
  ] as never);
  show("?month=7");
  await openDetails();
  await user.click(screen.getByRole("button", { name: "Проверить выплаты T-Invest" }));
  expect(await screen.findByText("Новая")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: /Применить выбранные \(1\)/ }));
  await user.click(screen.getByRole("button", { name: /Применить \(1\)/ }));
  expect(await screen.findByText(/не подтверждены повторной загрузкой/)).toBeInTheDocument();
  expect(screen.queryByText(/Применено выплат: 1/)).not.toBeInTheDocument();
});

it("does not confirm on mismatched readiness lifecycle", async () => {
  const user = userEvent.setup();
  vi.mocked(getCloseReadiness).mockResolvedValue({
    year: 1999,
    month: 1,
    status: "draft",
    snapshot_date: "1999-01-31",
    source: "manual",
    can_close: false,
    items: [],
  } as unknown as CloseReadiness);
  show("?month=7");
  await openDetails();
  await user.click(screen.getByRole("button", { name: "Проверить выплаты T-Invest" }));
  expect(await screen.findByText("Новая")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: /Применить выбранные \(1\)/ }));
  await user.click(screen.getByRole("button", { name: /Применить \(1\)/ }));
  expect(await screen.findByText(/не подтверждены повторной загрузкой/)).toBeInTheDocument();
  expect(screen.queryByText(/Применено выплат: 1/)).not.toBeInTheDocument();
});

it("happy path proves payout ids, exact month/version and readiness before success", async () => {
  const user = userEvent.setup();
  vi.mocked(listExpectedFlows).mockResolvedValue([
    {
      reporting_month_id: 7,
      forecast_version: "v1",
    },
  ] as never);
  show("?month=7");
  await openDetails();
  await user.click(screen.getByRole("button", { name: "Проверить выплаты T-Invest" }));
  expect(await screen.findByText("Новая")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: /Применить выбранные \(1\)/ }));
  await user.click(screen.getByRole("button", { name: /Применить \(1\)/ }));
  expect(await screen.findByText(/Применено выплат: 1/)).toBeInTheDocument();
  expect(applyPayouts).toHaveBeenCalledTimes(1);
  await waitFor(() => expect(getCloseReadiness).toHaveBeenCalledWith(7));
  expect(listExpectedFlows).toHaveBeenCalledWith(7, "v1");
  expect(getPayoutRefreshStatus).toHaveBeenCalledWith(7);
});

it("does not confirm a malformed 0/0 success for one submitted row", async () => {
  const user = userEvent.setup();
  vi.mocked(applyPayouts).mockResolvedValue({
    success: true,
    selected_count: 0,
    items: [],
    error_code: null,
    message: null,
  } as never);
  show("?month=7");
  await openDetails();
  await user.click(screen.getByRole("button", { name: "Проверить выплаты T-Invest" }));
  expect(await screen.findByText("Новая")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: /Применить выбранные \(1\)/ }));
  await user.click(screen.getByRole("button", { name: /Применить \(1\)/ }));
  expect(await screen.findByText(/не подтверждены повторной загрузкой/)).toBeInTheDocument();
  expect(screen.queryByText(/Применено выплат/)).not.toBeInTheDocument();
});

it("freezes position and version controls for the whole apply/readback lifetime", async () => {
  const user = userEvent.setup();
  let resolveApply!: (value: unknown) => void;
  vi.mocked(applyPayouts).mockImplementation(
    () =>
      new Promise((resolve) => {
        resolveApply = resolve as (value: unknown) => void;
      }) as never,
  );
  show("?month=7");
  await openDetails();
  await user.click(screen.getByRole("button", { name: "Проверить выплаты T-Invest" }));
  expect(await screen.findByText("Новая")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: /Применить выбранные \(1\)/ }));
  await user.click(screen.getByRole("button", { name: /Применить \(1\)/ }));
  // While the deferred POST + readback is in flight, context is frozen.
  await waitFor(() => expect(applyPayouts).toHaveBeenCalledTimes(1));
  expect(screen.getByLabelText("Позиция")).toBeDisabled();
  expect(screen.getByLabelText("Версия прогноза")).toBeDisabled();
  resolveApply({
    success: true,
    selected_count: 1,
    items: [
      {
        payout_id: 2,
        revision_id: 1,
        revision_kind: "APPLY",
        provider: "t_invest",
        instrument_uid: "UID-1",
        event_kind: "coupon",
        identity_key: "K-1",
        lifecycle: "active",
        total_amount: money("100.00"),
        reconciliation_id: null,
        counting_decision: null,
        expected_cash_flow_id: null,
      },
    ],
    error_code: null,
    message: null,
  });
  // Frozen context never changed, so the completion publishes exactly once.
  expect(await screen.findByText(/Применено выплат: 1/)).toBeInTheDocument();
  expect(screen.getByLabelText("Позиция")).not.toBeDisabled();
});

it("retires an in-flight completion when the version changes before publish", async () => {
  const user = userEvent.setup();
  let resolveApply!: (value: unknown) => void;
  vi.mocked(applyPayouts).mockImplementation(
    () =>
      new Promise((resolve) => {
        resolveApply = resolve as (value: unknown) => void;
      }) as never,
  );
  show("?month=7");
  await openDetails();
  await user.click(screen.getByRole("button", { name: "Проверить выплаты T-Invest" }));
  expect(await screen.findByText("Новая")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: /Применить выбранные \(1\)/ }));
  await user.click(screen.getByRole("button", { name: /Применить \(1\)/ }));
  await waitFor(() => expect(applyPayouts).toHaveBeenCalledTimes(1));
  // Programmatic context edit retires the frozen completion: no late success.
  fireEvent.change(screen.getByLabelText("Версия прогноза"), { target: { value: "v9" } });
  resolveApply({
    success: true,
    selected_count: 1,
    items: [
      {
        payout_id: 2,
        revision_id: 1,
        revision_kind: "APPLY",
        provider: "t_invest",
        instrument_uid: "UID-1",
        event_kind: "coupon",
        identity_key: "K-1",
        lifecycle: "active",
        total_amount: money("100.00"),
        reconciliation_id: null,
        counting_decision: null,
        expected_cash_flow_id: null,
      },
    ],
    error_code: null,
    message: null,
  });
  await waitFor(() => expect(listPayoutCalendar).toHaveBeenCalledWith(...deferredRead(7, "v9")));
  expect(screen.queryByText(/Применено выплат: 1/)).not.toBeInTheDocument();
  expect(screen.queryByText("Новая")).not.toBeInTheDocument();
});

function manualCalendarRow(
  sourceId: number,
  linkedProviderPayoutId: number | null,
): Record<string, unknown> {
  return {
    source_kind: "manual",
    source_id: sourceId,
    expected_date: "2026-09-10",
    flow_type: "coupon",
    account_id: 1,
    account_name: "Synthetic",
    instrument_id: 10,
    instrument_name: "Bond",
    expected_net_amount: money("100.00"),
    is_confirmed: false,
    is_approximate: false,
    manual_source: "manual",
    provider: null,
    provider_instrument_uid: null,
    provider_identity_key: null,
    provider_lifecycle: null,
    reconciliation_id: 900,
    counting_decision: "count_manual",
    linked_manual_id: null,
    linked_provider_payout_id: linkedProviderPayoutId,
  };
}

function manualOnlyCalendar(sourceId: number, linkedProviderPayoutId: number | null) {
  return [
    {
      year: 2026,
      month: 9,
      coupon: money("100.00"),
      dividend: money("0.00"),
      interest: money("0.00"),
      redemption: money("0.00"),
      other: money("0.00"),
      passive_net: money("100.00"),
      total_net: money("100.00"),
      items: [manualCalendarRow(sourceId, linkedProviderPayoutId)],
    },
  ];
}

function applyItem(payoutId: number, expectedCashFlowId: number | null): PayoutApplyItem {
  return {
    payout_id: payoutId,
    revision_id: 1,
    revision_kind: "APPLY",
    provider: "t_invest",
    instrument_uid: "UID-1",
    event_kind: "coupon",
    identity_key: "K-1",
    lifecycle: "active",
    total_amount: money("100.00"),
    reconciliation_id: expectedCashFlowId == null ? null : 900,
    counting_decision: expectedCashFlowId == null ? null : "count_manual",
    expected_cash_flow_id: expectedCashFlowId,
  };
}

it("confirms count_manual success through the linked manual calendar row", async () => {
  const user = userEvent.setup();
  vi.mocked(previewPayouts).mockResolvedValueOnce({
    ...previewFixture,
    rows: [
      {
        ...previewFixture.rows[0],
        status: "possible_manual_duplicate",
        manual_candidate_ids: [101],
      },
    ],
  });
  vi.mocked(applyPayouts).mockResolvedValue({
    success: true,
    selected_count: 1,
    items: [applyItem(601, 101)],
    error_code: null,
    message: null,
  } as never);
  // No provider row for the applied payout: the canonical projection keeps
  // it on the manual row via linked_provider_payout_id.
  vi.mocked(listPayoutCalendar).mockResolvedValue(manualOnlyCalendar(101, 601) as never);
  vi.mocked(listExpectedFlows).mockResolvedValue([
    {
      id: 101,
      reporting_month_id: 7,
      forecast_version: "v1",
      account_id: 1,
      instrument_id: 10,
      flow_type: "coupon",
      expected_date: "2026-09-10",
      expected_net_amount: money("100.00"),
    },
  ] as never);
  show("?month=7");
  await openDetails();
  await user.click(screen.getByRole("button", { name: "Проверить выплаты T-Invest" }));
  expect(await screen.findByText("Возможный дубль")).toBeInTheDocument();
  await user.selectOptions(screen.getByLabelText("Решение для дубля 1"), "count_manual");
  await user.selectOptions(screen.getByLabelText("Ручная запись для дубля 1"), "101");
  await user.click(screen.getByRole("button", { name: /Применить выбранные \(1\)/ }));
  await user.click(screen.getByRole("button", { name: /Применить \(1\)/ }));
  expect(await screen.findByText(/Применено выплат: 1/)).toBeInTheDocument();
});

it("confirms provider-visible success through the provider calendar row", async () => {
  const user = userEvent.setup();
  show("?month=7");
  await openDetails();
  await user.click(screen.getByRole("button", { name: "Проверить выплаты T-Invest" }));
  expect(await screen.findByText("Новая")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: /Применить выбранные \(1\)/ }));
  await user.click(screen.getByRole("button", { name: /Применить \(1\)/ }));
  // Default fixtures: payout_id 2 is a visible provider row (source_id 2).
  expect(await screen.findByText(/Применено выплат: 1/)).toBeInTheDocument();
  expect(listPayoutCalendar).toHaveBeenLastCalledWith(7, "v1");
});

it.each(["date", "reconciliation", "counting", "manual_link"])(
  "keeps a successful receipt unverified for mismatched provider calendar %s",
  async (change) => {
    const user = userEvent.setup();
    const calendar = structuredClone(calendarFixture);
    const provider = calendar[0].items[1];
    if (change === "date") provider.expected_date = "2026-09-09";
    if (change === "reconciliation") Object.assign(provider, { reconciliation_id: 999 });
    if (change === "counting") Object.assign(provider, { counting_decision: "count_provider" });
    if (change === "manual_link") Object.assign(provider, { linked_manual_id: 999 });
    vi.mocked(listPayoutCalendar).mockResolvedValue(calendar as never);
    show("?month=7");
    await openDetails();
    await user.click(screen.getByRole("button", { name: "Проверить выплаты T-Invest" }));
    await screen.findByText("Новая");
    await user.click(screen.getByRole("button", { name: /Применить выбранные \(1\)/ }));
    await user.click(screen.getByRole("button", { name: /Применить \(1\)/ }));
    expect(await screen.findByText(/Сохранение не подтверждено/)).toBeInTheDocument();
    expect(screen.queryByText(/Применено выплат/)).not.toBeInTheDocument();
  },
);

it("does not confirm readback after the reporting-month snapshot context changes", async () => {
  const user = userEvent.setup();
  let committed = false;
  const changed = { ...draftMonth, snapshot_date: "2026-08-30" };
  vi.mocked(getMonth).mockImplementation(async () => (committed ? changed : draftMonth));
  vi.mocked(getCloseReadiness).mockImplementation(
    async () =>
      ({
        ...(committed ? changed : draftMonth),
        can_close: false,
        items: [],
      }) as CloseReadiness,
  );
  vi.mocked(applyPayouts).mockImplementation(async () => {
    committed = true;
    return {
      success: true,
      selected_count: 1,
      items: [applyItem(2, null)],
      error_code: null,
      message: null,
    };
  });
  show("?month=7");
  await openDetails();
  await user.click(screen.getByRole("button", { name: "Проверить выплаты T-Invest" }));
  await screen.findByText("Новая");
  await user.click(screen.getByRole("button", { name: /Применить выбранные \(1\)/ }));
  await user.click(screen.getByRole("button", { name: /Применить \(1\)/ }));
  expect(await screen.findByText(/Сохранение не подтверждено/)).toBeInTheDocument();
  expect(screen.queryByText(/Применено выплат/)).not.toBeInTheDocument();
});

it("does not confirm an unrelated manual link for the applied payout", async () => {
  const user = userEvent.setup();
  vi.mocked(applyPayouts).mockResolvedValue({
    success: true,
    selected_count: 1,
    items: [applyItem(601, null)],
    error_code: null,
    message: null,
  } as never);
  vi.mocked(listPayoutCalendar).mockResolvedValue(manualOnlyCalendar(101, 602) as never);
  show("?month=7");
  await openDetails();
  await user.click(screen.getByRole("button", { name: "Проверить выплаты T-Invest" }));
  expect(await screen.findByText("Новая")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: /Применить выбранные \(1\)/ }));
  await user.click(screen.getByRole("button", { name: /Применить \(1\)/ }));
  expect(await screen.findByText(/не подтверждены повторной загрузкой/)).toBeInTheDocument();
  expect(screen.queryByText(/Применено выплат: 1/)).not.toBeInTheDocument();
});

it("does not confirm a mismatched manual reconciliation identity", async () => {
  const user = userEvent.setup();
  vi.mocked(applyPayouts).mockResolvedValue({
    success: true,
    selected_count: 1,
    items: [applyItem(601, 101)],
    error_code: null,
    message: null,
  } as never);
  // Same manual source_id, but the link points at another payout.
  vi.mocked(listPayoutCalendar).mockResolvedValue(manualOnlyCalendar(101, 999) as never);
  show("?month=7");
  await openDetails();
  await user.click(screen.getByRole("button", { name: "Проверить выплаты T-Invest" }));
  expect(await screen.findByText("Новая")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: /Применить выбранные \(1\)/ }));
  await user.click(screen.getByRole("button", { name: /Применить \(1\)/ }));
  expect(await screen.findByText(/не подтверждены повторной загрузкой/)).toBeInTheDocument();
  expect(screen.queryByText(/Применено выплат: 1/)).not.toBeInTheDocument();
});

function mockBulk(count = 3) {
  const items = Array.from({ length: count }, (_, index) => {
    const value = structuredClone(previewFixture);
    value.position_snapshot_id = 11 + index;
    value.instrument_id = 10 + index;
    value.instrument_uid = `UID-${index + 1}`;
    value.rows = value.rows.map((row) => ({
      ...row,
      position_snapshot_id: value.position_snapshot_id,
      instrument_id: value.instrument_id,
      instrument_uid: value.instrument_uid,
      identity_key: `K-${index + 1}`,
    }));
    return {
      account_id: 1,
      instrument_id: value.instrument_id,
      position_snapshot_id: value.position_snapshot_id,
      provider: "t_invest",
      instrument_uid: value.instrument_uid,
      status: "previewed",
      message: null,
      preview: value,
    };
  });
  vi.mocked(listPositions).mockResolvedValue(
    items.map((item) => ({
      ...position,
      id: item.position_snapshot_id,
      instrument_id: item.instrument_id,
    })) as never,
  );
  vi.mocked(previewPayoutsBatch).mockResolvedValue({
    reporting_month_id: 7,
    forecast_version: "v1",
    summary: {
      total_positions: count,
      eligible_positions: count,
      with_events: count,
      without_events: 0,
      errors: 0,
      skipped: 0,
    },
    items,
  } as never);
  vi.mocked(applyPayouts).mockImplementation(async (_monthId, payload) => ({
    success: true,
    selected_count: payload.rows.length,
    error_code: null,
    message: null,
    items: payload.rows.map((row) => ({
      ...applyItem(payload.position_snapshot_id, null),
      provider: row.provider,
      instrument_uid: row.instrument_uid,
      event_kind: row.event_kind,
      identity_key: row.identity_key,
    })),
  }));
  vi.mocked(listPayoutCalendar).mockResolvedValue([
    {
      ...calendarFixture[0],
      items: items.map((item) => ({
        ...calendarFixture[0].items[1],
        source_id: item.position_snapshot_id,
        instrument_id: item.instrument_id,
        provider_instrument_uid: item.instrument_uid,
        provider_identity_key: item.preview.rows[0].identity_key,
      })),
    },
  ] as never);
  return items;
}

it("bulk starts collapsed, disclosure preserves selection and top confirmation freezes the reviewed groups", async () => {
  const user = userEvent.setup();
  mockBulk(2);
  show("?month=7");
  await openDetails();
  expect(screen.queryByLabelText("PDF отчёта Alfa")).not.toBeVisible();
  await user.click(screen.getByRole("button", { name: "Проверить в Т-Инвестициях" }));
  await screen.findByText("Выбрано событий: 2");
  expect(document.getElementById("payout-group-11")).toHaveAttribute("hidden");
  expect(document.getElementById("payout-group-12")).toHaveAttribute("hidden");
  await user.click(screen.getByRole("button", { name: "Развернуть всё" }));
  expect(document.getElementById("payout-group-11")).not.toHaveAttribute("hidden");
  await user.click(screen.getByRole("button", { name: "Свернуть всё" }));
  expect(screen.getByText("Выбрано событий: 2")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Очистить выбор" }));
  await screen.findByText("Выбрано событий: 0");
  await user.click(screen.getByRole("button", { name: "Выбрать доступные" }));
  await screen.findByText("Выбрано событий: 2");
  await user.click(screen.getByRole("button", { name: "Применить выбранные" }));
  expect(screen.getByRole("alertdialog")).toHaveTextContent("Подтвердить выбор (2 групп)");
  await user.click(screen.getByRole("button", { name: "Отмена" }));
  expect(applyPayouts).not.toHaveBeenCalled();
  await user.click(screen.getByRole("button", { name: "Применить выбранные" }));
  await user.click(screen.getByRole("button", { name: "Подтвердить выбор (2 групп)" }));
  await screen.findByText(/Подтверждено: 2 из 2/);
  expect(vi.mocked(applyPayouts).mock.calls.map((call) => call[1].position_snapshot_id)).toEqual([
    11, 12,
  ]);
});

it("bulk mixed success and ambiguous failure retains CONFIRMED, UNKNOWN and NOT_SENT without replay", async () => {
  const user = userEvent.setup();
  mockBulk();
  const view = show("?month=7");
  vi.mocked(applyPayouts)
    .mockImplementationOnce(async (_id, payload) => ({
      success: true,
      selected_count: 1,
      items: [{ ...applyItem(11, null), ...payload.rows[0] }],
      error_code: null,
      message: null,
    }))
    .mockRejectedValueOnce(new Error("lost response"));
  await openDetails();
  await user.click(screen.getByRole("button", { name: "Проверить в Т-Инвестициях" }));
  await screen.findByText("Выбрано событий: 3");
  await user.click(screen.getByRole("button", { name: "Применить выбранные" }));
  await user.click(screen.getByRole("button", { name: "Подтвердить выбор (3 групп)" }));
  await screen.findByText(/Результат неизвестен/);
  expect(screen.getByText(/Сохранение подтверждено/)).toBeInTheDocument();
  expect(screen.getByText(/Запрос не отправлен · версия/)).toBeInTheDocument();
  expect(applyPayouts).toHaveBeenCalledTimes(2);
  view.unmount();
  show("?month=7");
  await openDetails();
  expect(applyPayouts).toHaveBeenCalledTimes(2);
  expect(previewPayoutsBatch).toHaveBeenCalledTimes(1);
  // Reload performs only local reads. A later write needs fresh explicit preview + confirmation.
  await user.click(screen.getByRole("button", { name: "Проверить в Т-Инвестициях" }));
  await screen.findByText("Выбрано событий: 3");
  expect(applyPayouts).toHaveBeenCalledTimes(2);
  await user.click(screen.getByRole("button", { name: "Применить выбранные" }));
  await user.click(screen.getByRole("button", { name: "Подтвердить выбор (3 групп)" }));
  await screen.findByText(/Подтверждено: 3 из 3/);
});

it("a preview queued before Apply cannot rearm selection after UNKNOWN", async () => {
  const user = userEvent.setup();
  let reply!: (value: PayoutPreview) => void;
  const oldPreview = new Promise<PayoutPreview>((resolve) => {
    reply = resolve;
  });
  vi.mocked(previewPayouts)
    .mockResolvedValueOnce(previewFixture)
    .mockReturnValueOnce(oldPreview)
    .mockResolvedValue(previewFixture);
  vi.mocked(applyPayouts).mockRejectedValueOnce(new Error("synthetic lost response"));
  show("?month=7");
  await openDetails();
  const refresh = screen.getByRole("button", { name: "Проверить выплаты T-Invest" });
  await user.click(refresh);
  await screen.findByText("Новая");
  await user.click(screen.getByRole("button", { name: /Применить выбранные \(1\)/ }));
  const confirm = screen.getByRole("button", { name: /Применить \(1\)/ });
  // Two already queued activations before React commits the busy state:
  // a pre-attempt preview must be fenced even if UI disabling is not yet painted.
  act(() => {
    refresh.click();
    confirm.click();
  });
  await screen.findByText(/Результат неизвестен/);
  expect(applyPayouts).toHaveBeenCalledTimes(1);
  await act(async () => {
    reply(previewFixture);
    await oldPreview;
  });
  expect(screen.queryByText("Новая")).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: /Применить выбранные \(1\)/ }),
  ).not.toBeInTheDocument();
  expect(applyPayouts).toHaveBeenCalledTimes(1);
  await user.click(refresh);
  await screen.findByText("Новая");
  expect(previewPayouts).toHaveBeenCalledTimes(3);
  expect(applyPayouts).toHaveBeenCalledTimes(1);
  await user.click(screen.getByRole("button", { name: /Применить выбранные \(1\)/ }));
  await user.click(screen.getByRole("button", { name: /Применить \(1\)/ }));
  await screen.findByText(/Применено выплат: 1/);
  expect(applyPayouts).toHaveBeenCalledTimes(2);
});

it("blocks bulk Apply while an explicit batch preview remains pending", async () => {
  const user = userEvent.setup();
  mockBulk();
  show("?month=7");
  await openDetails();
  const refresh = screen.getByRole("button", { name: "Проверить в Т-Инвестициях" });
  await user.click(refresh);
  await screen.findByText("Выбрано событий: 3");
  let reply!: (value: PayoutBatchPreview) => void;
  vi.mocked(previewPayoutsBatch).mockReturnValueOnce(
    new Promise((resolve) => {
      reply = resolve;
    }),
  );
  await user.click(refresh);
  expect(screen.getByRole("button", { name: /^Применить выбранные$/ })).toBeDisabled();
  expect(applyPayouts).not.toHaveBeenCalled();
  const original = await vi.mocked(previewPayoutsBatch).mock.results[0].value;
  await act(async () => {
    reply(original);
  });
});

it("bulk blocks duplicate clicks and individual Apply until authoritative readback completes", async () => {
  const user = userEvent.setup();
  mockBulk(2);
  show("?month=7");
  let resolve!: (value: Awaited<ReturnType<typeof applyPayouts>>) => void;
  vi.mocked(applyPayouts).mockImplementationOnce(
    () =>
      new Promise((done) => {
        resolve = done;
      }),
  );
  await openDetails();
  await user.click(screen.getByRole("button", { name: "Проверить в Т-Инвестициях" }));
  await screen.findByText("Выбрано событий: 2");
  await user.click(screen.getByRole("button", { name: "Развернуть всё" }));
  await user.click(screen.getByRole("button", { name: "Применить выбранные" }));
  const confirm = screen.getByRole("button", { name: "Подтвердить выбор (2 групп)" });
  fireEvent.click(confirm);
  fireEvent.click(confirm);
  await waitFor(() => expect(applyPayouts).toHaveBeenCalledTimes(1));
  expect(screen.getByRole("combobox", { name: "Отчётный месяц" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Применить выбранные" })).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "Остановить после текущей группы" }));
  resolve({
    success: true,
    selected_count: 1,
    items: [applyItem(11, null)],
    error_code: null,
    message: null,
  });
  await screen.findByText(/Сохранение подтверждено/);
  expect(screen.getByText(/Запрос не отправлен · версия/)).toBeInTheDocument();
  expect(applyPayouts).toHaveBeenCalledTimes(1);
});

it("bulk rejects changed local quantity before POST and leaves later groups NOT_SENT", async () => {
  const user = userEvent.setup();
  const items = mockBulk(2);
  show("?month=7");
  await openDetails();
  await user.click(screen.getByRole("button", { name: "Проверить в Т-Инвестициях" }));
  await screen.findByText("Выбрано событий: 2");
  vi.mocked(listPositions).mockResolvedValue(
    items.map((item) => ({
      ...position,
      id: item.position_snapshot_id,
      instrument_id: item.instrument_id,
      quantity: "999",
    })) as never,
  );
  await user.click(screen.getByRole("button", { name: "Применить выбранные" }));
  await user.click(screen.getByRole("button", { name: "Подтвердить выбор (2 групп)" }));
  await screen.findByText(/Данные устарели, запрос не отправлен/);
  expect(screen.getByText(/Запрос не отправлен · версия/)).toBeInTheDocument();
  expect(applyPayouts).not.toHaveBeenCalled();
});

it("collapsed warnings remain visible and manual duplicates require explicit row reconciliation", async () => {
  const user = userEvent.setup();
  const items = mockBulk(2);
  items[0].preview.rows[0] = {
    ...items[0].preview.rows[0],
    status: "possible_manual_duplicate",
    default_selected: false,
    manual_candidate_ids: [101],
  };
  items[1].preview.rows[0] = {
    ...items[1].preview.rows[0],
    status: "unchanged",
    selectable: false,
    default_selected: false,
  };
  vi.mocked(previewPayoutsBatch).mockResolvedValue({
    reporting_month_id: 7,
    forecast_version: "v1",
    summary: {
      total_positions: 2,
      eligible_positions: 2,
      with_events: 2,
      without_events: 0,
      errors: 0,
      skipped: 0,
    },
    items,
  } as never);
  show("?month=7");
  await openDetails();
  await user.click(screen.getByRole("button", { name: "Проверить в Т-Инвестициях" }));
  await screen.findByText(/Возможный ручной дубль/);
  expect(screen.getByText(/Уже сохранено; повторно не отправляется/)).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Выбрать доступные" }));
  expect(screen.getByText("Выбрано событий: 0")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Развернуть всё" }));
  await user.selectOptions(screen.getByLabelText("Решение для дубля 1"), "count_manual");
  await user.selectOptions(screen.getByLabelText("Ручная запись для дубля 1"), "101");
  await user.click(screen.getByRole("button", { name: "Выбрать доступные" }));
  await screen.findByText("Выбрано событий: 1");
  await user.click(screen.getByRole("button", { name: "Свернуть всё" }));
  await user.click(screen.getByRole("button", { name: "Применить выбранные" }));
  await user.click(screen.getByRole("button", { name: "Подтвердить выбор (1 групп)" }));
  await waitFor(() => expect(applyPayouts).toHaveBeenCalledTimes(1));
  expect(vi.mocked(applyPayouts).mock.calls[0][1].rows[0].manual_duplicate_decision).toEqual({
    expected_cash_flow_id: 101,
    counting_decision: "count_manual",
  });
  // A receipt lacking that explicit link remains unverified, never a false success.
  await screen.findByText(/Сохранение не подтверждено/);
});

it("offers a forecast refresh and separates 12-month income from principal", async () => {
  show("?month=7");
  const main = await screen.findByRole("region", { name: "Основной прогноз" });
  expect(within(main).getByRole("heading", { name: "Прогноз на 12 месяцев" })).toBeVisible();
  expect(
    within(main)
      .getAllByRole("button")
      .filter((button) => !button.closest("fieldset"))
      .map((button) => button.textContent),
  ).toEqual(["Перечитать календарь", "Подробности", "Обновить прогноз Т-Инвест"]);
  expect(
    within(main).getByRole("button", { name: "Перечитать календарь" }),
  ).toHaveAccessibleDescription(/сохранённый прогноз без запроса к Т-Инвест/);
  expect(
    within(main).getByRole("button", { name: "Обновить прогноз Т-Инвест" }),
  ).toHaveAccessibleDescription("Запросит обновление у Т-Инвест.");
  expect(main).toHaveTextContent("Прогноз дохода · купоны и дивиденды≈ 300");
  expect(main).toHaveTextContent("Возврат номинала · не доход1 000");
  expect(within(main).getAllByRole("definition")[0]).not.toHaveTextContent("1 300");
  expect(main).toHaveTextContent("Последний прогноз: 31.08.2026");
  expect(within(main).getByRole("table", { name: /Выплаты Сентябрь\s2026/ })).toBeVisible();
  expect(within(main).queryByRole("status", { name: "Требует внимания" })).toBeNull();
  expect(main).not.toHaveTextContent(/t_invest|UID-1|K-1|active|completed|v1/);
  expect(screen.queryByRole("button", { name: "Проверить в Т-Инвестициях" })).toBeNull();
  expect(screen.queryByLabelText("PDF отчёта Alfa")).not.toBeVisible();
  expect(applyPayouts).not.toHaveBeenCalled();
});

it.each(["?month=8", "?month=8&from=monthly-close-v2&monthId=8&step=future_payouts"])(
  "shows unknown completeness for an empty calendar month without opening details (%s)",
  async (query) => {
    vi.mocked(listPayoutCalendar).mockResolvedValue([
      {
        ...calendarFixture[0],
        year: closedMonth.year,
        month: closedMonth.month,
        coupon: money("0.00"),
        dividend: money("0.00"),
        interest: money("0.00"),
        redemption: money("0.00"),
        other: money("0.00"),
        passive_net: money("0.00"),
        total_net: money("0.00"),
        actual_attribution_coverage: "unknown",
        items: [],
      },
    ]);
    vi.mocked(getPayoutRefreshStatus).mockResolvedValue({
      reporting_month_id: closedMonth.id,
      positions_changed: 0,
      items: [],
    });
    vi.mocked(getCloseReadiness).mockResolvedValue({
      ...closedMonth,
      can_close: false,
      items: [],
    } as CloseReadiness);

    show(query);
    const calendar = await screen.findByRole("region", { name: "Основной прогноз" });
    expect(calendar).toBeVisible();
    expect(
      within(calendar).getByText("Полнота неизвестна. Показаны только известные выплаты."),
    ).toBeVisible();
    expect(calendar).toHaveTextContent("Июль 2026");
    expect(calendar).toHaveTextContent("0 выплат");
    expect(calendar).toHaveTextContent("Прогноз дохода · купоны и дивиденды—");
    expect(calendar).not.toHaveTextContent("≈ 0 ₽");
    expect(calendar).not.toHaveTextContent("999");
    if (query.includes("from="))
      expect(listPayoutCalendar).toHaveBeenCalledWith(...deferredRead(closedMonth.id, "v1"));
    else
      expect(listPayoutCalendar).toHaveBeenCalledWith(
        ...deferredRead(closedMonth.id, "v1", true, localDay()),
      );
    expect(screen.getByRole("button", { name: "Подробности" })).toHaveAttribute(
      "aria-expanded",
      "false",
    );
    expect(previewPayouts).not.toHaveBeenCalled();
    expect(previewPayoutsBatch).not.toHaveBeenCalled();
    expect(applyPayouts).not.toHaveBeenCalled();
  },
);

it("opens advanced operations and technical diagnostics in one click", async () => {
  const user = userEvent.setup();
  show("?month=7");
  await user.click(await screen.findByRole("button", { name: "Подробности" }));
  expect(screen.getByRole("button", { name: "Проверить в Т-Инвестициях" })).toBeVisible();
  expect(screen.getByRole("button", { name: "Проверить выплаты T-Invest" })).toBeVisible();
  expect(screen.getByText(/Автообновление: completed/)).toBeVisible();
  expect(screen.getByRole("link", { name: "Загрузка файлов месяца · PDF выплат" })).toHaveAttribute(
    "href",
    "/v2/close?month=7&panel=brokers",
  );
  await user.click(screen.getByRole("button", { name: "Подробности" }));
  expect(screen.queryByRole("button", { name: "Проверить выплаты T-Invest" })).toBeNull();
  expect(previewPayouts).not.toHaveBeenCalled();
  expect(applyPayouts).not.toHaveBeenCalled();
});

it("shows partial coverage, unmapped papers and conflicts in plain language", async () => {
  vi.mocked(getInstrumentMapping).mockResolvedValue({
    instrument_id: 10,
    state: "unmapped",
    identity: null,
    instrument_isin: "RU000SYNTH01",
    legacy_moex_secid: null,
  });
  vi.mocked(getPayoutRefreshStatus).mockResolvedValue({
    reporting_month_id: 7,
    positions_changed: 1,
    items: [],
    forecast_as_of: "2026-08-29T12:00:00Z",
    automatic_refresh: {
      status: "partial",
      message: "technical_payload",
      reason_codes: ["mapping_ambiguous", "possible_manual_duplicate", "draft_changed"],
    },
  });
  vi.mocked(listPayoutCalendar).mockResolvedValue([
    { ...calendarFixture[0], actual_attribution_coverage: "unknown" },
  ] as never);
  show("?month=7");
  const main = await screen.findByRole("region", { name: "Основной прогноз" });
  const attention = within(main).getByRole("status", { name: "Требует внимания" });
  expect(attention).toHaveTextContent("Прогноз неполный");
  expect(attention).toHaveTextContent("Bond: нет сопоставления с T-Invest");
  expect(attention).toHaveTextContent("Есть конфликт выплат");
  expect(attention).toHaveTextContent("прогноз может быть устаревшим");
  expect(attention).toHaveTextContent("Полнота выплат неизвестна");
  expect(main).toHaveTextContent("Последний прогноз: 29.08.2026");
  expect(main).not.toHaveTextContent(
    /mapping_ambiguous|possible_manual_duplicate|draft_changed|technical_payload/,
  );
  expect(
    within(main)
      .getAllByRole("button")
      .filter((button) => !button.closest("fieldset")),
  ).toHaveLength(3);
});

it("keeps the previous calendar and its backend date after an offline reload without a provider request", async () => {
  const user = userEvent.setup();
  show("?month=7");
  const main = await screen.findByRole("region", { name: "Основной прогноз" });
  vi.mocked(listPayoutCalendar).mockRejectedValueOnce(new Error("synthetic offline"));
  vi.mocked(getPayoutRefreshStatus).mockRejectedValueOnce(new Error("synthetic offline"));
  await user.click(within(main).getByRole("button", { name: "Перечитать календарь" }));
  expect(await within(main).findByText(/Обновление недоступно/)).toHaveTextContent(
    "Показан прежний прогноз. Последний прогноз: 31.08.2026",
  );
  expect(within(main).getByRole("table", { name: /Выплаты Сентябрь\s2026/ })).toBeVisible();
  expect(main).toHaveTextContent("Прогноз дохода · купоны и дивиденды≈ 300");
  expect(main).not.toHaveTextContent("synthetic offline");
  expect(previewPayoutsBatch).not.toHaveBeenCalled();
  expect(previewPayouts).not.toHaveBeenCalled();
  expect(applyPayouts).not.toHaveBeenCalled();
  await user.click(within(main).getByRole("button", { name: "Перечитать календарь" }));
  await waitFor(() => expect(within(main).queryByText(/Обновление недоступно/)).toBeNull());
});

it("shows the saved forecast on provider failure after entry and keeps an unknown date explicit", async () => {
  vi.mocked(getPayoutRefreshStatus).mockResolvedValue({
    reporting_month_id: 7,
    positions_changed: 0,
    items: [],
    forecast_as_of: null,
    automatic_refresh: {
      status: "error",
      message: "provider_error",
      reason_codes: ["provider_unavailable"],
    },
  });
  show("?month=7");
  const main = await screen.findByRole("region", { name: "Основной прогноз" });
  expect(within(main).getByText(/Обновление недоступно/)).toHaveTextContent(
    "Показан прежний прогноз. Дата последнего прогноза неизвестна",
  );
  expect(main).not.toHaveTextContent(/provider_error|provider_unavailable/);
  expect(within(main).getByRole("table", { name: /^Выплаты/ })).toBeVisible();
});

it("does not lose the saved calendar when only status or mapping reads fail", async () => {
  vi.mocked(getPayoutRefreshStatus).mockRejectedValue(new Error("status offline"));
  vi.mocked(getInstrumentMapping).mockRejectedValue(new Error("mapping offline"));
  show("?month=7");
  const main = await screen.findByRole("region", { name: "Основной прогноз" });
  expect(within(main).getByRole("table", { name: /^Выплаты/ })).toBeVisible();
  expect(main).toHaveTextContent("Не удалось проверить сопоставление части бумаг");
  expect(main).toHaveTextContent("Дата последнего прогноза неизвестна");
});

it("sorts saved payments by date and uses exact cents without mixing currencies", async () => {
  vi.mocked(listPayoutCalendar).mockResolvedValue([
    {
      ...calendarFixture[0],
      coupon: money("90071992547409.91"),
      dividend: money("0.02"),
      items: [...calendarFixture[0].items].reverse(),
    },
    {
      ...calendarFixture[0],
      month: 10,
      coupon: { amount: "1.01", currency: "USD" },
      dividend: { amount: "0.02", currency: "USD" },
      redemption: { amount: "0.00", currency: "USD" },
      items: [],
    },
  ] as never);
  show("?month=7");
  const main = await screen.findByRole("region", { name: "Основной прогноз" });
  expect(main).toHaveTextContent("90 071 992 547 409,93 ₽ · 1,03 USD");
  const rows = within(within(main).getByRole("table", { name: /^Выплаты/ }))
    .getAllByRole("row")
    .slice(1);
  expect(rows.map((row) => within(row).getAllByRole("cell")[0].textContent)).toEqual([
    "10.09.2026",
    "10.09.2026",
  ]);
  expect(within(main).getByRole("table", { name: /^Возврат капитала/ })).toHaveTextContent(
    "15.09.2026",
  );
});

it("does not turn invalid money into zero or retain a different version after a failed read", async () => {
  const user = userEvent.setup();
  vi.mocked(listPayoutCalendar).mockResolvedValueOnce([
    { ...calendarFixture[0], coupon: money("unknown") },
  ] as never);
  show("?month=7");
  const main = await screen.findByRole("region", { name: "Основной прогноз" });
  expect(main).toHaveTextContent("Прогноз дохода · купоны и дивиденды≈ Не определён");
  await openDetails();
  vi.mocked(listPayoutCalendar).mockRejectedValue(new Error("version unavailable"));
  await user.clear(screen.getByLabelText("Версия прогноза"));
  await user.type(screen.getByLabelText("Версия прогноза"), "v2");
  await waitFor(() => expect(within(main).queryByRole("table")).toBeNull());
  expect(main).not.toHaveTextContent("Последний прогноз: 31.08.2026");
});

it.each([
  "?month=7#statement-import",
  "?month=7&from=monthly-close-v2&monthId=7&step=actual_payouts#statement-import",
])(
  "legacy PDF entry %s opens multi-month statement preview and keeps the forecast",
  async (query) => {
    show(query);
    const uploadLink = await screen.findByRole("link", { name: "Загрузить в месяце…" });
    expect(uploadLink).toHaveAttribute("href", expect.stringContaining("panel=brokers"));
    expect(document.getElementById("statement-import")).toHaveAttribute("open");
    expect(await screen.findByLabelText("PDF отчёта Alfa")).toBeVisible();
    expect(screen.getByRole("region", { name: "Основной прогноз" })).toBeVisible();
    expect(previewPayouts).not.toHaveBeenCalled();
    expect(applyPayouts).not.toHaveBeenCalled();
  },
);

it("keeps the multi-month statement preview separate from the monthly upload route", async () => {
  show("?month=7");
  await screen.findByRole("link", { name: "Загрузить в месяце…" });
  const disclosure = document.getElementById("statement-import");
  expect(disclosure?.tagName).toBe("DETAILS");
  expect(disclosure).not.toHaveAttribute("open");
  expect(screen.queryByLabelText("PDF отчёта Alfa")).not.toBeVisible();
  expect(screen.getByRole("region", { name: "Основной прогноз" })).toBeVisible();
  const uploadLink = screen.getByRole("link", { name: "Загрузить в месяце…", hidden: true });
  expect(uploadLink).toHaveAttribute("href", expect.stringContaining("panel=brokers"));
  expect(uploadLink).not.toBeVisible();
});

it("keeps CLOSED statements inspectable with applying blocked", async () => {
  show("?month=8#statement-import");
  expect(await screen.findByRole("link", { name: "Загрузить в месяце…" })).toBeVisible();
  expect(await screen.findByLabelText("PDF отчёта Alfa")).toBeVisible();
  expect(screen.getAllByText(/Месяц закрыт/)).toHaveLength(2);
  expect(applyPayouts).not.toHaveBeenCalled();
});

it("shows persisted reconciliation conflicts even after transient automatic status resets", async () => {
  vi.mocked(getPayoutRefreshStatus).mockResolvedValue({
    reporting_month_id: 7,
    positions_changed: 0,
    items: [],
    automatic_refresh: { status: "idle", message: "", reason_codes: [] },
  });
  vi.mocked(getCloseReadiness).mockResolvedValue({
    ...draftMonth,
    can_close: false,
    items: [
      {
        code: "unresolved_payout_reconciliation",
        severity: "warning",
        message: "technical diagnostic",
        context: {},
      },
    ],
  } as CloseReadiness);
  show("?month=7");
  const main = await screen.findByRole("region", { name: "Основной прогноз" });
  expect(main).toHaveTextContent("Есть несогласованные выплаты");
  expect(main).not.toHaveTextContent(/unresolved_payout_reconciliation|technical diagnostic/);
});

it("shows saved forecast before optional mapping and readiness reads complete", async () => {
  vi.mocked(getInstrumentMapping).mockReturnValue(new Promise(() => {}));
  vi.mocked(getCloseReadiness).mockReturnValue(new Promise(() => {}));
  show("?month=7");
  const main = await screen.findByRole("region", { name: "Основной прогноз" });
  expect(main).toHaveTextContent("Прогноз дохода");
  expect(within(main).getByRole("table", { name: /Выплаты Сентябрь\s2026/ })).toBeVisible();
  expect(main).not.toHaveTextContent("Не удалось проверить согласованность выплат");
  expect(applyPayouts).not.toHaveBeenCalled();
});

it("shows dated dividend comparison bases when the payment detail is opened", async () => {
  const user = userEvent.setup();
  vi.mocked(listPayoutCalendar).mockResolvedValue([
    {
      ...calendarFixture[0],
      coupon: money("0.00"),
      redemption: money("0.00"),
      dividend: money("400.00"),
      passive_net: money("400.00"),
      total_net: money("400.00"),
      items: [
        {
          ...calendarFixture[0].items[1],
          flow_type: "dividend",
          instrument_id: 20,
          instrument_name: "Stock",
          expected_net_amount: money("400.00"),
          dividend_comparison: {
            quantity: "10",
            quantity_date: "2026-08-31",
            market_date: "2026-08-30",
            purchase_percent: "10.00",
            market_percent: "8.00",
          },
        },
      ],
    },
  ]);
  show("?month=7");
  await user.click(await screen.findByText("Доли дивиденда"));
  expect(screen.getByText(/К стоимости покупки/)).toHaveTextContent("10,00%");
  expect(screen.getByText(/К рыночной оценке на/)).toHaveTextContent("30.08.2026 · 8,00%");
  expect(getCalendarComparison).not.toHaveBeenCalled();
});

const couponDetail = {
  comparison_key: "coupon-key",
  comparison: {
    quantity: "10",
    quantity_date: "2026-08-31",
    market_date: "2026-08-30",
    purchase_percent: "5.00",
    market_percent: "4.00",
  },
};

function deferredCalendar() {
  return [
    {
      ...calendarFixture[0],
      items: calendarFixture[0].items.map((item) => ({
        ...item,
        comparison_key: item.flow_type === "redemption" ? undefined : `${item.flow_type}-key`,
      })),
    },
  ];
}

it("loads just one saved comparison on disclosure and retries without replacing the calendar", async () => {
  const user = userEvent.setup();
  vi.mocked(listPayoutCalendar).mockResolvedValue(deferredCalendar());
  vi.mocked(getCalendarComparison)
    .mockRejectedValueOnce(new Error("offline"))
    .mockResolvedValueOnce(couponDetail);
  show("?month=7&payoutVersion=v2&payoutStart=today");
  const table = await screen.findByRole("table", { name: /^Выплаты/ });
  expect(within(table).getByText("Доли дивиденда")).toBeVisible();
  expect(getCalendarComparison).not.toHaveBeenCalled();
  await user.click(within(table).getByText("Доли купона"));
  expect(await within(table).findByText(/Не удалось загрузить сравнение/)).toBeVisible();
  expect(getCalendarComparison).toHaveBeenCalledWith(
    { monthId: 7, forecastVersion: "v2", current: false, fromDate: localDay() },
    "coupon-key",
    expect.any(AbortSignal),
  );
  await user.click(within(table).getByRole("button", { name: "Повторить" }));
  expect(await within(table).findByText(/К стоимости покупки/)).toHaveTextContent("5,00%");
  expect(getCalendarComparison).toHaveBeenCalledTimes(2);
  expect(listPayoutCalendar).toHaveBeenCalledTimes(1);
});

it.each([404, 409, "different-key"])("keeps a stale comparison hidden for %s", async (failure) => {
  vi.mocked(listPayoutCalendar).mockResolvedValue(deferredCalendar());
  if (typeof failure === "number") {
    vi.mocked(getCalendarComparison).mockRejectedValue(
      new ApiClientError(failure, { code: "conflict", message: "stale", details: [] }),
    );
  } else {
    vi.mocked(getCalendarComparison).mockResolvedValue(couponDetail);
  }
  show("?month=8");
  fireEvent.click(await screen.findByText("Доли дивиденда"));
  expect(await screen.findByText("Прогноз изменился. Перечитай календарь.")).toBeVisible();
  expect(getCalendarComparison).toHaveBeenCalledWith(
    { monthId: 8, forecastVersion: "v1", current: true, fromDate: localDay() },
    "dividend-key",
    expect.any(AbortSignal),
  );
  expect(screen.queryByText(/К стоимости покупки/)).toBeNull();
});

it("retires a late comparison on calendar reread even when the row identity is unchanged", async () => {
  const user = userEvent.setup();
  vi.mocked(listPayoutCalendar).mockResolvedValue(deferredCalendar());
  let finish!: (value: typeof couponDetail) => void;
  vi.mocked(getCalendarComparison)
    .mockReturnValueOnce(
      new Promise((resolve) => {
        finish = resolve;
      }),
    )
    .mockResolvedValueOnce(couponDetail);
  show("?month=7");
  await user.click(await screen.findByText("Доли купона"));
  expect(await screen.findByText("Загрузка сравнения…")).toBeVisible();
  const signal = vi.mocked(getCalendarComparison).mock.calls[0][2];
  await user.click(screen.getByRole("button", { name: "Перечитать календарь" }));
  await waitFor(() => expect(signal.aborted).toBe(true));
  await user.click(screen.getByText("Доли купона"));
  expect(await screen.findByText(/К стоимости покупки/)).toHaveTextContent("5,00%");
  await act(async () =>
    finish({
      ...couponDetail,
      comparison: { ...couponDetail.comparison, purchase_percent: "88.00" },
    }),
  );
  expect(screen.getByText(/К стоимости покупки/)).toHaveTextContent("5,00%");
});
