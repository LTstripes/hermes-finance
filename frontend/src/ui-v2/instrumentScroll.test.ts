import { afterEach, expect, it, vi } from "vitest";
import { rememberInstrumentScroll, restoreInstrumentScroll } from "./instrumentScroll";

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  history.replaceState(null, "", "/");
});

function scrollFixture() {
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
  return { main, scrollTo };
}

it("keeps Home's return position through another instrument trip inside the portfolio", async () => {
  const { main, scrollTo } = scrollFixture();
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

it("allows focus to reveal a row that moved below the viewport on the same page", () => {
  const { main } = scrollFixture();
  const path = "/v2/returns?view=results&order=rate";
  history.replaceState(null, "", path + "&instrument=isin%3ARU000SYN0001");
  const row = document.createElement("button");
  row.id = "result-row-isin:RU000SYN0001";
  vi.spyOn(row, "getBoundingClientRect").mockReturnValue(
    new DOMRect(0, innerHeight + 100, 100, 32),
  );
  const focus = vi.spyOn(row, "focus");
  main.append(row);
  document.body.append(main);
  try {
    rememberInstrumentScroll(undefined, { path, focusId: row.id });
    const cleanup = restoreInstrumentScroll(path, main);
    expect(focus).toHaveBeenCalledExactlyOnceWith({ preventScroll: false });
    cleanup?.();
  } finally {
    main.remove();
  }
});

it("waits for the filtered list, then focuses the row once without scrolling it again", async () => {
  const { main, scrollTo } = scrollFixture();
  const path = "/v2/returns?view=results&q=syn&page=2";
  const panel = `${path}&instrument=isin%3ARU000SYN0001`;
  history.replaceState(null, "", panel);
  vi.stubGlobal("scrollY", 484);
  const focusId = "result-row-isin:RU000SYN0001";
  rememberInstrumentScroll(undefined, { path, focusId });
  const table = document.createElement("section");
  table.setAttribute("aria-busy", "true");
  main.append(table);
  document.body.append(main);
  const cleanup = restoreInstrumentScroll(path, main);
  try {
    expect(scrollTo).not.toHaveBeenCalled();
    const row = document.createElement("button");
    row.id = focusId;
    const focus = vi.spyOn(row, "focus");
    table.append(row);
    table.setAttribute("aria-busy", "false");
    await Promise.resolve();
    expect(scrollTo).toHaveBeenCalledExactlyOnceWith({ top: 484, behavior: "instant" });
    expect(focus).toHaveBeenCalledExactlyOnceWith({ preventScroll: true });
    expect(restoreInstrumentScroll(panel, main)).toBeUndefined();
  } finally {
    cleanup?.();
    main.remove();
  }
});
