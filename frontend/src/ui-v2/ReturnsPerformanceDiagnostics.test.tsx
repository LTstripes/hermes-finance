import { QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { PerformanceReadiness } from "../api/types";
import { createQueryClient } from "../queryClient";
import { classReturnsFixture } from "../test/classReturnsFixture";
import ReturnsPerformanceDiagnostics from "./ReturnsPerformanceDiagnostics";
import UiV2ReturnsAccountPage from "./UiV2ReturnsAccountPage";
import { returnsDiagnosticsFixture } from "../test/returnsDiagnosticsFixture";

const START = "2031-05-31";
const END = "2031-07-31";

function LocationProbe() {
  const location = useLocation();
  return <output data-testid="test-location">{`${location.pathname}${location.search}`}</output>;
}

function readinessFixture(options: {
  scope?: "portfolio" | "account";
  accountId?: number | null;
  xirr?: string | null;
  twrr?: string | null;
}): PerformanceReadiness {
  const scope = options.scope ?? "portfolio";
  const accountId = options.accountId ?? null;
  const xirr = options.xirr ?? "7.42";
  const twrr = options.twrr ?? "6.10";
  const forMetric = (
    kind: "xirr" | "twrr",
    value: string | null,
  ): PerformanceReadiness["xirr"] => ({
    metric: kind,
    scope,
    account_id: accountId,
    performance_currency: "RUB",
    value,
    value_unit: "percentage_points",
    annualized: kind === "xirr",
    period: { start_date: START, end_date: END },
    availability: "available",
    quality: "exact",
    reason_codes: [],
  });
  return {
    schema_version: 1,
    scope,
    account_id: accountId,
    start_date: START,
    end_date: END,
    performance_currency: "RUB",
    xirr: forMetric("xirr", xirr),
    twrr: forMetric("twrr", twrr),
    evidence: {
      scope,
      account_id: accountId,
      start_date: START,
      end_date: END,
      performance_currency: "RUB",
      availability: "available",
      reason_codes: [],
      scope_membership: {
        status: "complete",
        account_ids: [1, 3],
        missing_or_ambiguous_account_ids: [],
        reason_codes: [],
      },
      cash_boundary_coverage: {
        status: "complete",
        account_ids: [3],
        missing_or_incomplete_account_ids: [],
        reason_codes: [],
      },
      in_kind_boundary_coverage: {
        status: "complete",
        account_ids: [],
        missing_or_incomplete_account_ids: [],
        reason_codes: [],
      },
    },
    diagnostics: [],
  };
}

function setup(
  path: string,
  months?: Array<Record<string, unknown>>,
  scenario?: {
    portfolio: ReturnType<typeof readinessFixture>;
    account?: (id: number) => ReturnType<typeof readinessFixture>;
    accounts?: Array<Record<string, unknown>>;
    accountsError?: boolean;
  },
  integrated = false,
) {
  const client = createQueryClient();
  const reads: string[] = [];
  const monthRows = months ?? [
    {
      id: 90,
      year: 2031,
      month: 5,
      status: "closed",
      snapshot_date: START,
      source: "manual",
    },
    {
      id: 91,
      year: 2031,
      month: 7,
      status: "closed",
      snapshot_date: END,
      source: "manual",
    },
  ];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, options?: RequestInit) => {
      const url = new URL(String(input), "http://localhost");
      reads.push(`${options?.method ?? "GET"} ${url.pathname}${url.search}`);
      if (url.pathname === "/api/accounts" && scenario?.accountsError) {
        return new Response(null, { status: 503 });
      }
      let data: unknown;
      switch (url.pathname) {
        case "/api/returns/context":
        case "/api/returns/overview":
          data = returnsDiagnosticsFixture(url, [{ id: 1, name: "Synthetic A" }]);
          break;
        case "/api/performance/preparation":
          data = {
            account_id: 1,
            start_date: START,
            end_date: END,
            evidence_token: "synthetic",
            flows: [],
            transfer_links: [],
            cash_coverages: [],
            in_kind_coverages: [],
            movements: [],
            cash_balances: [],
            months: [{ id: 91, period_start: START, period_end: END, status: "draft" }],
          };
          break;
        case "/api/performance/membership":
          data = {
            account_id: 1,
            start_date: START,
            end_date: END,
            scope: "account",
            rows: [],
            identity: "synthetic",
            form_token: "synthetic",
            readiness: readinessFixture({ scope: "account", accountId: 1 }),
          };
          break;
        case "/api/performance/valuation-captures":
          data = {
            scope: "account",
            account_id: 1,
            start_date: START,
            end_date: END,
            performance_currency: "RUB",
            targets: [],
            captured: null,
            readiness: readinessFixture({ scope: "account", accountId: 1 }),
          };
          break;
        case "/api/performance/class-returns":
          data = classReturnsFixture(url.searchParams.get("asset_class") as string, START, END);
          break;
        case "/api/accounts":
          data = scenario?.accounts ?? [
            { id: 1, name: "Депозитный счёт", account_type: "cash", status: "active" },
            { id: 3, name: "Брокерский счёт", account_type: "brokerage", status: "active" },
          ];
          break;
        case "/api/months":
          data = monthRows;
          break;
        case "/api/performance/readiness":
          if (url.searchParams.get("scope") === "account") {
            data =
              scenario?.account?.(Number(url.searchParams.get("account_id"))) ??
              readinessFixture({
                scope: "account",
                accountId: Number(url.searchParams.get("account_id")),
                xirr: "8.00",
                twrr: "7.00",
              });
          } else {
            data = scenario?.portfolio ?? readinessFixture({});
          }
          break;
        case "/api/performance/attribution":
          data = {
            contract: "PERF04A",
            contract_version: 1,
            metric: "value_change_after_external_flows",
            grain: "selected_scope",
            scope: "portfolio",
            account_id: null,
            period: { start_date: START, end_date: END },
            performance_currency: "RUB",
            availability: "available",
            quality: "exact",
            opening_value: { amount: "3151300.00", currency: "RUB" },
            closing_value: { amount: "3203900.00", currency: "RUB" },
            value: { amount: "42600.00", currency: "RUB" },
            external_flow_summary: {
              contributions: { amount: "0.00", currency: "RUB" },
              withdrawals: { amount: "0.00", currency: "RUB" },
              signed_total: { amount: "0.00", currency: "RUB" },
            },
            evidence: {
              opening_valuation: { availability: "available", reason_codes: [] },
              closing_valuation: { availability: "available", reason_codes: [] },
              scope_membership: { status: "complete", reason_codes: [] },
              cash_boundary_coverage: { status: "complete", reason_codes: [] },
              in_kind_boundary_coverage: { status: "complete", reason_codes: [] },
              external_flows: { status: "complete", reason_codes: [] },
            },
            reason_codes: [],
          };
          break;
        default:
          throw new Error(`Unexpected API: ${url.pathname}${url.search}`);
      }
      return new Response(JSON.stringify(data), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }),
  );
  function mount() {
    return render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[path]}>
          <LocationProbe />
          <Routes>
            <Route
              path="v2/returns/account"
              element={integrated ? <UiV2ReturnsAccountPage /> : <ReturnsPerformanceDiagnostics />}
            />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
  }
  return { mount, reads };
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

const PORTFOLIO_PATH = `/v2/returns/account?start=${START}&end=${END}&scope=portfolio`;

function missingCoverageFixture(options: Parameters<typeof readinessFixture>[0] = {}) {
  const body = readinessFixture(options);
  for (const coverage of [
    body.evidence.cash_boundary_coverage,
    body.evidence.in_kind_boundary_coverage,
  ]) {
    coverage.account_ids = [];
    coverage.status = "unknown";
  }
  body.evidence.scope_membership.status = "unknown";
  body.evidence.scope_membership.missing_or_ambiguous_account_ids = [1, 3];
  for (const metric of [body.xirr, body.twrr]) {
    Object.assign(metric, { value: null, availability: "not_computable", quality: "unavailable" });
  }
  return body;
}

describe("ReturnsPerformanceDiagnostics", () => {
  it("shows catalogue and ambiguous candidates without cash/in-kind coverage or invented returns", async () => {
    const portfolio = missingCoverageFixture();
    portfolio.evidence.scope_membership.account_ids = [1];
    const { mount, reads } = setup(PORTFOLIO_PATH, undefined, {
      portfolio,
      accounts: [
        { id: 1, name: "Исторический счёт", status: "archived", include_in_returns: false },
      ],
      account: (id) => {
        return missingCoverageFixture({ scope: "account", accountId: id });
      },
    });
    mount();
    const table = await screen.findByTestId("performance-accounts-table");
    expect(within(table).getAllByRole("row")).toHaveLength(3);
    expect(screen.getByTestId("performance-account-row-1")).toHaveTextContent("Исторический счёт");
    const ambiguous = within(table).getByTestId("performance-account-row-3");
    await waitFor(() => expect(ambiguous).toHaveTextContent("недоступен"));
    expect(ambiguous).toHaveTextContent("Счёт 3");
    expect(ambiguous).toHaveTextContent("История участия отсутствует или неоднозначна");
    expect(within(ambiguous).getAllByText("—")).toHaveLength(2);
    expect(screen.getByTestId("performance-detail-xirr")).not.toHaveTextContent(/\d[,.]\d+%/);
    expect(screen.getByTestId("performance-composition-cash")).toHaveTextContent(
      "Список счетов денежной проверки не подтверждён",
    );
    expect(reads).toContain(
      `GET /api/performance/readiness?start_date=${START}&end_date=${END}&scope=account&account_id=3`,
    );
  });

  it("deduplicates disjoint evidence candidates and keeps each metric independently available", async () => {
    const portfolio = missingCoverageFixture();
    portfolio.evidence.scope_membership.account_ids = [1, 1];
    portfolio.evidence.scope_membership.missing_or_ambiguous_account_ids = [1, 3];
    portfolio.evidence.cash_boundary_coverage.account_ids = [3, 4];
    portfolio.evidence.in_kind_boundary_coverage.account_ids = [4, 5];
    const { mount } = setup(PORTFOLIO_PATH, undefined, {
      portfolio,
      account: (id) => {
        const row = readinessFixture({ scope: "account", accountId: id, xirr: "0.00" });
        Object.assign(row.twrr, {
          value: null,
          availability: "not_computable",
          quality: "unavailable",
        });
        return row;
      },
    });
    mount();
    const table = await screen.findByTestId("performance-accounts-table");
    expect(within(table).getAllByRole("row")).toHaveLength(5);
    const row = within(table).getByTestId("performance-account-row-4");
    await waitFor(() => expect(row).toHaveTextContent("частично доступен"));
    expect(within(row).getByText("0,00%")).toBeVisible();
    expect(within(row).getByText("—")).toBeVisible();
    expect(screen.getByTestId("performance-detail-xirr")).not.toHaveTextContent("0,00%");
  });

  it("distinguishes an empty catalogue from an undetermined historical scope", async () => {
    const portfolio = missingCoverageFixture();
    portfolio.evidence.scope_membership.account_ids = [];
    portfolio.evidence.scope_membership.missing_or_ambiguous_account_ids = [];
    const { mount } = setup(PORTFOLIO_PATH, undefined, { portfolio, accounts: [] });
    mount();
    expect(
      await screen.findByText("Каталог счетов пуст. Исторический состав расчёта не подтверждён."),
    ).toBeVisible();
    expect(screen.queryByTestId("performance-accounts-table")).toBeNull();
    expect(screen.getByTestId("performance-composition-membership")).not.toHaveTextContent(
      "Проблем нет",
    );
  });

  it("does not declare an empty catalogue when its lookup is unavailable", async () => {
    const portfolio = missingCoverageFixture();
    portfolio.evidence.scope_membership.account_ids = [];
    portfolio.evidence.scope_membership.missing_or_ambiguous_account_ids = [];
    const { mount } = setup(PORTFOLIO_PATH, undefined, { portfolio, accountsError: true });
    mount();
    expect(
      await screen.findByText(
        "Нет подтверждённого списка счетов для проверки за этот интервал. Исторический состав расчёта не определён.",
      ),
    ).toBeVisible();
    expect(screen.queryByText(/Каталог счетов пуст/)).toBeNull();
  });

  it("keeps a membership-checked account available for investigation when cash checks require no accounts", async () => {
    const portfolio = readinessFixture({});
    portfolio.evidence.cash_boundary_coverage.account_ids = [];
    const { mount } = setup(PORTFOLIO_PATH, undefined, { portfolio });
    mount();
    expect(await screen.findByTestId("performance-account-row-1")).toBeVisible();
    expect(screen.getByTestId("performance-account-row-3")).toBeVisible();
    expect(screen.getByTestId("performance-composition-cash")).toHaveTextContent(
      "Для этого интервала нет счетов, требующих денежной проверки",
    );
    expect(screen.getByRole("region", { name: "По счетам" })).toHaveTextContent(
      "Наличие строки не подтверждает включение счёта в итог портфеля",
    );
  });

  it("hides stale account metrics without hiding the source-backed candidate", async () => {
    const { mount } = setup(PORTFOLIO_PATH, undefined, {
      portfolio: missingCoverageFixture(),
      account: (id) => ({
        ...readinessFixture({ scope: "account", accountId: id }),
        end_date: START,
      }),
    });
    mount();
    const row = await screen.findByTestId("performance-account-row-1");
    await waitFor(() => expect(row).toHaveTextContent("проверка не завершилась"));
    expect(within(row).getAllByText("—")).toHaveLength(2);
    expect(row).not.toHaveTextContent(/\d[,.]\d+%/);
    expect(within(row).getByRole("link", { name: "Открыть" })).toHaveAttribute(
      "href",
      `/v2/returns/account?start=${START}&end=${END}&scope=account%3A1&diagnostics=performance`,
    );
  });

  it("shows independent metrics, composition and the accounts table", async () => {
    const { mount, reads } = setup(PORTFOLIO_PATH);
    mount();

    expect(await screen.findByTestId("performance-detail-xirr")).toHaveTextContent("+7,42%");
    expect(screen.getByTestId("performance-detail-twrr")).toHaveTextContent("+6,10%");
    expect(screen.getByTestId("performance-detail-period")).toHaveTextContent(/31\.05\.2031/);
    expect(screen.getByTestId("performance-detail-period")).toHaveTextContent(/Портфель/);

    expect(screen.getByTestId("performance-composition-cash")).toHaveTextContent("Брокерский счёт");
    expect(screen.getByTestId("performance-composition-membership")).toHaveTextContent(
      "Депозитный счёт",
    );
    expect(screen.queryByTestId("performance-composition-inkind")).toBeNull();

    const table = await screen.findByTestId("performance-accounts-table");
    const row = within(table).getByTestId("performance-account-row-3");
    await waitFor(() => expect(within(row).getByText("+8,00%")).toBeVisible());
    expect(within(row).getByText("+7,00%")).toBeVisible();
    expect(within(row).getByText("доступен")).toBeVisible();
    expect(within(row).getByRole("link", { name: "Открыть" })).toHaveAttribute(
      "href",
      `/v2/returns/account?start=${START}&end=${END}&scope=account%3A3&diagnostics=performance`,
    );

    expect(screen.getByTestId("performance-detail-bridge")).toHaveTextContent(/42\s?600/);
    const bridgeNote = screen.getByTestId("performance-detail-bridge").parentElement;
    expect(bridgeNote).toHaveTextContent(/Изменение стоимости после внешних потоков/i);
    expect(bridgeNote).toHaveTextContent(/Не прибыль и не доходность/i);
    expect(reads.some((read) => read.includes("/api/performance/readiness"))).toBe(true);

    fireEvent.click(within(row).getByRole("link", { name: "Открыть" }));
    await waitFor(() =>
      expect(screen.getByTestId("performance-detail-period")).toHaveTextContent("Брокерский счёт"),
    );
    expect(await screen.findByTestId("performance-detail-xirr")).toHaveTextContent("+8,00%");
    expect(screen.getByTestId("test-location")).toHaveTextContent(
      `start=${START}&end=${END}&scope=account%3A3&diagnostics=performance`,
    );
    expect(reads).toContain(
      `GET /api/performance/readiness?start_date=${START}&end_date=${END}&scope=account&account_id=3`,
    );
  });

  it("waits for the account catalogue and allows retry without claiming a mismatch", async () => {
    const scenario = { portfolio: readinessFixture({}), accountsError: true };
    const { mount, reads } = setup(
      `/v2/returns/account?start=${START}&end=${END}&scope=account%3A1&diagnostics=performance&prepare_reason=membership_history&prepare_account=1&portfolio_selection=view%3Dportfolio#performance-preparation`,
      undefined,
      scenario,
    );
    mount();
    expect(screen.getByText("Загружаем список счетов…")).toBeVisible();
    expect(screen.queryByText(/Счёт подготовки не соответствует/)).toBeNull();
    const retry = await screen.findByRole("button", { name: "Повторить загрузку счетов" });
    expect(retry).toHaveFocus();
    expect(screen.queryByText(/Счёт подготовки не соответствует/)).toBeNull();
    scenario.accountsError = false;
    fireEvent.click(retry);
    await waitFor(() => expect(screen.getByLabelText("Счёт для проверки")).toHaveValue("1"));
    await waitFor(() => expect(screen.getByLabelText("Счёт для проверки")).toHaveFocus());
    expect(reads.filter((r) => r === "GET /api/accounts")).toHaveLength(2);
    expect(reads.every((r) => r.startsWith("GET "))).toBe(true);
  });

  it("keeps focus on the return link if the user moved on before the catalogue failed", async () => {
    const { mount } = setup(
      `/v2/returns/account?start=${START}&end=${END}&scope=account%3A1&diagnostics=performance&prepare_reason=membership_history&prepare_account=1&portfolio_selection=view%3Dportfolio#performance-preparation`,
      undefined,
      { portfolio: readinessFixture({}), accountsError: true },
    );
    mount();
    const back = screen.getByRole("link", { name: "Вернуться к результату портфеля" });
    back.focus();
    await screen.findByRole("button", { name: "Повторить загрузку счетов" });
    expect(back).toHaveFocus();
  });

  it("keeps account selection available without guessing a target when leaving portfolio scope", async () => {
    const { mount, reads } = setup(
      `${PORTFOLIO_PATH}&diagnostics=performance&prepare_reason=membership_history&portfolio_selection=view%3Dportfolio`,
    );
    mount();
    await screen.findByRole("option", { name: "Брокерский счёт" });
    const beforeSwitch = reads.length;
    fireEvent.change(screen.getByLabelText("Охват"), { target: { value: "account" } });
    await waitFor(() => expect(screen.getByLabelText("Счёт")).toBeEnabled());
    expect(screen.getByLabelText("Охват")).toHaveValue("account");
    expect(screen.getByLabelText("Счёт")).toHaveValue("");
    expect(reads.slice(beforeSwitch).filter((read) => read.includes("scope=account"))).toEqual([]);
    fireEvent.change(screen.getByLabelText("Счёт"), { target: { value: "3" } });
    await waitFor(() => expect(screen.getByLabelText("Счёт для проверки")).toHaveValue("3"));
    expect(screen.getByRole("link", { name: "Вернуться к результату портфеля" })).toHaveAttribute(
      "href",
      "/v2/returns?view=portfolio",
    );
  });

  it("drops the previous membership target when switching accounts inside diagnostics", async () => {
    const { mount } = setup(
      `/v2/returns/account?start=${START}&end=${END}&scope=account%3A1&diagnostics=performance&prepare_reason=membership_history&prepare_account=1&portfolio_selection=view%3Dportfolio`,
    );
    mount();
    await waitFor(() => expect(screen.getByLabelText("Счёт для проверки")).toHaveValue("1"));
    fireEvent.change(screen.getByLabelText("Счёт"), { target: { value: "3" } });
    await waitFor(() => expect(screen.getByLabelText("Счёт для проверки")).toHaveValue("3"));
    expect(screen.getByTestId("test-location")).not.toHaveTextContent("prepare_account");
    expect(screen.queryByText(/Счёт подготовки не соответствует/)).toBeNull();
  });

  it("rejects a reversed interval as a context error without fetching readiness", async () => {
    const { mount, reads } = setup(`/v2/returns/account?start=${END}&end=${START}&scope=portfolio`);
    mount();

    expect(await screen.findByText(/Начальная дата позже конечной/i)).toBeVisible();
    expect(reads.some((read) => read.includes("/api/performance/readiness"))).toBe(false);
  });

  it("rejects an unknown account without falling back to the portfolio", async () => {
    const { mount } = setup(
      `/v2/returns/account?start=${START}&end=${END}&scope=account&account_id=999`,
    );
    mount();

    expect(await screen.findByText(/недоступен.*Портфель не подставляется/i)).toBeVisible();
  });

  it("offers an explicit portfolio action for an incompatible classes account URL", async () => {
    const { mount } = setup(
      `${PORTFOLIO_PATH}&view=classes`.replace("scope=portfolio", "scope=account&account_id=3"),
    );
    mount();

    expect(await screen.findByText(/По классам — только весь портфель/i)).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "По счетам" }));
    await screen.findByTestId("performance-accounts-table");
    expect(screen.getByTestId("test-location")).toHaveTextContent("view=accounts");
    expect(screen.getByTestId("test-location")).toHaveTextContent("scope=portfolio");
    expect(screen.getByTestId("test-location")).not.toHaveTextContent("account_id");
    fireEvent.click(screen.getByRole("button", { name: "По классам" }));
    expect(screen.getByTestId("test-location")).toHaveTextContent("view=classes");
    expect(screen.getByTestId("test-location")).toHaveTextContent(`start=${START}&end=${END}`);
    await waitFor(() =>
      expect(screen.getByTestId("class-return-stock")).toHaveTextContent("+10,13%"),
    );
  });

  it("switches a normal account view to portfolio classes and back with exact dates", async () => {
    const { mount, reads } = setup(
      PORTFOLIO_PATH.replace("scope=portfolio", "scope=account&account_id=3"),
    );
    mount();
    expect(await screen.findByTestId("performance-detail-xirr")).toHaveTextContent("+8,00%");
    fireEvent.click(screen.getByRole("button", { name: "По классам" }));
    await waitFor(() =>
      expect(screen.getByTestId("class-return-stock")).toHaveTextContent("+10,13%"),
    );
    expect(screen.getByTestId("test-location")).toHaveTextContent("scope=portfolio");
    expect(screen.getByTestId("test-location")).not.toHaveTextContent("account_id");
    expect(screen.queryByTestId("performance-detail-xirr")).toBeNull();
    expect(screen.queryByTestId("performance-detail-bridge")).toBeNull();
    const readCount = reads.length;
    await waitFor(() => expect(reads.length).toBe(readCount));
    fireEvent.click(screen.getByRole("button", { name: "По счетам" }));
    await screen.findByTestId("performance-accounts-table");
    expect(screen.getByTestId("test-location")).toHaveTextContent(
      `start=${START}&end=${END}&scope=portfolio&view=accounts`,
    );
    expect(screen.queryByTestId("class-return-stock")).toBeNull();
  });

  it("disables a preset without an exact snapshot date", async () => {
    const { mount } = setup(PORTFOLIO_PATH);
    mount();

    const preset = await screen.findByRole("button", { name: "1 мес." });
    expect(preset).toBeDisabled();
    expect(preset).toHaveAttribute("title", expect.stringContaining("Нет снимка на точную дату"));
  });

  it("applies YTD and all-history presets from exact closed boundaries", async () => {
    const { mount } = setup(PORTFOLIO_PATH, [
      {
        id: 88,
        year: 2030,
        month: 6,
        status: "closed",
        snapshot_date: "2030-06-30",
        source: "manual",
      },
      {
        id: 89,
        year: 2030,
        month: 12,
        status: "closed",
        snapshot_date: "2030-12-31",
        source: "manual",
      },
      {
        id: 90,
        year: 2031,
        month: 5,
        status: "closed",
        snapshot_date: START,
        source: "manual",
      },
      {
        id: 91,
        year: 2031,
        month: 7,
        status: "closed",
        snapshot_date: END,
        source: "manual",
      },
    ]);
    mount();

    await screen.findByTestId("performance-detail-period");
    fireEvent.click(await screen.findByRole("button", { name: "С начала года" }));
    await waitFor(() =>
      expect(screen.getByTestId("test-location")).toHaveTextContent("start=2030-12-31"),
    );
    fireEvent.click(screen.getByRole("button", { name: "Вся история" }));
    await waitFor(() =>
      expect(screen.getByTestId("test-location")).toHaveTextContent("start=2030-06-30"),
    );
  });

  it("keeps period controls keyboard-operable", async () => {
    const { mount } = setup(PORTFOLIO_PATH);
    mount();

    await screen.findByTestId("performance-detail-period");
    const apply = screen.getByRole("button", { name: "Применить даты" });
    apply.focus();
    expect(apply).toHaveFocus();
    const scope = screen.getByLabelText("Охват");
    scope.focus();
    expect(scope).toHaveFocus();
  });
});

it("Returns host retains deposit refusal, class metrics and period horizons", async () => {
  const { mount } = setup(
    PORTFOLIO_PATH + "&diagnostics=performance&view=classes",
    undefined,
    undefined,
    true,
  );
  mount();
  await waitFor(() =>
    expect(screen.getByTestId("class-return-deposit")).toHaveTextContent(
      "Расчёт не поддерживается",
    ),
  );
  expect(screen.getByTestId("class-return-stock")).toHaveTextContent("+10,13%");
  expect(screen.getByRole("button", { name: "1 мес." })).toBeDisabled();
  expect(screen.getByRole("button", { name: "3 мес." })).toBeDisabled();
  expect(screen.getByRole("button", { name: "12 мес." })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Вся история" })).toBeEnabled();
});

it("Returns account host retains Owner operation and membership preparation", async () => {
  const { mount } = setup(
    "/v2/returns/account?start=" +
      START +
      "&end=" +
      END +
      "&scope=account:1&diagnostics=performance&prepare_account=1&prepare_reason=cash_history",
    undefined,
    undefined,
    true,
  );
  mount();
  fireEvent.click(await screen.findByRole("button", { name: "Добавить операцию" }));
  expect(screen.getByLabelText("Сумма операции")).toBeVisible();
  expect(screen.getByRole("button", { name: "Сохранить операцию" })).toBeDisabled();
  fireEvent.click(await screen.findByRole("button", { name: "Добавить явный интервал" }));
  expect(screen.getByLabelText("Конец включительно")).toBeVisible();
});
