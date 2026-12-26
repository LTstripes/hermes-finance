// Retain Home while the portfolio makes its own round trip to a security.
// Only two in-session positions, no persistent browser storage.
const pending = new Map<"home" | "portfolio", { path: string; y: number; focusId?: string }>();
const scope = (path: string) => (/^\/(?:v2\/?)?(?:[?#]|$)/.test(path) ? "home" : "portfolio");

export function rememberInstrumentScroll(event?: { currentTarget: HTMLAnchorElement }) {
  const path = location.pathname + location.search + location.hash;
  pending.set(scope(path), { path, y: window.scrollY, focusId: event?.currentTarget.id });
}

export function restoreInstrumentScroll(path: string, main: HTMLElement) {
  const key = scope(path);
  const saved = pending.get(key);
  if (!saved || saved.path !== path) return;
  const restore = () => {
    if (pending.get(key) !== saved || main.querySelector('[aria-busy="true"]')) return;
    const link = saved.focusId ? document.getElementById(saved.focusId) : null;
    if (!link && document.documentElement.scrollHeight - window.innerHeight < saved.y) return;
    window.scrollTo({ top: saved.y, behavior: "instant" });
    link?.focus();
    pending.delete(key);
  };
  const observer = new ResizeObserver(restore);
  const content = new MutationObserver(restore);
  observer.observe(main);
  content.observe(main, { childList: true, subtree: true, attributes: true });
  restore();
  return () => {
    observer.disconnect();
    content.disconnect();
  };
}
