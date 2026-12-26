import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, test, vi } from "vitest";
import { ApiClientError } from "../../api/client";
import type { InstrumentReferenceCard } from "../../api/instrumentReference";
import { InstrumentReferenceBatchAction } from "./InstrumentReferenceBatchAction";
import { InstrumentReferencePanel } from "./InstrumentReferencePanel";

const api = vi.hoisted(() => ({
  get: vi.fn(),
  discover: vi.fn(),
  confirm: vi.fn(),
  refresh: vi.fn(),
  batch: vi.fn(),
}));

vi.mock("../../api/instrumentReference", () => ({
  getInstrumentReference: api.get,
  discoverInstrumentReference: api.discover,
  confirmInstrumentReferenceMapping: api.confirm,
  refreshInstrumentReference: api.refresh,
  refreshInstrumentReferenceBatch: api.batch,
}));

const savedCard: InstrumentReferenceCard = {
  instrument: { isin: "RU000A000000", name: "Синтетическая облигация", instrument_type: "bond" },
  mapping: { state: "mapped", provider: "t_invest", provider_instrument_id: null },
  status: "current",
  identity_status: "current",
  last_checked_at: "2026-01-02T00:00:00Z",
  last_success_at: "2026-01-02T00:00:00Z",
  last_changed_at: null,
  source_as_of: "2026-01-01",
  data: {
    nominal_current: { amount: "0", currency: "RUB" },
    floating_coupon: false,
    maturity_date: "2032-12-31",
  },
  previous_changed_content: {},
  groups: {},
  field_freshness: {},
  coverage: {},
  reason_codes: [],
  events: [
    {
      kind: "MTY",
      key: "number:7",
      data: {
        event_date: "2032-12-31",
        payment_date: "2033-01-02",
        amount: { amount: "1000", currency: "RUB" },
        status: "ANNOUNCED",
        event_note: "Synthetic condition note.",
      },
      field_freshness: {
        event_date: "2026-01-02T00:00:00Z",
        payment_date: "2026-01-02T00:00:00Z",
        amount: "2025-12-28T00:00:00Z",
        status: "2026-01-02T00:00:00Z",
        event_note: "2026-01-02T00:00:00Z",
      },
      preserved_omitted_fields: ["amount"],
      previous_changed_content: {},
      last_seen_at: "2026-01-02T00:00:00Z",
      last_confirmed_at: "2026-01-02T00:00:00Z",
      observed_in_latest_attempt: false,
    },
  ],
};

function setup(child: React.ReactNode) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(<QueryClientProvider client={client}>{child}</QueryClientProvider>);
}

beforeEach(() => {
  vi.clearAllMocks();
  api.get.mockResolvedValue(savedCard);
  api.refresh.mockResolvedValue(savedCard);
  api.batch.mockImplementation(async (isins: string[]) => ({
    results: isins.map((isin) => ({ isin, status: "current" })),
  }));
});

test("a missing instrument in the catalogue leaves the statement history available", async () => {
  api.get.mockRejectedValueOnce(
    new ApiClientError(404, { code: "instrument_not_found", message: "Synthetic", details: [] }),
  );
  setup(<InstrumentReferencePanel isin="RU000A000000" />);
  expect(await screen.findByText(/В справочнике нет этой бумаги/)).toBeVisible();
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.queryByRole("button")).toBeNull();
});

test.each([
  [404, "not_found"],
  [500, "instrument_not_found"],
  [0, "network_error"],
] as const)("a reference error %i %s can be retried", async (status, code) => {
  const user = userEvent.setup();
  api.get.mockRejectedValueOnce(
    new ApiClientError(status, { code, message: "Synthetic", details: [] }),
  );
  setup(<InstrumentReferencePanel isin="RU000A000000" />);
  expect(await screen.findByRole("alert")).toHaveTextContent("Не удалось прочитать");
  await user.click(screen.getByRole("button", { name: "Повторить" }));
  expect(await screen.findByText("0 RUB")).toBeVisible();
});

test("reads the saved card on open and refreshes only after an explicit click", async () => {
  const user = userEvent.setup();
  setup(<InstrumentReferencePanel isin="RU000A000000" />);

  expect(await screen.findByText("Сведения об инструменте")).toBeVisible();
  expect(await screen.findByText("0 RUB")).toBeVisible();
  const upcoming = await screen.findByText(/Ближайшее опубликованное событие: Погашение/);
  expect(upcoming).toBeVisible();
  const upcomingFreshness = upcoming.querySelector("small");
  expect(upcomingFreshness).toHaveTextContent(
    /Сохранено раньше, в последнем ответе не подтверждено/,
  );
  expect(upcoming.querySelectorAll("small")[1]).toHaveTextContent(
    /Событие не получено в последней попытке обновления/,
  );
  expect(api.get).toHaveBeenCalledWith("RU000A000000", expect.anything());
  expect(api.discover).not.toHaveBeenCalled();
  expect(api.confirm).not.toHaveBeenCalled();
  expect(api.refresh).not.toHaveBeenCalled();

  await user.click(screen.getByRole("button", { name: "Обновить сведения" }));
  await waitFor(() => expect(api.refresh).toHaveBeenCalledOnce());
  await user.click(screen.getByText(/Полный график событий выпуска/));
  expect(await screen.findByText("Synthetic condition note.")).toBeVisible();
  expect(screen.getAllByText(/Сохранено раньше, в последнем ответе не подтверждено/)).toHaveLength(
    2,
  );
  expect(screen.getByText("объявлено")).toBeVisible();
});

test("withholds facts and events when the saved card belongs to another mapping", async () => {
  api.get.mockResolvedValue({
    ...savedCard,
    status: "unavailable",
    identity_status: "mismatch",
    last_success_at: null,
    source_as_of: null,
    data: {},
    events: [],
    reason_codes: ["saved_reference_identity_mismatch"],
  });
  setup(<InstrumentReferencePanel isin="RU000A000000" />);

  expect(await screen.findByText(/сохранённые сведения относятся к другой привязке/)).toBeVisible();
  expect(screen.queryByText("0 RUB")).not.toBeInTheDocument();
  expect(screen.queryByText(/Ближайшее опубликованное событие/)).not.toBeInTheDocument();
});

test("batch action deduplicates the visible ISINs before refresh", async () => {
  const user = userEvent.setup();
  setup(
    <InstrumentReferenceBatchAction isins={["RU000A000000", "RU000A000000", "RU000A000001"]} />,
  );

  await user.click(screen.getByRole("button", { name: "Обновить сведения по видимым бумагам" }));
  await waitFor(() => expect(api.batch).toHaveBeenCalledOnce());
  expect(api.batch).toHaveBeenCalledWith(["RU000A000000", "RU000A000001"]);
  expect(await screen.findByRole("status")).toHaveTextContent(
    "Успешно обработано 2 из 2; пропущено без привязки: 0; ошибок: 0.",
  );
});

test("batch retry resends only failed or partial instruments", async () => {
  const user = userEvent.setup();
  api.batch
    .mockResolvedValueOnce({
      results: [
        { isin: "RU000A000000", status: "current" },
        { isin: "RU000A000002", status: "failed", reason_code: "mapping_required" },
        { isin: "RU000A000001", status: "failed", reason_code: "provider_refresh_failed" },
      ],
    })
    .mockResolvedValueOnce({
      results: [{ isin: "RU000A000001", status: "current" }],
    });
  setup(
    <InstrumentReferenceBatchAction isins={["RU000A000000", "RU000A000002", "RU000A000001"]} />,
  );

  await user.click(screen.getByRole("button", { name: "Обновить сведения по видимым бумагам" }));
  expect(await screen.findByRole("status")).toHaveTextContent(
    "Успешно обработано 1 из 3; пропущено без привязки: 1; ошибок: 1.",
  );
  await user.click(await screen.findByRole("button", { name: "Повторить только ошибки" }));

  await waitFor(() => expect(api.batch).toHaveBeenCalledTimes(2));
  expect(api.batch).toHaveBeenNthCalledWith(1, ["RU000A000000", "RU000A000002", "RU000A000001"]);
  expect(api.batch).toHaveBeenNthCalledWith(2, ["RU000A000001"]);
  expect(await screen.findByRole("status")).toHaveTextContent(
    "Успешно обработано 1 из 1; пропущено без привязки: 0; ошибок: 0.",
  );
});

test("unmapped instruments are reported as skipped without a retry action", async () => {
  const user = userEvent.setup();
  api.batch.mockResolvedValue({
    results: [{ isin: "RU000A000002", status: "failed", reason_code: "mapping_required" }],
  });
  setup(<InstrumentReferenceBatchAction isins={["RU000A000002"]} />);

  await user.click(screen.getByRole("button", { name: "Обновить сведения по видимым бумагам" }));

  expect(await screen.findByRole("status")).toHaveTextContent(
    "Успешно обработано 0 из 1; пропущено без привязки: 1; ошибок: 0.",
  );
  expect(screen.queryByRole("button", { name: "Повторить только ошибки" })).not.toBeInTheDocument();
});
