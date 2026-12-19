const key = "hermes.returns.portfolio.selection.v1";
export const portfolioModes = {
  broker: "Брокерские счета",
  all: "Весь портфель",
  custom: "Свой состав",
} as const;
export type PortfolioMode = keyof typeof portfolioModes;
const selectionKeys = ["view", "mode", "scope", "asset_class", "start", "end"];
export function portfolioSelectionQuery(params: URLSearchParams) {
  const selection = new URLSearchParams();
  for (const [name, value] of params)
    if (selectionKeys.includes(name)) selection.append(name, value);
  selection.set("view", "portfolio");
  return selection.toString();
}
export function portfolioMode(params: URLSearchParams): PortfolioMode {
  if (params.has("scope") || params.has("asset_class")) return "custom";
  const mode = params.get("mode");
  return mode === "custom" || mode === "broker" ? mode : "all";
}
export function portfolioLink(custom = false) {
  const query =
    savedPortfolioSelection(custom) || (custom ? "view=portfolio&mode=custom" : "view=portfolio");
  return `/v2/returns?${query}`;
}
export function savePortfolioSelection(params: URLSearchParams) {
  try {
    localStorage.setItem(key, params.toString());
    if (portfolioMode(params) === "custom")
      localStorage.setItem(key + ".custom", params.toString());
  } catch {
    /* URLs work when browser storage is unavailable. */
  }
}
export function savedPortfolioSelection(custom = false) {
  try {
    const raw = localStorage.getItem(custom ? key + ".custom" : key);
    if (raw && raw.length < 2048) {
      const p = new URLSearchParams(raw);
      if (p.get("view") === "portfolio" && [...p.keys()].every((k) => selectionKeys.includes(k)))
        return p.toString();
    }
  } catch {
    /* The default view is available without storage. */
  }
  return "";
}
