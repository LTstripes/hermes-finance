import { afterEach, describe, expect, it, vi } from "vitest";
import { prepareBrokerMoney } from "./brokerMoney";
import { ApiClientError, apiRequest, formatApiError } from "./client";
import { cloneMonth, createMonth, deleteMonth, listMonths } from "./months";

describe("apiRequest", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });
  it("returns JSON on success", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        text: async () => JSON.stringify({ status: "ok", version: "0.1.0" }),
      }),
    );

    const data = await apiRequest<{ status: string; version: string }>("/api/health");
    expect(data).toEqual({ status: "ok", version: "0.1.0" });
  });

  it("parses D08 error body into ApiClientError", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: false,
        status: 409,
        text: async () =>
          JSON.stringify({
            error: {
              code: "conflict",
              message: "reporting month already exists",
              details: [],
            },
          }),
      }),
    );

    await expect(apiRequest("/api/months")).rejects.toMatchObject({
      name: "ApiClientError",
      status: 409,
      code: "conflict",
      message: "reporting month already exists",
    });
  });

  it("returns undefined on 204", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: true,
        status: 204,
        text: async () => "",
      }),
    );

    await expect(apiRequest<void>("/api/months/1", { method: "DELETE" })).resolves.toBeUndefined();
  });

  it("maps network failures", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));

    await expect(apiRequest("/api/months")).rejects.toMatchObject({
      code: "network_error",
      status: 0,
    });
  });
});

describe("months API helpers", () => {
  it("prepares broker money through the typed multipart endpoint", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      text: async () =>
        JSON.stringify({
          contract_version: "broker_money_preparation_v1",
          intent: {
            contract_version: "broker_money_v2",
            base_request_id: "synthetic-base",
            reporting_month_id: 1,
            account_id: 2,
            money_decisions: [],
          },
          rows: [],
          preview: { can_apply: true },
          can_apply: true,
        }),
    });
    vi.stubGlobal("fetch", fetchMock);
    const file = new File(["synthetic XML"], "synthetic.xml", { type: "application/xml" });
    const intent = {
      contract_version: "broker_money_v2" as const,
      base_request_id: "synthetic-base",
      reporting_month_id: 1,
      account_id: 2,
      money_decisions: [],
    };

    const result = await prepareBrokerMoney(file, intent);
    const [path, init] = fetchMock.mock.calls[0];
    expect(path).toBe("/api/broker-months/money-prepare");
    expect(init.method).toBe("POST");
    expect(init.body).toBeInstanceOf(FormData);
    expect((init.body as FormData).get("intent")).toBe(JSON.stringify(intent));
    expect((init.body as FormData).get("file")).toBeInstanceOf(File);
    expect(result.contract_version).toBe("broker_money_preparation_v1");
  });

  it("listMonths GETs /api/months", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      text: async () =>
        JSON.stringify([
          {
            id: 1,
            year: 2026,
            month: 7,
            status: "draft",
            snapshot_date: "2026-07-31",
            source: "manual",
          },
        ]),
    });
    vi.stubGlobal("fetch", fetchMock);

    const months = await listMonths();
    expect(months).toHaveLength(1);
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/months",
      expect.objectContaining({ method: "GET" }),
    );
  });

  it("createMonth POSTs JSON body", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 201,
      text: async () =>
        JSON.stringify({
          id: 2,
          year: 2026,
          month: 8,
          status: "draft",
          snapshot_date: "2026-08-31",
          source: "manual",
        }),
    });
    vi.stubGlobal("fetch", fetchMock);

    await createMonth({ year: 2026, month: 8, snapshot_date: "2026-08-31" });
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/months",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ year: 2026, month: 8, snapshot_date: "2026-08-31" }),
      }),
    );
  });

  it("deleteMonth issues DELETE", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 204,
      text: async () => "",
    });
    vi.stubGlobal("fetch", fetchMock);

    await deleteMonth(9);
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/months/9",
      expect.objectContaining({ method: "DELETE" }),
    );
  });

  it("cloneMonth POSTs to /api/months/:id/clone", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 201,
      text: async () =>
        JSON.stringify({
          id: 4,
          year: 2026,
          month: 8,
          status: "draft",
          snapshot_date: "2026-08-31",
          source: "manual",
        }),
    });
    vi.stubGlobal("fetch", fetchMock);

    await cloneMonth(2, { year: 2026, month: 8, snapshot_date: "2026-08-31" });
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/months/2/clone",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ year: 2026, month: 8, snapshot_date: "2026-08-31" }),
      }),
    );
  });
});

describe("formatApiError", () => {
  it("localizes validation details", () => {
    const err = new ApiClientError(422, {
      code: "unprocessable",
      message: "Request validation failed",
      details: [{ field: "month", message: "Input should be less than or equal to 12" }],
    });
    expect(formatApiError(err)).toBe(
      "Проверь введённые данные. (Месяц: Значение должно быть не больше 12)",
    );
  });

  it("localizes a missing T-Invest payout mapping without a generic validation phrase", () => {
    const err = new ApiClientError(422, {
      code: "payout_mapping_required",
      message: "instrument has no accepted payout provider mapping",
      details: [],
    });
    const message = formatApiError(err);
    expect(message).toContain("принятого источника T-Invest");
    expect(message).toContain("сопоставление");
    expect(message).not.toBe("Проверь введённые данные.");
    expect(message).not.toContain("instrument has no accepted");
    expect(message).not.toContain("payout_mapping_required");
  });

  it("localizes salary-tax incomplete history and keeps actionable months", () => {
    const err = new ApiClientError(422, {
      code: "salary_tax_history_incomplete",
      message:
        "salary tax history is incomplete before 2026-08: missing known month(s): 2026-01, 2026-02, 2026-07",
      details: [],
    });

    const message = formatApiError(err);
    expect(message).toContain("Не хватает истории для расчёта НДФЛ");
    expect(message).toContain("январь 2026");
    expect(message).toContain("февраль 2026");
    expect(message).toContain("июль 2026");
    expect(message).not.toContain("salary_tax_history_incomplete");
  });

  it("localizes network errors without leaking browser text", () => {
    const err = new ApiClientError(0, {
      code: "network_error",
      message: "Failed to fetch",
      details: [],
    });
    expect(formatApiError(err)).toBe(
      "Не удалось подключиться к локальному приложению. Проверь, что приложение запущено.",
    );
  });

  it("localizes preview_changed without exposing the old fingerprint", () => {
    const err = new ApiClientError(409, {
      code: "preview_changed",
      message: "quote changed since preview; request a new preview",
      details: [],
    });
    expect(formatApiError(err)).toBe(
      "Котировка изменилась после предпросмотра. Обнови предпросмотр и выбери строки заново.",
    );
    expect(formatApiError(err)).not.toContain("fingerprint");
    expect(formatApiError(err)).not.toContain("quote changed since preview");
  });

  it("localizes linked-pair eligibility, conflict, closed-month, and unavailable states", () => {
    expect(
      formatApiError(
        new ApiClientError(409, {
          code: "conflict",
          message: "closed reporting month must be reopened before editing",
          details: [],
        }),
      ),
    ).toBe("Закрытый месяц нельзя менять. Сначала открой его.");
    expect(
      formatApiError(
        new ApiClientError(422, {
          code: "unprocessable",
          message: "only credit_card debts can be linked",
          details: [],
        }),
      ),
    ).toBe("Связать можно только долг типа «Кредитная карта».");
    expect(
      formatApiError(
        new ApiClientError(409, {
          code: "conflict",
          message: "account is already linked to another debt in this reporting month",
          details: [],
        }),
      ),
    ).toContain("Этот счёт уже связан с другим долгом");
    expect(
      formatApiError(
        new ApiClientError(422, {
          code: "unprocessable",
          message: "linked account must be cash, deposit, or savings",
          details: [],
        }),
      ),
    ).toContain("Выбери счёт типа");
    expect(
      formatApiError(
        new ApiClientError(422, {
          code: "unprocessable",
          message: "linked account has no included cash or deposit fact for reporting month",
          details: [],
        }),
      ),
    ).toContain("не хватает факта счёта");
  });
});
