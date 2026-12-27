import { QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";

import { savedSeries, selectComparison, storeSeries } from "../api/benchmark";
import type { BackupMetadata } from "../api/types";
import { createQueryClient, queryKeys } from "../queryClient";
import { uiV2Months } from "../test/uiV2Fixtures";
import UiV2DataFilesPage from "./UiV2DataFilesPage";

const NativeURL = URL;

const backups: BackupMetadata[] = [
  {
    id: "finance_backup_20320801T123456789000Z",
    name: "finance_backup_20320801T123456789000Z.sqlite3",
    created_at: "2032-08-01T12:34:56.789000Z",
    size_bytes: 4096,
    source_database: { name: "synthetic-finance.db", size_bytes: 8192 },
  },
];

const preRestoreBackup: BackupMetadata = {
  id: "finance_backup_20320802T123456789000Z",
  name: "finance_backup_20320802T123456789000Z.sqlite3",
  created_at: "2032-08-02T12:34:56.789000Z",
  size_bytes: 8192,
  source_database: { name: "synthetic-finance.db", size_bytes: 12288 },
};

function jsonResponse(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function unreadableBodyResponse(): Response {
  return {
    ok: true,
    status: 200,
    text: vi.fn().mockRejectedValue(new TypeError("Response body unavailable")),
  } as unknown as Response;
}

function downloadResponse(filename: string): Response {
  return new Response("synthetic export\n", {
    status: 200,
    headers: {
      "Content-Disposition": `attachment; filename="${filename}"`,
      "Content-Type": "application/octet-stream",
    },
  });
}

function setup({
  months = uiV2Months,
  listedBackups = backups,
  pendingBackup,
  restoreStatus = 200,
  restoreStatuses,
  restoreErrorCode = "unprocessable",
  restoreNetworkError = false,
  restoreBodyReadError = false,
  restorePayload,
  comparisonPost,
  path = "/v2/data/files",
}: {
  months?: typeof uiV2Months;
  listedBackups?: BackupMetadata[];
  pendingBackup?: Promise<Response>;
  restoreStatus?: number;
  restoreStatuses?: number[];
  restoreErrorCode?: string;
  restoreNetworkError?: boolean;
  restoreBodyReadError?: boolean;
  restorePayload?: unknown;
  comparisonPost?: () => Response;
  path?: string;
} = {}) {
  const client = createQueryClient();
  const calls: Array<{ method: string; path: string; body?: string }> = [];
  const restoreResponse = {
    restored_backup: listedBackups[0] ?? backups[0],
    pre_restore_backup: preRestoreBackup,
  };
  let restoreAttempt = 0;
  const fetchMock = vi.fn(async (input: RequestInfo | URL, options?: RequestInit) => {
    const url = new NativeURL(String(input), "http://localhost");
    const method = options?.method ?? "GET";
    const body = typeof options?.body === "string" ? options.body : undefined;
    calls.push({ method, path: url.pathname, body });

    if (method === "GET" && url.pathname === "/api/months") return jsonResponse(months);
    if (method === "GET" && url.pathname === "/api/export/ai-spending-review/period")
      return jsonResponse({ first: "2031-01", last: "2031-08", months: 7 });
    if (method === "GET" && url.pathname === "/api/backups") {
      return jsonResponse(listedBackups);
    }
    if (method === "GET" && url.pathname === "/api/owner-reference/bonds")
      return jsonResponse({ records: [] });
    if (method === "POST" && url.pathname === "/api/backups") {
      return pendingBackup ?? jsonResponse(preRestoreBackup, 201);
    }
    if (method === "POST" && /^\/api\/backups\/[^/]+\/restore$/.test(url.pathname)) {
      const currentRestoreStatus = restoreStatuses?.[restoreAttempt] ?? restoreStatus;
      restoreAttempt += 1;
      if (restoreNetworkError) {
        throw new TypeError("Failed to fetch");
      }
      if (currentRestoreStatus !== 200) {
        return jsonResponse(
          { error: { code: restoreErrorCode, message: "Backup is corrupt", details: [] } },
          currentRestoreStatus,
        );
      }
      if (restoreBodyReadError) {
        return unreadableBodyResponse();
      }
      return jsonResponse(restorePayload ?? restoreResponse);
    }
    if (method === "POST" && /\/export\/(markdown|json)$/.test(url.pathname)) {
      const suffix = url.pathname.endsWith("/json") ? "json" : "md";
      return downloadResponse(
        `${suffix === "md" ? "finance_report" : "finance_data"}_2031-08.${suffix}`,
      );
    }
    if (method === "POST" && url.pathname === "/api/export/ai-financial-review/json")
      return (
        comparisonPost?.() ??
        jsonResponse(
          { error: { code: "conflict", message: "benchmark_changed", details: [] } },
          409,
        )
      );
    if (method === "GET" && url.pathname === "/api/export/ai-reviews/zip") {
      return downloadResponse("hermes-pair.zip");
    }
    if (method === "GET" && url.pathname === "/api/export/ai-financial-review/json") {
      return downloadResponse("hermes-ai-financial-review.json");
    }
    if (method === "POST" && /\/api\/export\/ai-analysis-bundle(\/markdown)?$/.test(url.pathname)) {
      return downloadResponse(
        `hermes-ai-analysis-bundle.${url.pathname.endsWith("/markdown") ? "md" : "json"}`,
      );
    }
    throw new Error(`Unexpected request: ${method} ${url.pathname}`);
  });
  vi.stubGlobal("fetch", fetchMock);

  function mount() {
    return render(
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[path]}>
          <Routes>
            <Route path="v2/data/files" element={<UiV2DataFilesPage />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
  }

  return { calls, client, fetchMock, mount };
}

afterEach(() => {
  cleanup();
  localStorage.removeItem("hermes.bonds.ratingCheckDrop");
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

async function openRestore(user: ReturnType<typeof userEvent.setup>, name: string) {
  await user.click(await screen.findByRole("button", { name: `Действия с копией ${name}` }));
  await user.click(screen.getByRole("menuitem", { name: `Восстановить резервную копию ${name}` }));
}

describe("UI v2 Data files", () => {
  it.each([
    ["Скачать пакет анализа (JSON)", "/api/export/ai-analysis-bundle", "json"],
    ["Скачать Markdown-компаньон", "/api/export/ai-analysis-bundle/markdown", "md"],
  ])("downloads technical bundle with POST: %s", async (label, path, extension) => {
    const user = userEvent.setup();
    const anchorClick = vi
      .spyOn(HTMLAnchorElement.prototype, "click")
      .mockImplementation(() => undefined);
    vi.stubGlobal("URL", {
      ...NativeURL,
      createObjectURL: vi.fn(() => "blob:bundle"),
      revokeObjectURL: vi.fn(),
    });
    const { calls, mount } = setup();
    mount();
    await user.click(await screen.findByText("Технические выгрузки"));
    await user.click(screen.getByRole("button", { name: label }));
    await waitFor(() => expect(anchorClick).toHaveBeenCalledTimes(1));
    expect(calls.filter((call) => call.path.includes("ai-analysis-bundle"))).toEqual([
      { method: "POST", path, body: undefined },
    ]);
    expect(anchorClick.mock.instances[0]).toHaveAttribute(
      "download",
      `hermes-ai-analysis-bundle.${extension}`,
    );
  });

  it("keeps the technical bundle available without a standalone portfolio package", async () => {
    const user = userEvent.setup();
    const { mount } = setup();
    mount();
    await user.click(await screen.findByText("Технические выгрузки"));
    expect(screen.getByRole("button", { name: "Скачать пакет анализа (JSON)" })).toBeVisible();
    expect(
      screen.queryByRole("button", { name: "Подготовить пакет для анализа" }),
    ).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Профиль пакета")).not.toBeInTheDocument();
  });

  it("keeps read-only exports and mutating backups in separate surfaces", async () => {
    const { calls, mount } = setup();
    mount();

    expect(await screen.findByRole("heading", { name: "Экспорт и копии" })).toBeInTheDocument();
    expect(screen.getByTestId("files-exports")).toBeInTheDocument();
    expect(await screen.findByText(/Отчёты заканчиваются в разные месяцы/)).toHaveTextContent(
      "Январь 2031 — Август 2031 · 7 мес.",
    );
    expect(screen.getByText(/последний закрытый месяц/)).toHaveTextContent("31.07.2031");
    expect(screen.getByTestId("files-backups")).toBeInTheDocument();
    expect(
      within(screen.getByTestId("data-files-page")).queryByText("Только чтение"),
    ).not.toBeInTheDocument();
    expect(screen.queryByText("Изменяет данные")).not.toBeInTheDocument();
    expect(screen.queryByText("Необратимо")).not.toBeInTheDocument();
    expect(await screen.findByLabelText("Месяц отчёта")).toHaveValue("91");
    expect(screen.getByText("Технические выгрузки").closest("details")).not.toHaveAttribute("open");
    expect(calls.map(({ method, path }) => `${method} ${path}`)).toEqual(
      expect.arrayContaining(["GET /api/months", "GET /api/backups"]),
    );
    expect(calls.some(({ method }) => method === "POST")).toBe(false);
  });

  it("leads with an empty backup warning and one create action", async () => {
    const { mount } = setup({ listedBackups: [] });
    mount();
    const empty = await screen.findByTestId("files-no-backups");
    expect(empty).toHaveTextContent("Резервных копий пока нет");
    expect(screen.getByTestId("data-files-page").firstElementChild).toBe(
      screen.getByTestId("files-backups"),
    );
    expect(screen.getAllByRole("button", { name: "Создать копию" })).toHaveLength(1);
    expect(screen.queryByRole("menuitem")).not.toBeInTheDocument();
    expect(screen.getByTestId("files-backups")).not.toHaveTextContent(/восстановлен|необратимо/i);
  });

  it("keeps the newest backup visible and reveals older copies with their restore actions", async () => {
    const user = userEvent.setup();
    const { mount, calls } = setup({ listedBackups: [backups[0], preRestoreBackup] });
    mount();
    expect(await screen.findByText("8,2 КБ")).toBeVisible();
    expect(screen.getByText(preRestoreBackup.name)).toBeVisible();
    const history = screen.getByText("Предыдущие копии (1)");
    expect(history.closest("details")).not.toHaveAttribute("open");
    await user.click(history);
    expect(screen.getByText("4,1 КБ")).toBeVisible();
    await openRestore(user, backups[0].name);
    expect(screen.getByRole("alertdialog")).toHaveTextContent(backups[0].name);
    expect(calls.some(({ method }) => method === "POST")).toBe(false);
  });

  it("requires an explicit month when only drafts exist", async () => {
    const user = userEvent.setup();
    const { calls, mount } = setup({
      months: uiV2Months.filter((month) => month.status === "draft"),
    });
    mount();
    expect(await screen.findByLabelText("Месяц отчёта")).toHaveValue("");
    expect(screen.getByRole("button", { name: "Скачать Markdown" })).toBeDisabled();
    expect(calls.some((call) => call.method === "POST")).toBe(false);
    await user.selectOptions(screen.getByLabelText("Месяц отчёта"), "12");
    expect(screen.getByRole("button", { name: "Скачать Markdown" })).toBeEnabled();
  });

  it.each(["month=12", "month=999", "month=bad", "month=91&month=12"])(
    "preserves explicit month context: %s",
    async (query) => {
      const { mount } = setup({ path: `/v2/data/files?${query}` });
      mount();
      if (query === "month=12") {
        expect(await screen.findByLabelText("Месяц отчёта")).toHaveValue("12");
      } else {
        await screen.findByText(
          query === "month=999" ? "Месяц не найден" : "Некорректный параметр месяца",
        );
        expect(screen.queryByRole("button", { name: "Скачать Markdown" })).not.toBeInTheDocument();
      }
    },
  );

  it("cancels restore without a write and returns focus to its row menu", async () => {
    const user = userEvent.setup();
    const { calls, mount } = setup();
    mount();
    await openRestore(user, backups[0].name);
    const dialog = screen.getByRole("alertdialog");
    expect(dialog).toHaveTextContent(
      "Все изменения, внесённые после создания выбранной копии, будут потеряны",
    );
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: `Действия с копией ${backups[0].name}` }),
    ).toHaveFocus();
    expect(calls.some((call) => call.method === "POST")).toBe(false);
  });

  it("uses the existing month export contract and reports a local download", async () => {
    const user = userEvent.setup();
    const anchorClick = vi
      .spyOn(HTMLAnchorElement.prototype, "click")
      .mockImplementation(() => undefined);
    const createObjectURL = vi.fn(() => "blob:month-export");
    const revokeObjectURL = vi.fn();
    vi.stubGlobal("URL", { ...NativeURL, createObjectURL, revokeObjectURL });
    const { calls, mount } = setup();
    mount();

    await user.click(await screen.findByRole("button", { name: "Скачать Markdown" }));
    await waitFor(() => expect(anchorClick).toHaveBeenCalledTimes(1));
    expect(calls.at(-1)).toMatchObject({ method: "POST", path: "/api/months/91/export/markdown" });
    expect(await screen.findByRole("status")).toHaveTextContent(/скачан/i);
    expect(anchorClick.mock.instances[0]).toHaveAttribute("download", "finance_report_2031-08.md");
    expect(createObjectURL).toHaveBeenCalledTimes(1);
    expect(revokeObjectURL).toHaveBeenCalledWith("blob:month-export");
  });

  it.each(["server", "removed", "replaced"])(
    "rejects a stale comparison (%s) and keeps the ordinary AI download available",
    async (reason) => {
      const selection = {
        csv: "TEST",
        revision: "stale",
        account_id: 1,
        start: "2030-01-31",
        end: "2031-01-31",
      };
      storeSeries(selection.csv);
      selectComparison({ label: "Synthetic · TEST", selection });
      try {
        const user = userEvent.setup();
        const anchor = vi
          .spyOn(HTMLAnchorElement.prototype, "click")
          .mockImplementation(() => undefined);
        vi.stubGlobal("URL", {
          ...NativeURL,
          createObjectURL: vi.fn(() => "blob:review"),
          revokeObjectURL: vi.fn(),
        });
        const { calls, mount, fetchMock } = setup();
        const view = mount();
        expect(await screen.findByLabelText(/Включить сравнение с индексом/)).toBeChecked();
        await user.click(screen.getByLabelText("Включить историю покупок бумаг"));
        if (reason === "removed") {
          storeSeries("");
          fireEvent(window, new StorageEvent("storage"));
          expect(screen.queryByLabelText(/Включить сравнение с индексом/)).not.toBeInTheDocument();
          expect(await screen.findByText(/Ряд индекса изменился/)).toBeInTheDocument();
        } else if (reason === "replaced") {
          storeSeries("NEW"); // The storage event may still be queued when the user clicks.
        }
        await user.click(screen.getByRole("button", { name: "Выгрузить отчёт для AI" }));
        await waitFor(() => expect(anchor).toHaveBeenCalledTimes(1));
        if (reason !== "removed")
          expect(await screen.findByText(/Отчёт скачан без него/)).toBeInTheDocument();
        expect(screen.queryByLabelText(/Включить сравнение с индексом/)).not.toBeInTheDocument();
        expect(screen.getByLabelText("Включить историю покупок бумаг")).toBeChecked();
        await user.click(screen.getByRole("button", { name: "Выгрузить отчёт для AI" }));
        await waitFor(() => expect(anchor).toHaveBeenCalledTimes(2));
        const downloads = calls.filter((c) => c.path.includes("ai-financial-review"));
        expect(downloads.map((c) => c.method)).toEqual(
          reason === "server" ? ["POST", "GET", "GET"] : ["GET", "GET"],
        );
        for (const [url] of fetchMock.mock.calls.filter(([url]) =>
          String(url).includes("ai-financial-review"),
        ))
          expect(String(url)).toContain("include_purchases=true");
        if (reason === "server") {
          expect(JSON.parse(downloads[0].body ?? "{}")).toEqual(selection);
          expect(savedSeries()).toBe(selection.csv);
          view.unmount();
          mount();
          expect(screen.queryByLabelText(/Включить сравнение с индексом/)).not.toBeInTheDocument();
        }
      } finally {
        selectComparison(null);
        storeSeries("");
      }
    },
  );

  it.each(["network", "maintenance", "newer"])(
    "keeps the valid comparison available for the next AI download (%s)",
    async (reason) => {
      const selection = {
        csv: "TEST",
        revision: "first",
        account_id: 1,
        start: "2030-01-31",
        end: "2031-01-31",
      };
      const latest = { ...selection, revision: "latest" };
      storeSeries(selection.csv);
      selectComparison({ label: "Synthetic", selection });
      try {
        const user = userEvent.setup();
        const anchor = vi
          .spyOn(HTMLAnchorElement.prototype, "click")
          .mockImplementation(() => undefined);
        vi.stubGlobal("URL", {
          ...NativeURL,
          createObjectURL: vi.fn(() => "blob:review"),
          revokeObjectURL: vi.fn(),
        });
        const comparisonPost = vi
          .fn(() => downloadResponse("review.json"))
          .mockImplementationOnce(() => {
            if (reason === "network") throw new Error("offline");
            if (reason === "newer") selectComparison({ label: "Recalculated", selection: latest });
            return jsonResponse(
              {
                error: {
                  code: "conflict",
                  message: reason === "newer" ? "benchmark_changed" : "database maintenance",
                  details: [],
                },
              },
              409,
            );
          });
        const { calls, mount } = setup({ comparisonPost });
        mount();
        const button = await screen.findByRole("button", { name: "Выгрузить отчёт для AI" });
        await user.click(button);
        await waitFor(() => expect(anchor).toHaveBeenCalledTimes(1));
        expect(screen.getByLabelText(/Включить сравнение с индексом/)).toBeChecked();
        await user.click(button);
        await waitFor(() => expect(anchor).toHaveBeenCalledTimes(2));
        const downloads = calls.filter((c) => c.path.includes("ai-financial-review"));
        expect(downloads.map((c) => c.method)).toEqual(["POST", "GET", "POST"]);
        expect(JSON.parse(downloads[2].body ?? "{}")).toEqual(
          reason === "newer" ? latest : selection,
        );
      } finally {
        selectComparison(null);
        storeSeries("");
      }
    },
  );

  it("downloads compact by default and includes purchases only on request", async () => {
    const user = userEvent.setup();
    const anchorClick = vi
      .spyOn(HTMLAnchorElement.prototype, "click")
      .mockImplementation(() => undefined);
    vi.stubGlobal("URL", {
      ...NativeURL,
      createObjectURL: vi.fn(() => "blob:ai-review"),
      revokeObjectURL: vi.fn(),
    });
    const { calls, fetchMock, mount } = setup();
    mount();
    await user.click(await screen.findByRole("button", { name: "Выгрузить отчёт для AI" }));
    await waitFor(() => expect(anchorClick).toHaveBeenCalledTimes(1));
    const request = fetchMock.mock.calls.find(([url]) =>
      String(url).includes("ai-financial-review"),
    );
    expect(request).toBeDefined();
    const url = new NativeURL(String(request?.[0]), "http://localhost");
    expect([...url.searchParams.entries()]).toEqual([]);

    await user.click(screen.getByRole("checkbox", { name: "Включить историю покупок бумаг" }));
    await user.click(screen.getByRole("button", { name: "Выгрузить отчёт для AI" }));
    await waitFor(() => expect(anchorClick).toHaveBeenCalledTimes(2));
    const detailed = fetchMock.mock.calls.find(([url]) =>
      String(url).includes("include_purchases=true"),
    );
    expect(detailed).toBeDefined();
    expect([...new NativeURL(String(detailed?.[0]), "http://localhost").searchParams]).toEqual([
      ["include_purchases", "true"],
    ]);
    expect(calls.some(({ method }) => method !== "GET")).toBe(false);
  });

  it("downloads distinct full and overview pairs without requiring purchase settings", async () => {
    const user = userEvent.setup();
    const anchor = vi
      .spyOn(HTMLAnchorElement.prototype, "click")
      .mockImplementation(() => undefined);
    vi.stubGlobal("URL", {
      ...NativeURL,
      createObjectURL: vi.fn(() => "blob:pair"),
      revokeObjectURL: vi.fn(),
    });
    const { fetchMock, mount } = setup({});
    mount();
    localStorage.setItem("hermes.bonds.ratingCheckDrop", "5");
    await user.click(await screen.findByRole("button", { name: "Полная пара" }));
    expect(screen.getByText(/доходность отдельных покупок бумаг/)).toBeVisible();
    expect(screen.getByText(/комиссии по каждой покупке бумаги/)).toBeVisible();
    expect(await screen.findByText(/hermes-pair.zip/)).toBeInTheDocument();
    expect(anchor).toHaveBeenCalledTimes(1);
    expect(anchor.mock.instances[0]).toHaveAttribute("download", "hermes-pair.zip");
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/export/ai-reviews/zip?include_purchases=true&drop_threshold_percent=5",
      expect.objectContaining({ method: "GET" }),
    );
    await user.click(screen.getByLabelText(/Включить историю покупок бумаг/));
    await user.click(screen.getByLabelText(/Подробный справочник/));
    localStorage.setItem("hermes.bonds.ratingCheckDrop", "10");
    await user.click(screen.getByRole("button", { name: "Краткая пара" }));
    expect(await screen.findByText(/hermes-pair.zip/)).toBeInTheDocument();
    expect(anchor).toHaveBeenCalledTimes(2);
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/export/ai-reviews/zip?overview=true&drop_threshold_percent=10",
      expect.objectContaining({ method: "GET" }),
    );
    localStorage.setItem("hermes.bonds.ratingCheckDrop", "");
    await user.click(screen.getByRole("button", { name: "Выгрузить отчёт для AI" }));
    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining("drop_threshold_percent=off"),
      expect.objectContaining({ method: "GET" }),
    );
  });

  it("downloads all spending independently of the selected month and both financial review options", async () => {
    const user = userEvent.setup();
    const anchor = vi
      .spyOn(HTMLAnchorElement.prototype, "click")
      .mockImplementation(() => undefined);
    vi.stubGlobal("URL", {
      ...NativeURL,
      createObjectURL: vi.fn(() => "blob:spending"),
      revokeObjectURL: vi.fn(),
    });
    const selection = {
      csv: "TEST",
      revision: "first",
      account_id: 1,
      start: "2030-01-31",
      end: "2031-01-31",
    };
    storeSeries(selection.csv);
    selectComparison({ label: "Synthetic", selection });
    try {
      const { fetchMock, mount } = setup({ path: "/v2/data/files?month=12" });
      mount();
      const review = within(await screen.findByRole("region", { name: "Финансовый обзор" }));
      const spending = within(screen.getByRole("region", { name: "Расходы за все годы" }));
      await user.click(review.getByLabelText("Включить историю покупок бумаг"));
      expect(review.getByLabelText(/Включить сравнение с индексом/)).toBeChecked();
      expect(spending.queryByRole("checkbox")).not.toBeInTheDocument();
      const filename = "synthetic-spending.json";
      let resolveDownload!: (response: Response) => void;
      fetchMock.mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveDownload = resolve;
          }),
      );
      await user.click(spending.getByRole("button", { name: "Скачать расходы (JSON)" }));
      expect(fetchMock).toHaveBeenLastCalledWith(
        "/api/export/ai-spending-review/json",
        expect.objectContaining({ method: "GET", body: undefined }),
      );
      expect(spending.getByRole("button", { name: "Готовим расходы…" })).toBeDisabled();
      expect(review.getByRole("button")).toBeDisabled();
      await user.click(
        screen.getByRole("button", { name: `Действия с копией ${backups[0].name}` }),
      );
      expect(screen.getByRole("menuitem", { name: /Восстановить резервную копию/ })).toBeDisabled();
      resolveDownload(downloadResponse(filename));
      expect(await spending.findByRole("status")).toHaveTextContent(filename);
      expect(anchor).toHaveBeenCalledTimes(1);
      expect(anchor.mock.instances[0]).toHaveAttribute("download", filename);
      expect(review.getByRole("button")).toBeEnabled();
      expect(review.getByLabelText("Включить историю покупок бумаг")).toBeChecked();
      expect(review.getByLabelText(/Включить сравнение с индексом/)).toBeChecked();
    } finally {
      selectComparison(null);
      storeSeries("");
    }
  });

  it("distinguishes missing spending from a failed request even without reporting months", async () => {
    const user = userEvent.setup();
    const { fetchMock, mount } = setup({ months: [] });
    mount();
    await screen.findByTestId("files-no-months");
    const spending = within(screen.getByRole("region", { name: "Расходы за все годы" }));
    const button = spending.getByRole("button", { name: "Скачать расходы (JSON)" });
    fetchMock.mockResolvedValueOnce(
      jsonResponse(
        { error: { code: "not_found", message: "no_spending_history", details: [] } },
        404,
      ),
    );
    await user.click(button);
    expect(await spending.findByRole("status")).toHaveTextContent(
      /Загрузи файл в разделе «Расходы»/,
    );
    fetchMock.mockResolvedValueOnce(
      jsonResponse({ error: { code: "not_found", message: "Not Found", details: [] } }, 404),
    );
    await user.click(button);
    expect(await spending.findByRole("alert")).toHaveTextContent(/Не удалось скачать расходы/);
    expect(spending.queryByRole("status")).not.toBeInTheDocument();
    expect(button).toBeEnabled();
    await openRestore(user, backups[0].name);
    expect(button).toBeDisabled();
    await user.click(
      within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Восстановить" }),
    );
    await screen.findByTestId("pre-restore-evidence");
    expect(spending.queryByRole("alert")).not.toBeInTheDocument();
    expect(button).toBeEnabled();
  });

  it("keeps no-month state fail-closed while full-history export and backup creation remain separate", async () => {
    const { mount } = setup({ months: [], listedBackups: [] });
    mount();

    expect(await screen.findByTestId("files-no-months")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Выгрузить отчёт для AI" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Создать копию" })).toBeEnabled();
    expect(screen.queryByRole("button", { name: "Скачать Markdown" })).not.toBeInTheDocument();
  });

  it("creates a backup and shows it in the local list", async () => {
    const user = userEvent.setup();
    const { calls, mount } = setup({ listedBackups: [] });
    mount();

    const createButton = await screen.findByRole("button", { name: "Создать копию" });
    await user.click(createButton);
    expect(await screen.findByRole("status")).toHaveTextContent(/создана/i);
    expect(screen.getByText(preRestoreBackup.name)).toBeInTheDocument();
    expect(calls.at(-1)).toMatchObject({ method: "POST", path: "/api/backups" });
  });

  it("requires exact target confirmation and preserves backend pre-restore evidence", async () => {
    const user = userEvent.setup();
    const { calls, mount } = setup();
    mount();

    const target = backups[0];
    await openRestore(user, target.name);
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).toHaveTextContent(`Выбрана копия: ${target.name}`);
    expect(calls.filter(({ method }) => method === "POST")).toHaveLength(0);

    await user.click(within(dialog).getByRole("button", { name: "Восстановить" }));
    expect(await screen.findByTestId("pre-restore-evidence")).toHaveTextContent(
      preRestoreBackup.name,
    );
    expect(screen.getByRole("status")).toHaveTextContent(/восстановлена/i);
    expect(calls).toContainEqual({
      method: "POST",
      path: `/api/backups/${target.id}/restore`,
      body: JSON.stringify({ confirm: true }),
    });
  });

  it("contains Tab and Shift+Tab inside the restore confirmation", async () => {
    const user = userEvent.setup();
    const { mount } = setup();
    mount();

    const target = backups[0];
    await openRestore(user, target.name);
    const dialog = await screen.findByRole("alertdialog");
    const cancel = within(dialog).getByRole("button", { name: "Отмена" });
    const confirm = within(dialog).getByRole("button", { name: "Восстановить" });
    const createButton = screen.getByRole("button", { name: "Создать копию" });

    expect(document.activeElement).toBe(cancel);
    await user.tab();
    expect(document.activeElement).toBe(confirm);
    await user.tab();
    expect(document.activeElement).toBe(cancel);
    await user.tab({ shift: true });
    expect(document.activeElement).toBe(confirm);
    await user.tab({ shift: true });
    expect(document.activeElement).toBe(cancel);
    expect(document.activeElement).not.toBe(createButton);
  });

  it("invalidates cached financial reads and refetches active reads after a successful restore", async () => {
    const user = userEvent.setup();
    const { calls, client, mount } = setup();
    client.setQueryData(queryKeys.accounts, { source: "pre-restore" });
    mount();

    await openRestore(user, backups[0].name);
    const dialog = await screen.findByRole("alertdialog");
    await user.click(within(dialog).getByRole("button", { name: "Восстановить" }));

    expect(await screen.findByRole("status")).toHaveTextContent(/восстановлена/i);
    await waitFor(() => {
      expect(
        calls.filter(({ method, path }) => method === "GET" && path === "/api/months"),
      ).toHaveLength(2);
    });
    expect(client.getQueryState(queryKeys.accounts)?.isInvalidated).toBe(true);
    expect(client.getQueryState(queryKeys.months)?.isInvalidated).toBe(false);
  });

  it("shows restore failure without claiming success", async () => {
    const user = userEvent.setup();
    const { calls, client, mount } = setup({ restoreStatus: 422 });
    client.setQueryData(queryKeys.accounts, { source: "current" });
    mount();

    await openRestore(user, backups[0].name);
    const dialog = await screen.findByRole("alertdialog");
    await user.click(within(dialog).getByRole("button", { name: "Восстановить" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(/восстановление не выполнено/i);
    expect(
      calls.filter(({ method, path }) => method === "GET" && path === "/api/months"),
    ).toHaveLength(1);
    expect(client.getQueryState(queryKeys.accounts)?.isInvalidated).toBe(false);
    expect(client.getQueryState(queryKeys.months)?.isInvalidated).toBe(false);
    expect(screen.queryByTestId("pre-restore-evidence")).not.toBeInTheDocument();
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it("treats a restore transport failure as unknown and refreshes reads without retrying", async () => {
    const user = userEvent.setup();
    const { calls, client, mount } = setup({ restoreNetworkError: true });
    client.setQueryData(queryKeys.accounts, { source: "current" });
    mount();

    await openRestore(user, backups[0].name);
    const dialog = await screen.findByRole("alertdialog");
    await user.click(within(dialog).getByRole("button", { name: "Восстановить" }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/результат восстановления не подтверждён/i);
    expect(alert).not.toHaveTextContent(/восстановление не выполнено/i);
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
    expect(screen.queryByTestId("pre-restore-evidence")).not.toBeInTheDocument();
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(
      calls.filter(({ method, path }) => method === "POST" && path.endsWith("/restore")),
    ).toHaveLength(1);
    await waitFor(() => {
      expect(
        calls.filter(({ method, path }) => method === "GET" && path === "/api/months"),
      ).toHaveLength(2);
    });
    expect(client.getQueryState(queryKeys.accounts)?.isInvalidated).toBe(true);
  });

  it("treats the machine-readable ambiguous backend result as unknown even on HTTP 5xx", async () => {
    const user = userEvent.setup();
    const { calls, client, mount } = setup({
      restoreStatus: 500,
      restoreErrorCode: "restore_outcome_ambiguous",
    });
    client.setQueryData(queryKeys.accounts, { source: "current" });
    mount();

    await openRestore(user, backups[0].name);
    await user.click(
      within(await screen.findByRole("alertdialog")).getByRole("button", {
        name: "Восстановить",
      }),
    );

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/результат восстановления не подтверждён/i);
    expect(alert).not.toHaveTextContent(/восстановление не выполнено/i);
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
    expect(screen.queryByTestId("pre-restore-evidence")).not.toBeInTheDocument();
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(
      calls.filter(({ method, path }) => method === "POST" && path.endsWith("/restore")),
    ).toHaveLength(1);
    await waitFor(() => {
      expect(
        calls.filter(({ method, path }) => method === "GET" && path === "/api/months"),
      ).toHaveLength(2);
    });
    expect(client.getQueryState(queryKeys.accounts)?.isInvalidated).toBe(true);
  });

  it("treats a successful response body read failure as unknown and refreshes reads once", async () => {
    const user = userEvent.setup();
    const { calls, client, mount } = setup({ restoreBodyReadError: true });
    client.setQueryData(queryKeys.accounts, { source: "current" });
    mount();

    await openRestore(user, backups[0].name);
    await user.click(
      within(await screen.findByRole("alertdialog")).getByRole("button", {
        name: "Восстановить",
      }),
    );

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/результат восстановления не подтверждён/i);
    expect(alert).not.toHaveTextContent(/восстановление не выполнено/i);
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
    expect(screen.queryByTestId("pre-restore-evidence")).not.toBeInTheDocument();
    expect(
      calls.filter(({ method, path }) => method === "POST" && path.endsWith("/restore")),
    ).toHaveLength(1);
    await waitFor(() => {
      expect(
        calls.filter(({ method, path }) => method === "GET" && path === "/api/months"),
      ).toHaveLength(2);
    });
    expect(client.getQueryState(queryKeys.accounts)?.isInvalidated).toBe(true);
  });

  it("treats a successful response with a missing restore payload as unknown and refreshes reads", async () => {
    const user = userEvent.setup();
    const { calls, client, mount } = setup({ restorePayload: { restored_backup: backups[0] } });
    client.setQueryData(queryKeys.accounts, { source: "current" });
    mount();

    await openRestore(user, backups[0].name);
    await user.click(
      within(await screen.findByRole("alertdialog")).getByRole("button", {
        name: "Восстановить",
      }),
    );

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/результат восстановления не подтверждён/i);
    expect(alert).not.toHaveTextContent(/восстановление не выполнено/i);
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
    expect(screen.queryByTestId("pre-restore-evidence")).not.toBeInTheDocument();
    expect(
      calls.filter(({ method, path }) => method === "POST" && path.endsWith("/restore")),
    ).toHaveLength(1);
    await waitFor(() => {
      expect(
        calls.filter(({ method, path }) => method === "GET" && path === "/api/months"),
      ).toHaveLength(2);
    });
    expect(client.getQueryState(queryKeys.accounts)?.isInvalidated).toBe(true);
  });

  it("clears prior pre-restore evidence before a later failed restore attempt", async () => {
    const user = userEvent.setup();
    const secondTarget: BackupMetadata = {
      ...backups[0],
      id: "finance_backup_20320803T123456789000Z",
      name: "finance_backup_20320803T123456789000Z.sqlite3",
    };
    const { mount } = setup({
      listedBackups: [backups[0], secondTarget],
      restoreStatuses: [200, 422],
    });
    mount();

    await openRestore(user, backups[0].name);
    await user.click(
      within(await screen.findByRole("alertdialog")).getByRole("button", {
        name: "Восстановить",
      }),
    );
    expect(await screen.findByTestId("pre-restore-evidence")).toHaveTextContent(
      preRestoreBackup.name,
    );

    await user.click(screen.getByText(/Предыдущие копии/));
    await openRestore(user, secondTarget.name);
    await user.click(
      within(await screen.findByRole("alertdialog")).getByRole("button", {
        name: "Восстановить",
      }),
    );

    expect(await screen.findByRole("alert")).toHaveTextContent(/восстановление не выполнено/i);
    expect(screen.queryByTestId("pre-restore-evidence")).not.toBeInTheDocument();
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it("guards restore from starting while backup creation is in flight", async () => {
    const user = userEvent.setup();
    let resolveCreate!: (response: Response) => void;
    const pendingCreate = new Promise<Response>((resolve) => {
      resolveCreate = resolve;
    });
    const { fetchMock, mount } = setup({ pendingBackup: pendingCreate });
    mount();
    const createButton = await screen.findByRole("button", { name: "Создать копию" });
    await user.click(createButton);

    await user.click(screen.getByRole("button", { name: `Действия с копией ${backups[0].name}` }));
    const restoreItem = screen.getByRole("menuitem", {
      name: `Восстановить резервную копию ${backups[0].name}`,
    });
    expect(restoreItem).toBeDisabled();
    fireEvent.click(restoreItem);
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    expect(
      fetchMock.mock.calls.filter(
        ([input, options]) =>
          options?.method === "POST" && String(input).endsWith(`/backups/${backups[0].id}/restore`),
      ),
    ).toHaveLength(0);

    resolveCreate(jsonResponse(preRestoreBackup, 201));
    expect(await screen.findByRole("status")).toHaveTextContent(/создана/i);
  });

  it("guards backup creation from starting while restore is in flight", async () => {
    const user = userEvent.setup();
    let resolveRestore!: (response: Response) => void;
    const pendingRestore = new Promise<Response>((resolve) => {
      resolveRestore = resolve;
    });
    const { fetchMock, mount } = setup();
    mount();

    fetchMock.mockImplementationOnce(() => pendingRestore);
    await openRestore(user, backups[0].name);
    await user.click(
      within(await screen.findByRole("alertdialog")).getByRole("button", {
        name: "Восстановить",
      }),
    );
    expect(await screen.findByRole("button", { name: "…" })).toBeDisabled();

    fireEvent.click(screen.getByRole("button", { name: "Создать копию" }));
    expect(
      fetchMock.mock.calls.filter(
        ([input, options]) => options?.method === "POST" && String(input) === "/api/backups",
      ),
    ).toHaveLength(0);

    resolveRestore(
      jsonResponse({ restored_backup: backups[0], pre_restore_backup: preRestoreBackup }),
    );
    expect(await screen.findByRole("status")).toHaveTextContent(/восстановлена/i);
  });
});
