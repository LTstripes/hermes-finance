import { afterEach, expect, it, vi } from "vitest";
import { createQueryClient } from "../queryClient";
import { investmentResultsFixture } from "../test/investmentResultsFixture";
import { investmentResultsKey, investmentResultsQuery } from "./investmentResults";

afterEach(() => vi.unstubAllGlobals());

it("binds the windows, accounts, classes, report and view to both the request and its cache", async () => {
  const selection = {
    reportingMonthId: 11,
    months: [12, 1, 3],
    scopes: ["account:1", "account:2"],
    assetClasses: ["stock", "bond"],
  } as const;
  const summary = investmentResultsFixture({ ...selection, view: "summary" });
  const detail = investmentResultsFixture(selection);
  const fetcher = vi
    .fn()
    .mockResolvedValueOnce(Response.json(summary))
    .mockResolvedValueOnce(Response.json(detail));
  vi.stubGlobal("fetch", fetcher);
  const client = createQueryClient();
  const first = investmentResultsQuery({ ...selection, view: "summary" });
  const second = investmentResultsQuery(selection);
  const result = await client.fetchQuery(first);
  expect(fetcher.mock.calls[0][0]).toBe(
    "/api/returns/investment-results?reporting_month_id=11&view=summary&months=12&months=1&months=3&scope=account%3A1&scope=account%3A2&asset_class=stock&asset_class=bond",
  );
  expect(fetcher.mock.calls[0][1].signal).toBeInstanceOf(AbortSignal);
  expect(result.windows[0].positions).toBeUndefined();
  expect(result.windows[0].totals.result.known_kopecks).toBe("42500000");
  const window = (await client.fetchQuery(second)).windows[1];
  expect(window.totals.result.known_kopecks).toBe("1260000");
  expect(window.totals.payouts.known_kopecks).toBe("3120000");
  expect(window.totals.price_change.known_kopecks).toBe("-1860000");
  expect(window.instruments?.[0].position_ids).toHaveLength(2);
  await client.invalidateQueries({ queryKey: investmentResultsKey });
  expect(client.getQueryState(first.queryKey)?.isInvalidated).toBe(true);
  expect(client.getQueryState(second.queryKey)?.isInvalidated).toBe(true);
  client.clear();
});

it("rejects results for a different report or window", async () => {
  const fetcher = vi.fn().mockImplementation(async () => Response.json(investmentResultsFixture()));
  vi.stubGlobal("fetch", fetcher);
  const client = createQueryClient();
  for (const selection of [
    { reportingMonthId: 10 },
    { reportingMonthId: 11, months: [3] as const },
  ]) {
    await expect(client.fetchQuery(investmentResultsQuery(selection))).rejects.toThrow(
      "contract mismatch",
    );
  }
  client.clear();
});
