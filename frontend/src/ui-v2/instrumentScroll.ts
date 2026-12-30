// Retain Home while the portfolio makes its own round trip to a security.
// Only two in-session positions, no persistent browser storage.
type ListTarget = { path: string; focusId: string };
const pending = new Map<
  "home" | "portfolio",
  { path: string; y: number; focusId?: string; list?: ListTarget }
>();
const scope = (path: string) => (/^\/(?:v2\/?)?(?:[?#]|$)/.test(path) ? "home" : "portfolio");

export function rememberInstrumentScroll(
  event?: { currentTarget: HTMLAnchorElement },
  list?: ListTarget,
) {
  const path = location.pathname + location.search + location.hash;
  pending.set(scope(path), { path, y: window.scrollY, focusId: event?.currentTarget.id, list });
}

export function restoreInstrumentScroll(path: string, main: HTMLElement) {
  const key = scope(path);
  const saved = pending.get(key);
  // Browser Back restores the panel. The card's own button returns to its row instead.
  if (!saved || (saved.path !== path && saved.list?.path !== path)) return;
  const focusId = saved.list?.path === path ? saved.list.focusId : saved.focusId;
  const restore = () => {
    if (pending.get(key) !== saved || main.querySelector('[aria-busy="true"]')) return;
    const target = focusId ? document.getElementById(focusId) : null;
    if (!target && document.documentElement.scrollHeight - window.innerHeight < saved.y) return;
    window.scrollTo({ top: saved.y, behavior: "instant" });
    target?.focus({ preventScroll: !!saved.list });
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
