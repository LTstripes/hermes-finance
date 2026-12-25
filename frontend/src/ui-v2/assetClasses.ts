/**
 * Canonical UI v2 asset-class presentation.
 *
 * One taxonomy and one palette for every native v2 surface (Home, Capital,
 * archive, historical report): the five accepted classes in canonical order.
 * SVG presentation attributes use the same custom properties as the legend.
 * Presentation only — no amount, share or class is ever derived here.
 */
import { ASSET_CLASS_NAMES } from "../lib/labels";

export const ASSET_CLASS_META: Record<string, { label: string; color: string }> = {
  cash: { label: ASSET_CLASS_NAMES.cash, color: "var(--c-cash)" },
  deposits: { label: ASSET_CLASS_NAMES.deposits, color: "var(--c-dep)" },
  stocks: { label: ASSET_CLASS_NAMES.stocks, color: "var(--c-stock)" },
  bonds: { label: ASSET_CLASS_NAMES.bonds, color: "var(--c-bond)" },
  gold_other: { label: ASSET_CLASS_NAMES.gold_other, color: "var(--c-gold)" },
};

export const CLASS_COLORS: Record<string, string> = Object.fromEntries(
  Object.entries(ASSET_CLASS_META).map(([assetClass, meta]) => [assetClass, meta.color]),
);

export function classMeta(assetClass: string): { label: string; color: string } {
  return ASSET_CLASS_META[assetClass] ?? { label: assetClass, color: "var(--faint)" };
}

/** Row context of a brokerage position; not a financial fact. */
export const POSITION_TYPE_LABELS: Record<string, string> = {
  stock: "Акция",
  bond: "Облигация",
  fund: "Фонд",
  currency: "Валюта",
  gold: "Золото",
  other: "Прочее",
};
