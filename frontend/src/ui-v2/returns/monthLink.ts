import { lastDayOfMonth } from "../../lib/period";
import type { Period } from "./model";

export function isCalendarMonth(period: Period) {
  const [year, month] = period.end.split("-").map(Number);
  return (
    year >= 2 &&
    period.start === lastDayOfMonth(year, month - 1) &&
    period.end === lastDayOfMonth(year, month)
  );
}

/** Calendar boundaries for navigation only; no financial calculation. */
export function monthReturnsPath(month: { year: number; month: number }, broker = false): string {
  const start = new Date(Date.UTC(month.year, month.month - 1, 0)).toISOString().slice(0, 10);
  const end = new Date(Date.UTC(month.year, month.month, 0)).toISOString().slice(0, 10);
  if (broker)
    return `/v2/returns?${new URLSearchParams({ view: "portfolio", mode: "broker", start, end })}`;
  return `/v2/returns/account?${new URLSearchParams({ scope: "portfolio", start, end })}`;
}
