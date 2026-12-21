import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { apiRequest, formatApiError } from "../api/client";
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
  schedule: "График",
  offer_schedule: "График до оферты",
  isin: "ISIN",
};
const reasons: Record<string, string> = {
  full_unit_price_missing: "нет полной цены одной бумаги",
  date_or_currency_unverified: "нужно сверить дату и валюту",
  coupon_path_unknown: "неизвестны будущие купоны",
  redemption_terms_unconfirmed: "нужно сверить условия выкупа",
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
type Yield = { percent: string | null; type: string; reason_codes: string[] };
type Card = {
  isin: string | null;
  name: string;
  status: string;
  checked_on: string | null;
  next_rating_check: string | null;
  missing: string[];
  positions: {
    holding: number;
    yields: Yield[];
    basis: { dirty_unit_kopecks: number | null; price_date: string | null };
    confirmed_quote: { dirty_unit_kopecks: number | null } | null;
  }[];
  provider: Record<string, unknown>;
  current: Record<string, unknown>;
  history: {
    revision: number;
    field: string;
    value: unknown;
    source: string;
    checked_on: string;
  }[];
};
type Coverage = { as_of: string; counts: Record<string, number>; records: Card[] };
type Preview = {
  token: string;
  write_count: number;
  instruments: {
    isin: string;
    status: string;
    missing?: string[];
    changes: { field: string; before: unknown; after: unknown; status: string }[];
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
function display(key: string, v: unknown): string {
  if (v == null) return "—";
  if (typeof v === "boolean") return v ? "Да" : "Нет";
  if (typeof v === "object") {
    const r = v as Record<string, string>;
    if (key.startsWith("rating."))
      return [values[r.object], r.agency, r.value, r.date, r.outlook, r.withdrawn ? "отозван" : ""]
        .filter(Boolean)
        .join(" · ");
    if (key.startsWith("quote."))
      return [
        r.price_date,
        r.value,
        r.unit === "percent" ? "%" : "₽",
        r.basis === "dirty" ? "с НКД" : "без НКД",
        r.accrued_unit_kopecks == null
          ? "НКД не указан"
          : `НКД ${Number(r.accrued_unit_kopecks) / 100} ₽`,
      ].join(" ");
    if (Array.isArray(r.payments))
      return [
        r.settlement_date,
        r.complete ? "полный" : "частичный",
        r.redemption_kopecks ? `выкуп ${Number(r.redemption_kopecks) / 100} ₽` : "",
        ...r.payments.map(
          (p) => `${p.date} купон ${p.coupon_kopecks / 100} ₽, тело ${p.principal_kopecks / 100} ₽`,
        ),
      ]
        .filter(Boolean)
        .join(" · ");
    return "—";
  }
  return key === "nominal_kopecks" ? Number(v) / 100 + " ₽" : (values[String(v)] ?? String(v));
}
function facts(card: Card) {
  return (
    <>
      <p>
        {card.checked_on && "Сверено " + card.checked_on}
        {card.next_rating_check && " · проверка рейтингов " + card.next_rating_check}
      </p>
      {Object.entries(card.current).map(([k, v]) => (
        <div key={k}>
          {label(k)} · {display(k, v)}
        </div>
      ))}
      {Object.entries(card.provider ?? {}).map(([k, v]) => (
        <div key={k}>
          По данным поставщика · {label(k)} · {display(k, v)}
        </div>
      ))}
      {card.positions.map((position, index) => {
        const unit =
          position.confirmed_quote?.dirty_unit_kopecks ?? position.basis.dirty_unit_kopecks;
        return (
          <div key={position.holding}>
            {card.positions.length > 1 && <strong>Позиция {index + 1}</strong>}
            {unit != null && <p>Полная цена за штуку · {unit / 100} ₽</p>}
            {position.yields.map((r) => (
              <p key={r.type}>
                {r.type === "offer" ? "К оферте" : "К погашению"} ·{" "}
                {r.percent !== null
                  ? r.percent + " % годовых до налогов и комиссий"
                  : (reasons[r.reason_codes[0]] ?? "нужна сверка")}
              </p>
            ))}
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
              </div>
            ))}
        </details>
      )}
    </>
  );
}
export function BondReference({ monthId, isin }: { monthId?: number; isin?: string }) {
  const client = useQueryClient();
  const query = useQuery({
    queryKey: ["bond-reference", monthId, isin],
    queryFn: ({ signal }) =>
      apiRequest<Coverage>(
        url + (monthId ? "?month_id=" + monthId : isin ? "?isin=" + encodeURIComponent(isin) : ""),
        { signal },
      ),
    retry: false,
  });
  const [text, setText] = useState("");
  const [preview, setPreview] = useState<Preview | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [selected, setSelected] = useState("");
  const data = query.data;
  if (!data?.records?.length) return null;
  const cards = selected ? data.records.filter((c) => c.isin === selected) : data.records;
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
        const result = await apiRequest<Preview>(url + "/apply", {
          method: "POST",
          body: { batch, token: preview.token },
        });
        edit("");
        setMessage("Сохранено полей · " + result.write_count);
        await client.invalidateQueries({ queryKey: ["bond-reference"] });
      } else {
        setPreview(await apiRequest<Preview>(url + "/preview", { method: "POST", body: batch }));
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
        {isin ? "Карточка облигации" : "Облигации · " + data.records.length + " выпусков"} ·{" "}
        {Object.entries(data.counts)
          .filter(([, n]) => n)
          .map(([s, n]) => statuses[s] + " " + n)
          .join(" · ")}
      </summary>
      <div className={styles.content}>
        <p>
          Позиции на {data.as_of}. Ниже последние сведения. В файле поздние изменения показаны
          отдельно.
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
            </summary>
            {facts(c)}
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
