import { afterEach, expect, it, vi } from "vitest";
import { rememberInstrumentScroll, restoreInstrumentScroll } from "./instrumentScroll";

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  history.replaceState(null, "", "/");
});

it("keeps Home's return position through another instrument trip inside the portfolio", async () => {
  const main = document.createElement("main");
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      disconnect() {}
    },
  );
  const scrollTo = vi.fn();
  vi.stubGlobal("scrollTo", scrollTo);
  vi.spyOn(document.documentElement, "scrollHeight", "get").mockReturnValue(4000);
  const home = "/v2?homeResult=12&homeDetail=instrument&homeInstrument=isin%3ARU000SYN0001";
  const portfolio = "/v2/returns?view=results&months=12&month=91";
  for (const [path, y] of [
    [home, 240],
    [portfolio, 390],
  ] as const) {
    history.replaceState(null, "", path);
    vi.stubGlobal("scrollY", y);
    rememberInstrumentScroll();
  }
  expect(restoreInstrumentScroll("/v2?homeResult=12", main)).toBeUndefined();
  restoreInstrumentScroll(portfolio, main)?.();
  expect(scrollTo).toHaveBeenCalledExactlyOnceWith({ top: 390, behavior: "instant" });
  const loading = document.createElement("div");
  loading.setAttribute("aria-busy", "true");
  main.append(loading);
  const cleanup = restoreInstrumentScroll(home, main);
  expect(scrollTo).toHaveBeenCalledTimes(1);
  loading.remove();
  await Promise.resolve();
  expect(scrollTo).toHaveBeenLastCalledWith({ top: 240, behavior: "instant" });
  cleanup?.();
  expect(restoreInstrumentScroll(home, main)).toBeUndefined();
});
