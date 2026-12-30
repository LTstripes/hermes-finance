import { QueryClient } from "@tanstack/react-query";
import { afterEach, expect, it, vi } from "vitest";
import { investmentResultsFixture } from "../test/investmentResultsFixture";
import { holdingsQuery } from "../ui-v2/returns/holdings";
import { investmentResultsQuery, monthlyResultsQuery } from "./investmentResults";

const monthly = [investmentResultsFixture({ reportingMonthId: 10, months: [1], view: "summary" })];
const reports = [{ id: 10, snapshot_date: monthly[0].snapshot_date }];
const chart = monthlyResultsQuery(reports, { reportingMonthId: 11 });
const holdings = { contract_version: "investment_holdings_v1", instruments: [] };
const bars = [monthly[0].windows[0]];
const base = "/api/returns/investment-results";
const path = base + "/monthly?reporting_month_id=10";
afterEach(() => vi.unstubAllGlobals());

it("shares a direct chart with the matching 1+12 detail and validates both reports independently", async () => {
  const direct = monthlyResultsQuery(reports, { reportingMonthId: 11, months: [12] });
  const detail = investmentResultsQuery({ reportingMonthId: 11 });
  for (const id of [10, 11]) {
    const client = new QueryClient();
    const fixture = investmentResultsFixture({ reportingMonthId: id });
    const fetcher = vi.fn(async () => Response.json({ monthly, detail: fixture }));
    vi.stubGlobal("fetch", fetcher);
    const [a, b] = await Promise.allSettled([client.fetchQuery(direct), client.fetchQuery(detail)]);
    expect(a).toEqual({ status: "fulfilled", value: bars });
    expect(b.status).toBe(id === 11 ? "fulfilled" : "rejected");
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(fetcher).toHaveBeenCalledWith(path + "&detail_month_id=11", expect.anything());
    client.clear();
  }
});

it("does not batch another report's detail, a summary or a different period", async () => {
  const direct = monthlyResultsQuery(reports, { reportingMonthId: 11, months: [12] });
  for (const selection of [
    { reportingMonthId: 10 },
    { reportingMonthId: 11, view: "summary" },
    { reportingMonthId: 11, months: [3] },
  ] as const) {
    const client = new QueryClient();
    const fetcher = vi.fn(async (url: string) =>
      Response.json(url === path ? monthly : investmentResultsFixture(selection)),
    );
    vi.stubGlobal("fetch", fetcher);
    await Promise.all([
      client.fetchQuery(investmentResultsQuery(selection)),
      client.fetchQuery(direct),
    ]);
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(fetcher.mock.calls.map(([url]) => url)).toContain(path);
    client.clear();
  }
});

it.each([true, false])(
  "pairs only simultaneous reads in one client, chart first %s",
  async (first) => {
    const client = new QueryClient();
    const fetcher = vi.fn(async () => Response.json({ monthly, holdings }));
    vi.stubGlobal("fetch", fetcher);
    const a = () => client.fetchQuery(chart);
    const b = () => client.fetchQuery(holdingsQuery);
    await Promise.all(first ? [a(), b()] : [b(), a()]);
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(fetcher).toHaveBeenCalledWith(path + "&include_holdings=true", expect.anything());
    expect(client.getQueryData(chart.queryKey)).toEqual(bars);
    expect(client.getQueryData(holdingsQuery.queryKey)).toEqual(holdings);
    await client.invalidateQueries({ queryKey: chart.queryKey });
    expect(client.getQueryState(holdingsQuery.queryKey)?.isInvalidated).toBe(false);
    fetcher.mockResolvedValueOnce(Response.json(monthly));
    expect(await a()).toEqual(bars);
    expect(fetcher).toHaveBeenLastCalledWith(path, expect.anything());
    client.clear();
  },
);

it("never shares between clients or crosses a class selection", async () => {
  const a = new QueryClient(),
    b = new QueryClient();
  const fetcher = vi.fn(async (url: string) =>
    Response.json(url.endsWith("/holdings") ? holdings : monthly),
  );
  vi.stubGlobal("fetch", fetcher);
  await Promise.all([a.fetchQuery(chart), b.fetchQuery(holdingsQuery)]);
  const scoped = monthlyResultsQuery(reports, { reportingMonthId: 11, assetClasses: ["stock"] });
  await Promise.all([a.fetchQuery(scoped), a.fetchQuery(holdingsQuery)]);
  expect(fetcher.mock.calls.map(([url]) => url).sort()).toEqual(
    [path, path + "&asset_class=stock", base + "/holdings", base + "/holdings"].sort(),
  );
  a.clear();
  b.clear();
});

it.each([true, false])(
  "retains a pending read until both observers leave, cancel both %s",
  async (both) => {
    const client = new QueryClient();
    let release!: (response: Response) => void;
    const response = new Promise<Response>((resolve) => {
      release = resolve;
    });
    const fetcher = vi.fn((_url: string, _init: RequestInit) => response);
    vi.stubGlobal("fetch", fetcher);
    const result = Promise.allSettled([client.fetchQuery(chart), client.fetchQuery(holdingsQuery)]);
    const signal = fetcher.mock.calls[0][1].signal;
    await client.cancelQueries({ queryKey: chart.queryKey });
    expect(signal?.aborted).toBe(false);
    if (both) await client.cancelQueries({ queryKey: holdingsQuery.queryKey });
    expect(signal?.aborted).toBe(both);
    release(Response.json({ monthly, holdings }));
    await result;
    expect(client.getQueryData(chart.queryKey)).toBeUndefined();
    expect(client.getQueryData(holdingsQuery.queryKey)).toEqual(both ? undefined : holdings);
    expect(fetcher).toHaveBeenCalledTimes(1);
    client.clear();
  },
);

it.each(["older", "unavailable", "mismatch"])(
  "isolates chart and holdings fallback on %s",
  async (mode) => {
    const client = new QueryClient();
    const fetcher = vi.fn(async (url: string) => {
      if (url === base + "/holdings") return Response.json(holdings);
      if (url === path && mode === "older") return Response.json(monthly);
      if (mode === "mismatch") return Response.json({ monthly: [], holdings });
      return new Response(null, { status: 422 });
    });
    vi.stubGlobal("fetch", fetcher);
    const [a, b] = await Promise.allSettled([
      client.fetchQuery(chart),
      client.fetchQuery(holdingsQuery),
    ]);
    expect(a.status).toBe(mode === "older" ? "fulfilled" : "rejected");
    expect(b).toEqual({ status: "fulfilled", value: holdings });
    expect(fetcher).toHaveBeenCalledTimes(mode === "mismatch" ? 1 : 3);
    client.clear();
  },
);

it("recovers a good chart if holding rates cannot load", async () => {
  const client = new QueryClient();
  const fetcher = vi.fn(async (url: string) =>
    url === path ? Response.json(monthly) : new Response(null, { status: 503 }),
  );
  vi.stubGlobal("fetch", fetcher);
  const [a, b] = await Promise.allSettled([
    client.fetchQuery(chart),
    client.fetchQuery(holdingsQuery),
  ]);
  expect(a).toEqual({ status: "fulfilled", value: bars });
  expect(b.status).toBe("rejected");
  expect(fetcher).toHaveBeenCalledTimes(3);
  client.clear();
});
