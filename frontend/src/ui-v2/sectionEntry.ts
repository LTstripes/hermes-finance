import type { Location } from "react-router";

/** A click may be cancelled. Only the committed destination can request a fresh start. */
export function sectionEntry(to: string) {
  return { state: { uiV2SectionEntry: to }, "data-v2-section-entry": to };
}

export function isSectionEntry({ pathname, search, hash, state }: Location) {
  return state?.uiV2SectionEntry === pathname + search + hash;
}

/** A guard resumes navigation itself, after the original Link click has been cancelled. */
export function guardedDestination(to: string, anchor?: Element) {
  const marked = anchor?.getAttribute("data-v2-section-entry") === to;
  return { to, state: marked ? sectionEntry(to).state : undefined };
}
