import { QueryClient, QueryClientProvider, QueryObserver } from "@tanstack/react-query";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { Link, MemoryRouter, Route, Routes, useLocation, useNavigate } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { apiRequest, notifyApiWrite } from "../api/client";
import type { MonthWorkingStatus } from "../api/types";
import { createQueryClient, queryKeys } from "../queryClient";
import { UiV2DataSubnav } from "./UiV2DataShell";
import { MonthNavigationGuard } from "./MonthNavigationGuard";
import { UiV2Shell } from "./UiV2Shell";

vi.unmock("./UiV2MonthPlate");

function LocationProbe() {
  const location = useLocation();
  return (
    <output data-testid="location">{`${location.pathname}${location.search}${location.hash}`}</output>
  );
}

const draftStatus: MonthWorkingStatus = {
  month: {
    id: 7,
    year: 2031,
    month: 11,
    status: "draft",
    snapshot_date: "2031-11-30",
    source: "manual",
  },
  completed_steps: 4,
  total_steps: 9,
};

function closedStatus(): MonthWorkingStatus {
  if (!draftStatus.month) throw new Error("synthetic month is missing");
  return { ...draftStatus, month: { ...draftStatus.month, status: "closed" } };
}

function respondWith(body: unknown, status = 200) {
  const fetchMock = vi.fn(
    async () =>
      new Response(JSON.stringify(body), {
        status,
        headers: { "Content-Type": "application/json" },
      }),
  );
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function withClient(children: ReactNode, client = new QueryClient()) {
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

function renderShell(path = "/v2") {
  return render(
    withClient(
      <MemoryRouter initialEntries={[path]}>
        <UiV2Shell active="home" header={<h1>Обзор</h1>}>
          <p>Контент</p>
        </UiV2Shell>
        <LocationProbe />
      </MemoryRouter>,
    ),
  );
}

beforeEach(() => {
  respondWith({ month: null, completed_steps: 0, total_steps: 10 });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("UiV2Shell native navigation", () => {
  it("starts a new section at the top from the menu or brand only, leaving POP and ordinary links alone", async () => {
    const user = userEvent.setup();
    const scroll = vi.fn();
    vi.stubGlobal("scrollTo", scroll);
    function Controls() {
      const navigate = useNavigate();
      return (
        <>
          <button type="button" onClick={() => navigate(-1)}>
            Назад
          </button>
          <button type="button" onClick={() => navigate(1)}>
            Вперёд
          </button>
          <Link to="/v2">Обычная ссылка</Link>
          <Link to="/v2/income?month=91#details">Уточнить</Link>
        </>
      );
    }
    render(
      withClient(
        <MemoryRouter initialEntries={["/v2/capital?month=91#capital-change-title"]}>
          <UiV2Shell header={null} loadMonthStatus={false}>
            <Controls />
          </UiV2Shell>
          <LocationProbe />
        </MemoryRouter>,
      ),
    );
    const menu = within(screen.getByRole("navigation", { name: "Основная навигация" }));
    const income = menu.getByRole("link", { name: "Доходы" });
    for (const modifier of ["ctrlKey", "metaKey", "shiftKey", "altKey"]) {
      let handled = true;
      // Observe what reaches the browser, then prevent jsdom from opening another document.
      window.addEventListener(
        "click",
        (event) => {
          handled = event.defaultPrevented;
          event.preventDefault();
        },
        { once: true },
      );
      fireEvent.click(income, { [modifier]: true });
      expect(handled).toBe(false);
    }
    expect(screen.getByTestId("location")).toHaveTextContent(
      "/v2/capital?month=91#capital-change-title",
    );
    expect(scroll).not.toHaveBeenCalled();
    income.focus();
    await user.keyboard("{Enter}");
    expect(screen.getByTestId("location")).toHaveTextContent(/^\/v2\/income$/);
    expect(scroll).toHaveBeenCalledExactlyOnceWith({ top: 0, behavior: "instant" });
    await user.click(screen.getByRole("link", { name: "Уточнить" }));
    expect(screen.getByTestId("location")).toHaveTextContent("/v2/income?month=91#details");
    await user.click(screen.getByRole("link", { name: "Обычная ссылка" }));
    expect(scroll).toHaveBeenCalledTimes(1);
    await user.click(menu.getByRole("link", { name: "Настройки" }));
    await user.click(screen.getByRole("link", { name: /Finance/ }));
    expect(scroll).toHaveBeenCalledTimes(3);
    await user.click(screen.getByRole("button", { name: "Назад" }));
    expect(screen.getByTestId("location")).toHaveTextContent("/v2/data/overview");
    await user.click(screen.getByRole("button", { name: "Вперёд" }));
    expect(screen.getByTestId("location")).toHaveTextContent(/^\/v2$/);
    expect(scroll).toHaveBeenCalledTimes(3);
  });

  it("leaves a dirty month in place until the confirmed menu navigation commits", async () => {
    const scroll = vi.fn();
    vi.stubGlobal("scrollTo", scroll);
    const discard = vi.fn();
    render(
      withClient(
        <MemoryRouter initialEntries={["/v2/close"]}>
          <UiV2Shell header={null} loadMonthStatus={false}>
            <Routes>
              <Route
                path="/v2/close"
                element={<MonthNavigationGuard dirty pending={false} onDiscard={discard} />}
              />
              <Route path="/v2" element={<h1>Новый раздел</h1>} />
            </Routes>
          </UiV2Shell>
        </MemoryRouter>,
      ),
    );
    const home = screen.getByRole("link", { name: "Обзор" });
    fireEvent.click(home);
    fireEvent.click(screen.getByRole("button", { name: "Остаться" }));
    expect(scroll).not.toHaveBeenCalled();
    expect(discard).not.toHaveBeenCalled();
    fireEvent.click(home);
    fireEvent.click(screen.getByRole("button", { name: "Перейти без сохранения" }));
    expect(await screen.findByRole("heading", { name: "Новый раздел" })).toBeVisible();
    expect(discard).toHaveBeenCalledWith("/v2");
    expect(scroll).toHaveBeenCalledExactlyOnceWith({ top: 0, behavior: "instant" });
  });

  it.each([
    "/api/broker-months/apply",
    "/api/broker-months/intakes",
    "/api/broker-months/intakes/1/decisions",
    "/api/broker-months/intakes/1/finance-link",
    "/api/months/7/broker-sources",
  ])("leaves source dependencies to the command's ACK and GET at %s", async (path) => {
    const client = createQueryClient();
    const dependencies = [["accounts"], ["instruments"], ["broker-identity-mappings"]];
    for (const key of dependencies) client.setQueryData(key, ["saved"], { updatedAt: 1 });
    let finishOldRead: (value: string[]) => void = () => {};
    const oldRead = client
      .fetchQuery({
        queryKey: dependencies[0],
        queryFn: () =>
          new Promise<string[]>((resolve) => {
            finishOldRead = resolve;
          }),
      })
      .catch(() => undefined);
    const projection = ["returns", "synthetic"];
    client.setQueryData(projection, "before-write");
    const view = render(
      withClient(
        <MemoryRouter>
          <UiV2Shell header={<h1>Месяц</h1>}>Контент</UiV2Shell>
        </MemoryRouter>,
        client,
      ),
    );
    const dependencyEvents: string[] = [];
    const stop = client.getQueryCache().subscribe((event) => {
      if (
        event.type === "updated" &&
        event.action.type === "invalidate" &&
        dependencies.some((key) => key[0] === event.query.queryKey[0])
      )
        dependencyEvents.push(String(event.query.queryKey[0]));
    });
    try {
      await act(() => notifyApiWrite(path, "POST"));
      finishOldRead(["obsolete"]);
      await oldRead;
      expect(client.getQueryData(dependencies[0])).toEqual(["saved"]);
      expect(dependencyEvents).toEqual([]);
      for (const key of dependencies) expect(client.getQueryState(key)?.isInvalidated).toBe(false);
      expect(client.getQueryState(projection)?.isInvalidated).toBe(true);
      const queryFn = vi.fn().mockResolvedValue("after-write");
      const observer = new QueryObserver(client, { queryKey: projection, queryFn });
      const stopObserver = observer.subscribe(() => {});
      await vi.waitFor(() => expect(client.getQueryData(projection)).toBe("after-write"));
      stopObserver();
    } finally {
      stop();
      view.unmount();
      client.clear();
    }
  });

  it("restarts a pending investment projection after a write, preserving it across backup creation", async () => {
    const client = createQueryClient();
    const key = ["returns", "investment-results", "report=11"];
    let pending: AbortSignal | undefined;
    const queryFn = vi
      .fn()
      .mockImplementationOnce(({ signal }) => {
        pending = signal;
        return new Promise(() => {});
      })
      .mockResolvedValue("fresh");
    const observer = new QueryObserver(client, { queryKey: key, queryFn });
    const stop = observer.subscribe(() => {});
    const view = render(
      withClient(
        <MemoryRouter>
          <UiV2Shell header={<h1>Обзор</h1>}>Контент</UiV2Shell>
        </MemoryRouter>,
        client,
      ),
    );
    try {
      await act(() => notifyApiWrite("/api/backups", "POST"));
      expect(pending?.aborted).toBe(false);
      await act(() => notifyApiWrite("/api/positions/1", "PATCH"));
      expect(pending?.aborted).toBe(true);
      await vi.waitFor(() => expect(client.getQueryData(key)).toBe("fresh"));
    } finally {
      stop();
      view.unmount();
      client.clear();
    }
  });

  it("invalidates active writer reads without restarting them before the writer readback", async () => {
    const client = createQueryClient();
    const key = queryKeys.months;
    const queryFn = vi.fn().mockResolvedValueOnce("before-write").mockResolvedValue("after-write");
    const observer = new QueryObserver(client, { queryKey: key, queryFn });
    const stop = observer.subscribe(() => {});
    await vi.waitFor(() => expect(client.getQueryData(key)).toBe("before-write"));
    const view = render(
      withClient(
        <MemoryRouter>
          <UiV2Shell header={<h1>Капитал</h1>}>Контент</UiV2Shell>
        </MemoryRouter>,
        client,
      ),
    );
    try {
      await act(() => apiRequest("/api/positions/1", { method: "PATCH", body: {} }));
      expect(client.getQueryState(key)?.isInvalidated).toBe(true);
      expect(client.getQueryData(key)).toBe("before-write");
      expect(queryFn).toHaveBeenCalledTimes(1);
      // Only the writer's independent readback starts the next request.
      await act(() => observer.refetch());
      await vi.waitFor(() => expect(client.getQueryData(key)).toBe("after-write"));
      expect(queryFn).toHaveBeenCalledTimes(2);
    } finally {
      stop();
      view.unmount();
      client.clear();
    }
  });

  it("invalidates inactive projections after a write and rejects late pre-write responses", async () => {
    const client = createQueryClient();
    const key = ["synthetic-capital"];
    client.setQueryData(key, "saved", { updatedAt: 1 });
    let finishOldRead: (value: string) => void = () => {};
    const oldRead = client
      .fetchQuery({
        queryKey: key,
        queryFn: () =>
          new Promise<string>((resolve) => {
            finishOldRead = resolve;
          }),
      })
      .catch(() => undefined);
    const view = render(
      withClient(
        <MemoryRouter>
          <UiV2Shell header={<h1>Капитал</h1>}>Контент</UiV2Shell>
        </MemoryRouter>,
        client,
      ),
    );
    await act(() => apiRequest("/api/positions/1", { method: "PATCH", body: {} }));
    expect(client.getQueryState(key)?.isInvalidated).toBe(true);
    finishOldRead("obsolete");
    await oldRead;
    expect(client.getQueryData(key)).toBe("saved");
    const queryFn = vi.fn().mockResolvedValue("after-write");
    const observer = new QueryObserver(client, { queryKey: key, queryFn });
    const stop = observer.subscribe(() => {});
    await vi.waitFor(() => expect(client.getQueryData(key)).toBe("after-write"));
    expect(queryFn).toHaveBeenCalledTimes(1);
    stop();
    view.unmount();
    client.clear();
  });

  it("keeps an active read in flight and lets its writer own the next readback", async () => {
    const client = createQueryClient();
    const key = queryKeys.instruments;
    client.setQueryData(key, "saved");
    let finishRead: (value: string) => void = () => {};
    let signal: AbortSignal | undefined;
    const observer = new QueryObserver(client, {
      queryKey: key,
      queryFn: (context) => {
        signal = context.signal;
        return new Promise<string>((resolve) => {
          finishRead = resolve;
        });
      },
    });
    const stop = observer.subscribe(() => {});
    const view = render(
      withClient(
        <MemoryRouter>
          <UiV2Shell header={<h1>Справочники</h1>}>Контент</UiV2Shell>
        </MemoryRouter>,
        client,
      ),
    );
    const pending = observer.refetch();
    try {
      await act(() => notifyApiWrite("/api/instruments/1", "PATCH"));
      expect(signal?.aborted).toBe(false);
      expect(client.getQueryState(key)?.isInvalidated).toBe(true);
      finishRead("readback");
      await act(() => pending);
      expect(client.getQueryData(key)).toBe("readback");
    } finally {
      stop();
      view.unmount();
      client.clear();
    }
  });

  it("refreshes only the working plate after a write and leaves restore to its own refresh", async () => {
    const client = createQueryClient();
    const fetchMock = respondWith(draftStatus);
    const view = render(
      withClient(
        <MemoryRouter>
          <UiV2Shell header={<h1>Месяц</h1>}>Контент</UiV2Shell>
        </MemoryRouter>,
        client,
      ),
    );
    try {
      await screen.findByRole("link", { name: /Рабочий месяц/ });
      await act(() => notifyApiWrite("/api/positions/1", "PATCH"));
      await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
      await act(() => notifyApiWrite("/api/backups/synthetic/restore", "POST"));
      expect(fetchMock).toHaveBeenCalledTimes(2);
      expect(client.getQueryState(queryKeys.monthWorkingStatus)?.isInvalidated).toBe(true);
    } finally {
      view.unmount();
      client.clear();
    }
  });
  it.each([
    "/v2/returns",
    "/v2/returns/account?scope=portfolio",
    "/v2/returns/instrument/RU000A000001",
  ])("marks the Returns parent current at %s", (path) => {
    render(
      withClient(
        <MemoryRouter initialEntries={[path]}>
          <UiV2Shell header={<h1>Синтетическая страница</h1>}>Контент</UiV2Shell>
        </MemoryRouter>,
      ),
    );
    const navigation = screen.getByRole("navigation", { name: "Основная навигация" });
    expect(within(navigation).getByRole("link", { name: "Портфель" })).toHaveAttribute(
      "aria-current",
      "page",
    );
    expect(navigation.querySelectorAll('[aria-current="page"]')).toHaveLength(1);
  });

  it.each(["/v2/close?month=7", "/v2/data/months/7", "/v2/reports/7"])(
    "marks the month plate at %s without selecting Settings",
    async (path) => {
      respondWith(draftStatus);
      render(
        withClient(
          <MemoryRouter initialEntries={[path]}>
            <UiV2Shell header={<h1>Все месяцы</h1>}>Контент</UiV2Shell>
          </MemoryRouter>,
        ),
      );
      expect(await screen.findByRole("link", { name: /Рабочий месяц/ })).toHaveAttribute(
        "aria-current",
        "page",
      );
      expect(screen.getByRole("link", { name: "Настройки" })).not.toHaveAttribute("aria-current");
    },
  );

  it("keeps Close keyboard-operable and every shell link in v2", async () => {
    const user = userEvent.setup();
    renderShell();
    expect(screen.queryByText("Основной интерфейс")).not.toBeInTheDocument();
    expect(screen.queryByText("Рабочие разделы")).not.toBeInTheDocument();
    const close = screen.getByRole("link", { name: "Месяц" });
    expect(close).toHaveAttribute("href", "/v2/close");
    close.focus();
    expect(close).toHaveFocus();
    await user.keyboard("{Enter}");
    expect(screen.getByTestId("location")).toHaveTextContent("/v2/close");
    for (const link of screen.getAllByRole("link")) {
      expect(link.getAttribute("href")).toMatch(/^(\/v2(?:\/|$)|#)/);
    }
    expect(screen.queryByRole("link", { name: "История и результаты" })).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Доход и цели" })).not.toBeInTheDocument();
    expect(screen.queryByText(/предыдущем интерфейсе/i)).not.toBeInTheDocument();
  });

  it.each([["Настройки", "/v2/data/overview"]])(
    "links %s to its native workspace",
    (label, href) => {
      renderShell();
      expect(screen.getByRole("link", { name: label })).toHaveAttribute("href", href);
      expect(screen.queryByRole("link", { name: /UI v1/ })).not.toBeInTheDocument();
    },
  );

  it("groups data tools under one Settings navigation entry while preserving their native deep links", () => {
    render(
      withClient(
        <MemoryRouter>
          <UiV2Shell active="data" header={<h1>Настройки</h1>}>
            <UiV2DataSubnav active="app" />
          </UiV2Shell>
        </MemoryRouter>,
      ),
    );
    const primary = screen.getByRole("navigation", { name: "Основная навигация" });
    expect(within(primary).getByRole("link", { name: "Настройки" })).toHaveAttribute(
      "href",
      "/v2/data/overview",
    );
    expect(within(primary).queryByRole("link", { name: "Данные" })).toBeNull();
    for (const [name, href] of [
      ["Обзор", "/v2/data/overview"],
      ["Источники данных", "/v2/data"],
      ["Приложение", "/v2/data/app"],
      ["Категории и правила", "/v2/data/rules"],
      ["Резервная копия", "/v2/data/files#files-backups-title"],
      ["Отчёт для AI", "/v2/data/files#files-exports-title"],
      ["Счета и инструменты", "/v2/data/catalogs"],
    ])
      expect(
        within(screen.getByRole("navigation", { name: "Разделы настроек" })).getByRole("link", {
          name,
        }),
      ).toHaveAttribute("href", href);
    const settings = screen.getByRole("navigation", { name: "Разделы настроек" });
    expect(within(settings).getAllByRole("link")).toHaveLength(7);
    for (const name of ["Отчётные месяцы", "Выплаты", "Разбор источника"])
      expect(within(settings).queryByRole("link", { name })).toBeNull();
  });

  it.each([
    ["", "Резервная копия"],
    ["#files-backups-title", "Резервная копия"],
    ["#files-exports-title", "Отчёт для AI"],
  ])("marks the exact files destination on direct entry %s", (hash, title) => {
    render(
      <MemoryRouter initialEntries={[`/v2/data/files?month=12${hash}`]}>
        <UiV2DataSubnav active="files" />
      </MemoryRouter>,
    );
    expect(screen.getByRole("link", { current: "page" })).toHaveTextContent(title);
    expect(screen.getByRole("link", { name: "Категории и правила" })).toHaveAttribute(
      "href",
      "/v2/data/rules?month=12",
    );
  });

  it.each(["?month=0", "?month=12&month=91"])(
    "preserves invalid month parameters in settings tabs: %s",
    (query) => {
      render(
        <MemoryRouter initialEntries={[`/v2/data${query}#diagnostics`]}>
          <UiV2DataSubnav active="sources" monthId={12} />
        </MemoryRouter>,
      );
      expect(screen.getByRole("link", { name: "Приложение" })).toHaveAttribute(
        "href",
        `/v2/data/app${query}#diagnostics`,
      );
    },
  );
});

describe("UiV2MonthPlate", () => {
  it("keeps the settled status on another page when only staleTime elapsed", () => {
    const client = createQueryClient();
    client.setQueryData(queryKeys.monthWorkingStatus, draftStatus, { updatedAt: 1 });
    const fetchMock = respondWith(closedStatus());
    render(
      withClient(
        <MemoryRouter initialEntries={["/v2"]}>
          <UiV2Shell header={null}>Контент</UiV2Shell>
        </MemoryRouter>,
        client,
      ),
    );
    expect(screen.getByRole("link", { name: /Рабочий месяц/ })).toHaveTextContent("4 из 9 шагов");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("shows the draft month with its step progress and opens that month", async () => {
    respondWith(draftStatus);
    renderShell();
    const plate = await screen.findByRole("link", { name: /Рабочий месяц/ });
    expect(plate).toHaveAccessibleName(/^Рабочий месяц: Ноябрь.2031, 4 из 9 шагов. Продолжить$/);
    expect(plate).toHaveTextContent("4 из 9 шагов");
    expect(plate).toHaveAttribute("href", "/v2/close?month=7");
  });

  it("shows a closed month with its snapshot date, not as progress", async () => {
    respondWith(closedStatus());
    renderShell();
    const plate = await screen.findByRole("link", { name: /Рабочий месяц/ });
    expect(plate).toHaveTextContent("Закрыт · снимок 30.11.2031");
    expect(plate).not.toHaveTextContent("из 10");
  });

  it("marks the month workspace as the current page", async () => {
    respondWith(draftStatus);
    renderShell("/v2/close?month=7");
    expect(await screen.findByRole("link", { name: /Рабочий месяц/ })).toHaveAttribute(
      "aria-current",
      "page",
    );
  });

  it("stays a plain month link when the status read fails", async () => {
    const fetchMock = respondWith({ error: { code: "synthetic", message: "x", details: [] } }, 500);
    renderShell();
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(await screen.findByRole("link", { name: /^Месяц/ })).toHaveAttribute(
      "href",
      "/v2/close",
    );
  });

  it("reads only the narrow status endpoint, never the close workflow", async () => {
    const fetchMock = respondWith(draftStatus);
    renderShell();
    await screen.findByRole("link", { name: /Рабочий месяц/ });
    const urls = fetchMock.mock.calls.map(([url]: unknown[]) => String(url));
    expect(urls).toEqual([expect.stringContaining("/api/months/working-status")]);
  });

  it("is refreshed by month invalidation and by any saved mutation", async () => {
    const client = createQueryClient();
    const invalidate = vi.spyOn(client, "invalidateQueries");
    await client
      .getMutationCache()
      .build(client, { mutationFn: async () => "saved" })
      .execute(undefined);
    expect(invalidate).toHaveBeenCalledWith({ queryKey: queryKeys.monthWorkingStatus });
    expect(queryKeys.monthWorkingStatus.slice(0, 1)).toEqual([...queryKeys.months]);
  });
});

it.each([
  "/v2/close?month=8",
  "/v2/close?month=7&month=8",
  "/v2/close?month=0",
  "/v2/data/months/8",
  "/v2/reports/8",
  "/v2/reports",
  "/v2/data/months",
])("does not mark the working month as the current page at %s", async (path) => {
  respondWith(draftStatus);
  renderShell(path);
  expect(await screen.findByRole("link", { name: /Рабочий месяц/ })).not.toHaveAttribute(
    "aria-current",
  );
});
it.each([
  ["/v2", "Обзор"],
  ["/v2/capital", "Портфель"],
  ["/v2/returns", "Доходность"],
  ["/v2/returns/account", "Доходность по месяцам"],
  ["/v2/data/files", "Экспорт и копии"],
  ["/v2/income/goals", "Цели"],
])("names the browser tab for %s", (path, title) => {
  renderShell(path);
  expect(document.title).toBe(`${title} — Finance`);
});

it.each([
  ["/", "Обзор"],
  ["/v2/capital/allocation?month=12", "Портфель"],
  ["/v2/returns/account?scope=account%3A7", "Портфель"],
  ["/v2/returns/instrument/RU000A000001", "Портфель"],
  ["/v2/data/payouts?month=12", "Доходы"],
  ["/v2/income/tax-iis", "Доходы"],
  ["/v2/spending/import?month=2031-04", "Расходы"],
  ["/v2/data/files?month=12#copies", "Настройки"],
])("keeps one of five primary sections active at %s", (path, title) => {
  renderShell(path);
  const menu = within(screen.getByRole("navigation", { name: "Основная навигация" }));
  expect(menu.getAllByRole("link").map((link) => link.textContent)).toEqual([
    "Обзор",
    "Портфель",
    "Доходы",
    "Расходы",
    "Настройки",
  ]);
  expect(menu.getByRole("link", { current: "page" })).toHaveTextContent(title);
  expect(screen.getByRole("link", { name: "Все месяцы →" })).toHaveAttribute("href", "/v2/reports");
});

it("retains the current account, dates and fragment in the Portfolio tab", () => {
  const path =
    "/v2/returns/account?scope=account%3A7&start=2031-01-31&end=2031-02-28#returns-instruments";
  renderShell(path);
  const tabs = within(screen.getByRole("navigation", { name: "Разделы портфеля" }));
  expect(tabs.getByRole("link", { name: "Доходность", current: "page" })).toHaveAttribute(
    "href",
    path,
  );
  expect(tabs.getByRole("link", { name: "Состав" })).toHaveAttribute("href", "/v2/capital");
});
