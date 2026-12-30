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

// Late prices or rates may move the saved row to a different page.
// Only follow the exact return link, never a later manual page change.
export function followInstrumentRow(path: string, pageFor: (id: string) => number | null) {
  const list = pending.get("portfolio")?.list;
  if (!list || list.path !== path) return;
  const page = pageFor(list.focusId);
  if (!page) return;
  const next = new URL(path, location.origin);
  if (Number(next.searchParams.get("page") ?? "1") === page) return;
  next.searchParams.set("page", String(page));
  list.path = next.pathname + next.search + next.hash;
  return list.path;
}

export function restoreInstrumentScroll(path: string, main: HTMLElement) {
  const key = scope(path);
  const saved = pending.get(key);
  // Browser Back restores the panel. The card's own button returns to its row instead.
  if (!saved || (saved.path !== path && saved.list?.path !== path)) return;
  const focusId = saved.list?.path === path ? saved.list.focusId : saved.focusId;
  const restore = () => {
    if (pending.get(key) !== saved || main.querySelector('[aria-busy="true"]')) return;
    if (saved.path !== path && saved.list?.path !== path) return;
    const target = focusId ? document.getElementById(focusId) : null;
    if (!target && document.documentElement.scrollHeight - window.innerHeight < saved.y) return;
    window.scrollTo({ top: saved.y, behavior: "instant" });
    if (target) {
      // Preserve the exact offset unless a late sort moved the row out of view.
      const rect = target.getBoundingClientRect();
      const outside = rect.height > 0 && (rect.bottom <= 0 || rect.top >= window.innerHeight);
      target.focus({ preventScroll: !!saved.list && !outside });
    }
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
