import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, useSyncExternalStore } from "react";
import { apiRequest, formatApiError } from "../api/client";
import {
  addThreshold,
  saveThreshold,
  savedThreshold,
  subscribeThreshold,
  temporaryThreshold,
  thresholds,
} from "../lib/bondThreshold";
import { pluralRu } from "../lib/format";
import { fromKopecks } from "../lib/money";
import styles from "./OwnerReference.module.css";

const url = "/api/owner-reference/bonds";
const fields: Record<string, string> = {
  reference_conflict: "Расхождение с поставщиком",
  issuer: "Эмитент",
  group: "Группа",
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
  provider_rating_without_value: "Значение рейтинга поставщика",
  verify_primary_source: "Рейтинги расходятся, сверь публикацию агентства",
  verify_rating_scope: "Сверь объект и шкалу рейтинга у агентства, данные поставщика отличаются",
  schedule: "График",
  offer_schedule: "График до оферты",
  isin: "ISIN",
};
const reasons: Record<string, string> = {
  previous_snapshot_missing: "нет позиции в соседних закрытых месяцах",
  amortization_or_missing_terms: "есть амортизация или не подтверждено её отсутствие",
  prices_not_comparable: "нет сопоставимых цен без НКД",
  full_unit_price_missing: "нет полной цены одной бумаги",
  date_or_currency_unverified: "нужно сверить дату и валюту",
  coupon_path_unknown: "неизвестны будущие купоны",
  variable_coupon_path_unknown: "будущие переменные купоны не подтверждены",
  maturity_unconfirmed: "не подтверждено обязательное погашение",
  offer_absence_unconfirmed: "для расчёта нужна бумага без оферты",
  amortization_unverified: "не проверена амортизация",
  dated_nominal_missing: "нет остаточного номинала на дату",
  accrued_interest_missing: "нет НКД",
  unit_price_missing: "нет цены за штуку",
  clean_unit_missing: "нет цены без НКД",
  dirty_unit_unconfirmed: "не подтверждена цена с НКД",
  clean_price_or_accrual_missing: "не хватает цены без НКД или самого НКД",
  unit_accrual_inexact: "не подтверждён НКД на одну бумагу",
  bond_valuation_basis_unknown: "неизвестно, включает ли итог выписки НКД",
  statement_unconfirmed: "не подтверждена связь с выпиской",
  offer_not_applicable: "оферты нет",
  price_date_or_quantity_unverified: "нет цены или количества на дату снимка",
  identity_or_currency_unknown: "нужно сверить бумагу и валюту",
  quote_conflict: "котировка расходится со снимком",
  position_value_conflict: "сумма позиции не сходится с ценой",
  source_unverified: "нет подтверждённого источника",
  publication_date_unverified: "неизвестна дата публикации",
  published_after_snapshot: "часть условий опубликована позднее",
  outside_effective_dates: "условия не действовали на дату снимка",
  offer_price_missing: "нет цены выкупа",
  offer_date_missing: "нет будущей даты оферты",
  offer_conflict: "даты оферты расходятся с условиями",
  offer_window_unverified: "не подтверждено окно предъявления",
  schedule_incomplete: "неполный график",
  cash_flow_conflict: "график расходится с условиями",
  offer_not_confirmed: "нет подтверждённой оферты",
  redemption_date_missing: "неизвестна дата погашения",
};
const statuses: Record<string, string> = {
  current: "Актуально",
  partial: "Частично",
  stale: "Пора проверить",
  missing: "Нет данных",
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
type Yield = {
  percent: string | null;
  type: string;
  reason_codes: string[];
  evidence_basis: "retrospective_published" | "as_of_snapshot";
};
type TermDates = {
  published_on: string | null;
  effective_on?: string | null;
  effective_until?: string | null;
};
type Card = {
  isin: string | null;
  name: string;
  status: string;
  checked_on: string | null;
  next_rating_check: string | null;
  agency_review_due_on: string | null;
  drop_threshold_percent: number | null;
  missing: string[];
  positions: {
    holding: number;
    yields: Yield[];
    basis: { dirty_unit_kopecks: number | null; price_date: string | null; reason_codes: string[] };
    confirmed_quote: { dirty_unit_kopecks: number | null } | null;
    price_signal: {
      clean_price_drop_percent: string | null;
      previous_price_date: string | null;
      status: string;
      evaluated_on: string;
      rating_checked_on: string | null;
      early_rating_check: boolean | null;
      reason_codes: string[];
    };
  }[];
  provider_ratings: Record<string, string>[];
  provider: Record<string, unknown>;
  current: Record<string, unknown>;
  subsequent_observations: { values: Record<string, unknown> };
  history: (TermDates & {
    revision: number;
    field: string;
    value: unknown;
    source: string;
    checked_on: string;
  })[];
};
type Coverage = { as_of: string; counts: Record<string, number>; records: Card[] };
type Preview = {
  token: string;
  write_count: number;
  instruments: {
    isin: string;
    status: string;
    missing?: string[];
    changes: (TermDates & { field: string; before: unknown; after: unknown; status: string })[];
  }[];
};
function label(key: string) {
  if (key.startsWith("schedule.") || key.startsWith("offer_schedule."))
    return fields[key.split(".")[0]];
  return (
    fields[key] ??
    (key.startsWith("rating.") ? "Рейтинг" : key.startsWith("quote.") ? "Котировка" : "Условия")
  );
}
function rub(value: number | string) {
  return `${fromKopecks(BigInt(value)).replace(".", ",")} ₽`;
}
function timing(fact: TermDates) {
  return [
    fact.published_on && ` · публикация ${fact.published_on}`,
    fact.effective_on && ` · с ${fact.effective_on}`,
    fact.effective_until && ` · по ${fact.effective_until}`,
  ]
    .filter(Boolean)
    .join("");
}
function display(key: string, v: unknown): string {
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
        r.date,
        r.outlook && `прогноз ${r.outlook}`,
        r.outlook_date && `от ${r.outlook_date}`,
        r.review_due_on && `срок пересмотра агентством ${r.review_due_on}`,
        r.withdrawn ? "отозван" : "",
      ]
        .filter(Boolean)
        .join(" · ");
    if (key.startsWith("quote."))
      return [
        r.price_date,
        r.value,
        r.unit === "percent" ? "%" : "₽",
        r.basis === "dirty" ? "с НКД" : "без НКД",
        r.accrued_unit_kopecks == null ? "НКД не указан" : `НКД ${rub(r.accrued_unit_kopecks)}`,
      ].join(" ");
    if (Array.isArray(r.payments))
      return [
        r.settlement_date,
        r.complete ? "полный" : "частичный",
        r.redemption_kopecks ? `выкуп ${rub(r.redemption_kopecks)}` : "",
        ...r.payments.map(
          (p) => `${p.date} купон ${rub(p.coupon_kopecks)}, тело ${rub(p.principal_kopecks)}`,
        ),
      ]
        .filter(Boolean)
        .join(" · ");
    return "—";
  }
  return key === "nominal_kopecks" ? rub(String(v)) : (values[String(v)] ?? String(v));
}
function gaps(codes: string[]) {
  return [...new Set(codes.map((code) => reasons[code] ?? "нужна сверка"))].join(", ");
}
function priceNotice(signal: Card["positions"][number]["price_signal"], threshold: number | null) {
  const messages: Record<string, string> = {
    early_check_due: "Проверь рейтинг досрочно",
    below_threshold: "Снижение ниже порога",
    already_checked: `Рейтинг уже проверен ${signal.rating_checked_on}`,
    scheduled_check_due: "Пора сверить рейтинг по сроку",
    rating_unavailable: "Для напоминания нужен действующий рейтинг",
    outside_window: "Снимок вне срока досрочной проверки",
    not_comparable: "Сравнение недоступно",
  };
  if (threshold == null) return null;
  return (
    <p className={signal.early_rating_check ? styles.notice : undefined}>
      {[
        messages[signal.status],
        signal.evaluated_on && `оценка на ${signal.evaluated_on}`,
        signal.clean_price_drop_percent != null &&
          `снижение цены без НКД с ${signal.previous_price_date} на ${signal.clean_price_drop_percent.replace(".", ",")} %`,
        `порог ${threshold} %`,
        gaps(signal.reason_codes),
      ]
        .filter(Boolean)
        .join(" · ")}
    </p>
  );
}
function facts(card: Card, ready: boolean) {
  return (
    <>
      <p>
        {card.checked_on && `Сверено ${card.checked_on}`}
        {card.next_rating_check && ` · квартальная сверка рейтингов ${card.next_rating_check}`}
        {card.agency_review_due_on &&
          card.next_rating_check &&
          card.agency_review_due_on < card.next_rating_check &&
          ` · сверь раньше по сроку агентства ${card.agency_review_due_on}`}
      </p>
      {Object.entries(card.current).map(([k, v]) => (
        <div key={k}>
          {label(k)} · {display(k, v)}
          {Object.hasOwn(card.subsequent_observations.values, k) && " · вне расчёта на дату снимка"}
        </div>
      ))}
      {Object.entries(card.provider ?? {}).map(([k, v]) => (
        <div key={k}>
          По данным поставщика · {label(k)} · {display(k, v)}
        </div>
      ))}
      {card.provider_ratings.map((rating) => (
        <div key={JSON.stringify(rating)}>
          По данным поставщика · Рейтинг · {display("rating.provider", rating)}
        </div>
      ))}
      {card.positions.map((position, index) => {
        const unit = position.basis.reason_codes.includes("quote_conflict")
          ? null
          : (position.confirmed_quote?.dirty_unit_kopecks ?? position.basis.dirty_unit_kopecks);
        const signal = position.price_signal;
        const common = position.yields[0].reason_codes.filter((code) =>
          position.yields.every((item) => item.reason_codes.includes(code)),
        );
        return (
          <div key={position.holding}>
            {card.positions.length > 1 && <strong>Позиция {index + 1}</strong>}
            {unit != null && <p>Полная цена за штуку · {rub(unit)}</p>}
            {ready && priceNotice(signal, card.drop_threshold_percent)}
            {common.length > 0 && <p>Для обеих доходностей · {gaps(common)}</p>}
            {position.yields.map((r) => (
              <p key={r.type}>
                {r.type === "offer" ? "К оферте" : "К погашению"} ·{" "}
                {r.percent !== null
                  ? `${r.percent.replace(".", ",")} % годовых до налогов и комиссий`
                  : gaps(r.reason_codes.filter((code) => !common.includes(code))) || "недоступна"}
              </p>
            ))}
            {position.yields.some((y) => y.evidence_basis === "retrospective_published") && (
              <p>
                Ретроспективная оценка по опубликованным к дате снимка сведениям, внесённым позже.
              </p>
            )}
          </div>
        );
      })}
      {card.missing.length > 0 && <p>Уточнить · {card.missing.map(label).join(", ")}</p>}
      {card.history.length > 0 && (
        <details>
          <summary>История и источники</summary>
          {card.history
            .slice()
            .reverse()
            .map((h) => (
              <div key={h.revision}>
                <a href={h.source} target="_blank" rel="noreferrer">
                  {h.checked_on}
                </a>{" "}
                · {label(h.field)} · {display(h.field, h.value)}
                {timing(h)}
              </div>
            ))}
        </details>
      )}
    </>
  );
}
export function BondReference({ monthId, isin }: { monthId?: number; isin?: string }) {
  const client = useQueryClient();
  const threshold = useSyncExternalStore(subscribeThreshold, savedThreshold);
  const params = new URLSearchParams();
  if (monthId) params.set("month_id", String(monthId));
  if (isin) params.set("isin", isin);
  addThreshold(params, threshold);
  const query = useQuery<Coverage>({
    queryKey: ["bond-reference", monthId, isin, threshold],
    placeholderData: (prior, old) =>
      old?.queryKey[1] === monthId && old?.queryKey[2] === isin ? prior : undefined,
    queryFn: ({ signal }) =>
      apiRequest<Coverage>(url + (params.size ? `?${params.toString()}` : ""), { signal }),
    retry: false,
  });
  const [text, setText] = useState("");
  const [preview, setPreview] = useState<Preview | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [selected, setSelected] = useState("");
  const data = query.data;
  if (query.isError && !data)
    return (
      <p role="alert">
        Не удалось проверить облигации.{" "}
        <button type="button" onClick={() => void query.refetch()}>
          Повторить
        </button>
      </p>
    );
  if (!data?.records?.length) return null;
  const cards = selected ? data.records.filter((c) => c.isin === selected) : data.records;
  const early = (card: Card) =>
    !query.isPlaceholderData && card.positions.some((p) => p.price_signal.early_rating_check);
  const reminders = data.records.filter(early).length;
  function edit(v: string) {
    setText(v);
    setPreview(null);
    setMessage("");
  }
  async function run(apply: boolean) {
    setBusy(true);
    setMessage("");
    try {
      const batch = JSON.parse(text);
      if (
        !Array.isArray(batch?.instruments) ||
        ((isin || selected) &&
          batch.instruments.some((b: { isin: string }) => b.isin !== (isin || selected)))
      ) {
        setMessage("Проверь набор и выбранный выпуск.");
        return;
      }
      if (apply && preview) {
        const result = await apiRequest<Preview>(`${url}/apply`, {
          method: "POST",
          body: { batch, token: preview.token },
        });
        edit("");
        setMessage(`Сохранено полей · ${result.write_count}`);
        await client.invalidateQueries({ queryKey: ["bond-reference"] });
      } else {
        setPreview(await apiRequest<Preview>(`${url}/preview`, { method: "POST", body: batch }));
      }
    } catch (e) {
      setMessage(e instanceof SyntaxError ? "Проверь формат JSON" : formatApiError(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <details className={styles.compact}>
      <summary>
        {isin
          ? "Карточка облигации"
          : `Облигации · ${data.records.length} ${pluralRu(data.records.length, ["выпуск", "выпуска", "выпусков"])}`}{" "}
        ·{" "}
        {Object.entries(data.counts)
          .filter(([, n]) => n)
          .map(([s, n]) => `${statuses[s]} ${n}`)
          .join(" · ")}
        {reminders > 0 && ` · досрочная проверка рейтинга ${reminders}`}
      </summary>
      <div className={styles.content}>
        <p>Позиции и доходности на {data.as_of}. Ниже последние сведения по каждому выпуску.</p>
        <label>
          Досрочно проверить рейтинг при снижении цены без НКД{" "}
          <select
            value={threshold}
            disabled={busy}
            onChange={(event) => saveThreshold(event.target.value)}
          >
            <option value="" disabled>
              Порог не задан или недоступен
            </option>
            <option value="off">Выключено</option>
            {thresholds.map((value) => (
              <option key={value} value={value}>
                от {value} %
              </option>
            ))}
          </select>
        </label>
        <p>
          {temporaryThreshold()
            ? "Выбор действует до перезагрузки."
            : "Выбор хранится в этом браузере."}{" "}
          Он применяется и при выгрузке. Сравниваются цены без НКД за одну облигацию в соседних
          закрытых месяцах при одинаковой базе и без амортизации. Стоимость позиции на штуку для
          этого не используется. Рейтинг проверяется вручную.
        </p>
        {!isin && (
          <label>
            Выпуск{" "}
            <select
              disabled={busy}
              value={selected}
              onChange={(e) => {
                setSelected(e.target.value);
                edit("");
              }}
            >
              <option value="">Все</option>
              {data.records.map(
                (c) =>
                  c.isin && (
                    <option value={c.isin} key={c.isin}>
                      {c.name}
                    </option>
                  ),
              )}
            </select>
          </label>
        )}
        {cards.map((c) => (
          <details key={c.isin || c.name}>
            <summary>
              {c.name} · {statuses[c.status]}
              {early(c) && " · проверить рейтинг досрочно"}
            </summary>
            {facts(c, !query.isPlaceholderData)}
          </details>
        ))}
        <details>
          <summary>Добавить или уточнить данные</summary>
          <div className={styles.content}>
            <label>
              Локальный набор JSON{" "}
              <input
                type="file"
                accept=".json"
                disabled={busy}
                onChange={async (e) => {
                  const file = e.target.files?.[0];
                  if (file) edit(await file.text());
                }}
              />
            </label>
            {(selected || isin) && (
              <div className={styles.actions}>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() =>
                    edit(
                      JSON.stringify(
                        {
                          schema: "manual_bond_reference",
                          version: 1,
                          checked_on: new Date().toLocaleDateString("sv-SE", {
                            timeZone: "Europe/Moscow",
                          }),
                          instruments: [
                            {
                              isin: selected || isin,
                              issuer: cards[0]?.current.issuer ?? "",
                              terms_source: "",
                            },
                          ],
                        },
                        null,
                        2,
                      ),
                    )
                  }
                >
                  Заполнить шаблон
                </button>
              </div>
            )}
            <label>
              Изменения по ISIN
              <textarea
                rows={7}
                disabled={busy}
                onChange={(e) => edit(e.target.value)}
                value={text}
              />
            </label>
            <div className={styles.actions}>
              <button type="button" disabled={busy || !text} onClick={() => void run(false)}>
                Проверить изменения
              </button>
            </div>
            {preview && (
              <>
                <div className={styles.notice}>
                  {preview.instruments.map((i) => (
                    <div key={i.isin}>
                      <strong>
                        {i.isin}
                        {i.status === "unknown" ? " · нет однозначной связи" : ""}
                      </strong>
                      {i.changes
                        .filter((c) => c.status !== "unchanged")
                        .map((c) => (
                          <p key={c.field + display(c.field, c.after)}>
                            {statuses[c.status]} · {label(c.field)} · {display(c.field, c.before)} →{" "}
                            {display(c.field, c.after)}
                            {timing(c)}
                          </p>
                        ))}
                      {i.missing?.length ? (
                        <p>Не хватает · {i.missing.map(label).join(", ")}</p>
                      ) : null}
                    </div>
                  ))}
                </div>
                <div className={styles.actions}>
                  <button
                    type="button"
                    disabled={busy || !preview.write_count}
                    onClick={() => void run(true)}
                  >
                    Подтвердить изменения ({preview.write_count})
                  </button>
                </div>
              </>
            )}
            {message && <p role="status">{message}</p>}
          </div>
        </details>
      </div>
    </details>
  );
}
