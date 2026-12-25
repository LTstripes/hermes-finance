import { formatDate, formatMoney } from "../lib/format";
import { fromKopecks } from "../lib/money";
import { reasonCopy } from "../lib/reasonCopy";
import { compareDecimal } from "./returns/model";

const fields: Record<string, string> = {
  reference_conflict: "Расхождение с поставщиком",
  issuer: "Эмитент",
  group: "Группа эмитента",
  series: "Выпуск",
  currency: "Валюта",
  nominal_kopecks: "Номинал",
  coupon_rate_percent: "Купон, %",
  coupons_per_year: "Выплат в год",
  coupon_type: "Тип купона",
  maturity_date: "Погашение",
  perpetual: "Бессрочность",
  amortization: "Амортизация",
  offer_date: "Оферта",
  offer_status: "Вид оферты",
  offer_window_start: "Начало предъявления",
  offer_window_end: "Конец предъявления",
  issuer_rating: "Рейтинг эмитента",
  issue_rating: "Рейтинг выпуска",
  provider_rating_without_value: "Поставщик не указал оценку или агентство",
  verify_primary_source: "Рейтинги расходятся, сверь публикацию агентства",
  verify_rating_scope: "Сверь объект и шкалу рейтинга у агентства, данные поставщика отличаются",
  schedule: "График",
  offer_schedule: "График до оферты",
  isin: "ISIN",
};
export const statuses: Record<string, string> = {
  add: "Добавить",
  change: "Обновить",
  historical: "Добавить за прошлый период",
  older: "Оставить более свежие данные",
  rechecked: "Сверено",
  unchanged: "Без изменений",
};
const values: Record<string, string> = {
  fixed: "постоянный",
  floating: "плавающий",
  variable: "переменный",
  zero: "бескупонная",
  none: "нет",
  put: "по требованию держателя",
  call: "по инициативе эмитента",
  issue: "Выпуск",
  issuer: "Эмитент",
};
export type YieldType = "maturity" | "offer";
type Yield = {
  percent: string | null;
  type: YieldType;
  reason_codes: string[];
  evidence_basis: "retrospective_published" | "as_of_snapshot";
};
type UnitPrice = {
  clean_unit_kopecks: number | null;
  accrued_unit_kopecks: number | null;
  dirty_unit_kopecks: number | null;
  price_date: string | null;
  source: string;
  basis: string;
};
export type Position = {
  holding: number;
  account_name: string | null;
  yields: Yield[];
  basis: UnitPrice & {
    currency: string | null;
    reported_value_kopecks: number | null;
    reason_codes: string[];
  };
  confirmed_quote: UnitPrice | null;
  price_signal: {
    clean_price_drop_percent: string | null;
    clean_price_change_percent: string | null;
    comparison_basis: "independent_quotes" | "position_prices" | "alfa_pdf_prices" | null;
    previous_price_date: string | null;
    status: string;
    evaluated_on: string;
    rating_checked_on: string | null;
    early_rating_check: boolean | null;
    reason_codes: string[];
  };
};
export type Schedule = {
  settlement_date: string;
  complete: boolean;
  end_date_confirmed?: boolean;
  redemption_kopecks?: number | null;
  payments: {
    date: string;
    record_date?: string | null;
    principal_kopecks: number;
    coupon_kopecks: number;
    // History and change previews contain the original inputs only.
    total_kopecks?: number | null;
  }[];
};
type Rating = {
  object: "issue" | "issuer";
  agency: string;
  value: string | null;
  withdrawn?: boolean;
  scale?: string | null;
  date: string;
  outlook?: string | null;
  outlook_date?: string | null;
  review_due_on?: string | null;
};
type Facts = Record<string, unknown> & {
  coupon_type?: string;
  coupon_rate_percent?: string;
  offer_status?: string;
  offer_date?: string;
  maturity_date?: string;
  perpetual?: boolean;
  [key: `schedule.${string}` | `offer_schedule.${string}`]: Schedule;
  [key: `rating.${string}`]: Rating;
};
type TermDates = {
  published_on: string | null;
  effective_on?: string | null;
  effective_until?: string | null;
};
export type Card = {
  isin: string | null;
  name: string;
  status: string;
  checked_on: string | null;
  next_rating_check: string | null;
  agency_review_due_on: string | null;
  drop_threshold_percent: number | null;
  missing: string[];
  positions: Position[];
  provider_checked_on: string | null;
  provider_ratings: Record<string, string>[];
  provider: Record<string, unknown>;
  current: Facts;
  known_at_snapshot: { values: Facts };
  subsequent_observations: { values: Facts };
  history: (TermDates & {
    revision: number;
    field: string;
    value: unknown;
    source: string;
    checked_on: string;
  })[];
};
export type Coverage = { as_of: string; counts: Record<string, number>; records: Card[] };
export type Preview = {
  token: string;
  write_count: number;
  instruments: {
    isin: string;
    status: string;
    missing?: string[];
    changes: (TermDates & { field: string; before: unknown; after: unknown; status: string })[];
  }[];
};
export function label(key: string) {
  if (key.startsWith("schedule.") || key.startsWith("offer_schedule."))
    return fields[key.split(".")[0]];
  return (
    fields[key] ??
    (key.startsWith("rating.") ? "Рейтинг" : key.startsWith("quote.") ? "Котировка" : "Условия")
  );
}
export function rub(value: number | string | null | undefined) {
  return value == null ? "—" : formatMoney(fromKopecks(BigInt(value)));
}
export function timing(fact: TermDates) {
  return [
    fact.published_on && ` · публикация ${formatDate(fact.published_on)}`,
    fact.effective_on && ` · с ${formatDate(fact.effective_on)}`,
    fact.effective_until && ` · по ${formatDate(fact.effective_until)}`,
  ]
    .filter(Boolean)
    .join("");
}
export function display(key: string, v: unknown): string {
  if (v == null) return "—";
  if (typeof v === "boolean") return v ? "Да" : "Нет";
  if (typeof v === "object") {
    const r = v as Record<string, string>;
    if (key.startsWith("rating."))
      return [
        values[r.object] ?? "Объект не указан",
        r.agency,
        r.value ?? r.rating,
        r.scale ? `шкала ${r.scale}` : "шкала не указана",
        r.date && formatDate(r.date),
        r.outlook && `прогноз ${r.outlook}`,
        r.outlook_date && `от ${formatDate(r.outlook_date)}`,
        r.review_due_on && `срок пересмотра агентством ${formatDate(r.review_due_on)}`,
        r.withdrawn ? "отозван" : "",
      ]
        .filter(Boolean)
        .join(" · ");
    if (key.startsWith("quote."))
      return [
        formatDate(r.price_date),
        `${r.value.replace(".", ",")}${r.unit === "percent" ? "% номинала" : " ₽"}`,
        r.basis === "dirty" ? "с НКД" : "без НКД",
        r.accrued_unit_kopecks == null ? "НКД не указан" : `НКД ${rub(r.accrued_unit_kopecks)}`,
        r.statement_basis === "included"
          ? "· итог брокера с НКД"
          : r.statement_basis === "excluded"
            ? "· итог брокера без НКД"
            : "· учёт НКД в итоге брокера неизвестен",
      ].join(" ");
    return "—";
  }
  if (key.endsWith("_date") || key.startsWith("offer_window_")) return formatDate(String(v));
  if (key === "coupon_rate_percent") return `${String(v).replace(".", ",")}%`;
  return key === "nominal_kopecks" ? rub(String(v)) : (values[String(v)] ?? String(v));
}

export function gaps(codes: string[], buyback = false) {
  const messages = codes.map((code) =>
    buyback && code === "offer_absence_unconfirmed"
      ? "есть оферта, расчёт только до выкупа"
      : reasonCopy(code, { surface: "bond" }).message,
  );
  return [...new Set(messages)].join(", ");
}
export function ratings(card: Card, scope: Rating["object"]) {
  return Object.entries(card.current)
    .filter(([key]) => key.startsWith(`rating.${scope}.`))
    .map(([key, rating]) => ({ key, rating: rating as Rating }));
}

export function activeRatings(card: Card, scope: Rating["object"]) {
  return ratings(card, scope).filter(({ rating }) => rating.value && !rating.withdrawn);
}

export function result(position: Position, type: YieldType) {
  return position.yields.find((y) => y.type === type);
}

function coverage(card: Card, metric: YieldType | "change", buyback = false) {
  const entries = card.positions.map((p) =>
    metric === "change"
      ? {
          percent: p.price_signal.clean_price_change_percent,
          reason_codes: p.price_signal.reason_codes,
        }
      : result(p, metric),
  );
  const known = entries.flatMap((y) => (y?.percent != null ? [y.percent] : []));
  const distinct = known.length > 1 && known.some((value) => compareDecimal(value, known[0]) !== 0);
  const missing = entries.filter((y) => y?.percent == null);
  const codes = missing.flatMap((y) => y?.reason_codes ?? []);
  const reason =
    codes.find((code) =>
      [
        "quote_conflict",
        "position_value_conflict",
        "alfa_pdf_price_conflict",
        "offer_not_confirmed",
        "offer_conflict",
      ].includes(code),
    ) ?? codes[0];
  return {
    value: distinct ? null : (known[0] ?? null),
    distinct,
    count: known.length,
    unavailable:
      metric === "offer" && entries.every((y) => y?.reason_codes.includes("offer_not_applicable")),
    reason: reason ? gaps([reason], buyback) : "",
  };
}

// The API already groups positions by ISIN. Unidentified instruments stay separate.
export function bondRow(card: Card) {
  const terms = card.known_at_snapshot.values;
  const buyback = terms.offer_status === "put" || terms.offer_status === "call";
  return {
    key: card.isin ?? `holding-${card.positions[0].holding}`,
    name: card.name,
    card,
    terms,
    maturity: coverage(card, "maturity", buyback),
    offer: coverage(card, "offer"),
    change: coverage(card, "change"),
    coupon: terms.coupon_rate_percent ?? null,
    date: (buyback ? terms.offer_date : terms.maturity_date) ?? null,
    buyback,
    issue: activeRatings(card, "issue"),
    issuer: activeRatings(card, "issuer"),
    stale: card.status === "stale",
    conflicts: card.missing.filter((k) =>
      ["verify_primary_source", "verify_rating_scope", "reference_conflict"].includes(k),
    ),
    otherMissing: card.missing.filter(
      (k) =>
        ![
          "issue_rating",
          "issuer_rating",
          "verify_primary_source",
          "verify_rating_scope",
          "provider_rating_without_value",
          "reference_conflict",
        ].includes(k),
    ),
    early: card.positions.some((p) => p.price_signal.early_rating_check),
  };
}
export type BondRow = ReturnType<typeof bondRow>;
