import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import type { BrokerSourceOperation } from "../../api/brokerSources";
import { BrokerSourcesInstrumentLink } from "./BrokerSourcesInstrumentLink";

const api = vi.hoisted(() => ({
  instruments: vi.fn(),
  positions: vi.fn(),
}));

vi.mock("../../api/instruments", () => ({ listInstruments: api.instruments }));
vi.mock("../../api/positions", () => ({ listPositions: api.positions }));

const baseOperation: BrokerSourceOperation = {
  occurrence: { import_id: 41, section: "money", ordinal: 7 },
  description: "Купон",
  account_id: 12,
  date: "2030-01-17",
  signed_amount: "500.00",
  currency: "RUB",
  classification: "coupon",
  reason: "Сначала сопоставь выплату с конкретной бумагой.",
  action: "instrument",
  security_reg_number: "9Z99-99-99999-Z-999Z",
  security_issuer: 'ОАО "Тестовый эмитент"',
};

function instrument(id: number, name: string, instrumentType: "bond" | "stock" = "bond") {
  return {
    id,
    name,
    instrument_type: instrumentType,
    currency: "RUB",
    isin: `RU000A0123${String(id).padStart(2, "0")}`,
    is_active: true,
  };
}

function mount(operation: BrokerSourceOperation = baseOperation, onLink = vi.fn()) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: Infinity } },
  });
  render(
    <QueryClientProvider client={client}>
      <BrokerSourcesInstrumentLink
        monthId={21}
        operation={operation}
        busy={false}
        hasOriginal={true}
        onLink={onLink}
      />
    </QueryClientProvider>,
  );
  return onLink;
}

beforeEach(() => {
  vi.clearAllMocks();
  api.instruments.mockResolvedValue([
    instrument(7, 'ОАО "Тестовый эмитент" 001P-01'),
    instrument(8, 'ПАО "Другой эмитент" 001P-01'),
  ]);
  api.positions.mockResolvedValue([{ instrument_id: 7 }, { instrument_id: 8 }]);
});

it("suggests the only exact issuer match among account holdings and waits for a click", async () => {
  const onLink = mount({ ...baseOperation, security_issuer: "ОАО «Тестовый эмитент»" });
  const select = await screen.findByLabelText("Бумага для сопоставления");

  await waitFor(() => expect(select).toHaveValue("7"));
  expect(screen.getByText("Предложено по счёту — подтверди")).toBeVisible();
  expect(onLink).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Привязать и записать" }));
  expect(onLink).toHaveBeenCalledWith(7);
});

it.each(["001Р-01", "001P-01", "БО-П01", "BO-P01"])(
  "recognizes only the supported bond series suffix %s",
  async (series) => {
    api.instruments.mockResolvedValue([instrument(7, `АО «Тестовый эмитент» ${series}`)]);
    api.positions.mockResolvedValue([{ instrument_id: 7 }]);
    mount({ ...baseOperation, security_issuer: 'ПАО "Тестовый эмитент"' });

    const select = await screen.findByLabelText("Бумага для сопоставления");
    await waitFor(() => expect(select).toHaveValue("7"));
    expect(screen.getByText("Предложено по счёту — подтверди")).toBeVisible();
  },
);

it("leaves the selection empty when multiple same-issuer securities are held", async () => {
  api.instruments.mockResolvedValue([
    instrument(7, 'ОАО "Тестовый эмитент" 001P-01'),
    instrument(8, 'АО "Тестовый эмитент" BO-P02'),
    instrument(9, 'АО "Другой эмитент" 001P-01'),
  ]);
  api.positions.mockResolvedValue([
    { instrument_id: 7 },
    { instrument_id: 8 },
    { instrument_id: 9 },
  ]);
  mount();

  const select = await screen.findByLabelText("Бумага для сопоставления");
  await waitFor(() => expect(select).toHaveValue(""));
  expect(screen.queryByText(/Предложено по/)).toBeNull();
  expect(screen.getByRole("button", { name: "Привязать и записать" })).toBeDisabled();
});

it("clears the suggestion hint after the owner changes or clears the selection", async () => {
  mount();
  const select = await screen.findByLabelText("Бумага для сопоставления");

  await waitFor(() => expect(select).toHaveValue("7"));
  fireEvent.change(select, { target: { value: "8" } });
  expect(screen.queryByText("Предложено по счёту — подтверди")).toBeNull();
  fireEvent.change(select, { target: { value: "" } });
  expect(select).toHaveValue("");
  expect(screen.queryByText(/Предложено по/)).toBeNull();
});

it("preselects a provider-matched dividend stock for confirmation without auto-linking", async () => {
  const operation: BrokerSourceOperation = {
    ...baseOperation,
    classification: "dividend",
    instrument_id: 9,
    security_reg_number: "1-01-99999-Z",
    security_issuer: 'ПАО "РЖД"',
  };
  api.instruments.mockResolvedValue([instrument(9, "Synthetic share", "stock")]);
  api.positions.mockResolvedValue([]);
  const onLink = mount(operation);

  const select = await screen.findByLabelText("Бумага для сопоставления");
  await waitFor(() => expect(select).toHaveValue("9"));
  expect(screen.getByText("Предложено по госномеру — подтверди")).toBeVisible();
  expect(onLink).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Привязать и записать" }));
  expect(onLink).toHaveBeenCalledWith(9);
});

it("does not match an arbitrary suffix or a different issuer", async () => {
  api.instruments.mockResolvedValue([
    instrument(7, 'ОАО "Тестовый эмитент" 001P-01-other'),
    instrument(8, 'ОАО "Другой эмитент" 001P-01'),
  ]);
  api.positions.mockResolvedValue([{ instrument_id: 7 }, { instrument_id: 8 }]);
  mount();

  const select = await screen.findByLabelText("Бумага для сопоставления");
  await waitFor(() => expect(select).toHaveValue(""));
  expect(within(document.body).queryByText(/Предложено по/)).toBeNull();
});
