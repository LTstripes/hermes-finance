import { formatDate, formatPercent } from "../lib/format";
import { BondCalendar, Disclosure, FactValue } from "./BondCalendar";
import {
  type BondRow,
  type Card,
  display,
  gaps,
  label,
  type Position,
  ratings,
  result,
  rub,
  timing,
  type YieldType,
} from "./bondReferenceModel";
import styles from "./BondReference.module.css";

const priceSources = {
  independent_quotes: "независимые котировки",
  position_prices: "цены из позиций",
  alfa_pdf_prices: "цены из PDF Альфы",
};

function PriceSignal({
  position,
  asOf,
  threshold,
}: {
  position: Position;
  asOf: string;
  threshold: number | null;
}) {
  const signal = position.price_signal;
  const messages: Record<string, string> = {
    early_check_due: "Проверь рейтинг досрочно",
    below_threshold: "Порог снижения не достигнут",
    already_checked: `Рейтинг уже проверен ${formatDate(signal.rating_checked_on)}`,
    scheduled_check_due: "Пора сверить рейтинг по сроку",
    rating_unavailable: "Для напоминания нужен действующий рейтинг",
    outside_window: "Снимок вне срока досрочной проверки",
  };
  const change = signal.clean_price_change_percent;
  return (
    <div className={signal.early_rating_check ? styles.warning : styles.meta}>
      {[
        change != null
          ? `Цена без НКД ${formatPercent(change, { digits: 4, signed: true })}`
          : "Сравнение цен без НКД недоступно",
        signal.previous_price_date &&
          `${formatDate(signal.previous_price_date)} → ${formatDate(asOf)}`,
        signal.comparison_basis && priceSources[signal.comparison_basis],
        gaps(signal.reason_codes),
        messages[signal.status],
        threshold != null && `порог ${threshold}%`,
        threshold != null && `оценка на ${formatDate(signal.evaluated_on)}`,
      ]
        .filter(Boolean)
        .join(" · ")}
    </div>
  );
}

function Account({
  position,
  asOf,
  threshold,
  ready,
  buyback,
}: {
  position: Position;
  asOf: string;
  threshold: number | null;
  ready: boolean;
  buyback: boolean;
}) {
  const { basis, confirmed_quote: quote, yields } = position;
  const conflict = basis.reason_codes.some(
    (code) => code === "quote_conflict" || code === "position_value_conflict",
  );
  const price = conflict ? null : (quote ?? basis);
  const statement =
    basis.source === "broker_statement_native" ||
    basis.source === "broker_statement_with_confirmed_quote";
  const common = yields[0].reason_codes.filter((code) =>
    yields.every((item) => item.reason_codes.includes(code)),
  );
  function rate(type: YieldType) {
    const item = result(position, type);
    if (item?.percent != null) return <strong>{formatPercent(item.percent, { digits: 4 })}</strong>;
    const specific = gaps(
      item?.reason_codes.filter((code) => !common.includes(code)) ?? [],
      buyback,
    );
    return <span className={styles.meta}>{specific || "—"}</span>;
  }
  const source =
    price && (price.clean_unit_kopecks != null || price.dirty_unit_kopecks != null)
      ? quote
        ? "Независимая котировка"
        : statement
          ? "Цена из отчёта брокера"
          : "Цена из позиции"
      : null;
  const otherGaps = basis.reason_codes.filter(
    (code) => !yields.some((y) => y.reason_codes.includes(code)),
  );
  return (
    <section className={styles.account} aria-label={position.account_name ?? "Счёт без названия"}>
      <div className={styles.head}>
        <strong>{position.account_name || "Счёт без названия"}</strong>
        <span className={styles.meta}>
          {[
            source && `${source} на ${formatDate(price?.price_date)}`,
            basis.reported_value_kopecks != null &&
              basis.currency === "RUB" &&
              `${statement ? "Вся позиция в отчёте брокера" : "Стоимость позиции"} · ${rub(basis.reported_value_kopecks)}`,
            basis.basis === "dirty"
              ? "включая НКД"
              : statement && basis.basis === "clean"
                ? "без НКД"
                : null,
          ]
            .filter(Boolean)
            .join(" · ")}
        </span>
      </div>
      <dl className={styles.metrics}>
        <div>
          <dt>Без НКД</dt>
          <dd>{rub(price?.clean_unit_kopecks)}</dd>
        </div>
        <div>
          <dt>НКД на бумагу</dt>
          <dd>{rub(price?.accrued_unit_kopecks)}</dd>
        </div>
        <div>
          <dt>Полная цена</dt>
          <dd>{rub(price?.dirty_unit_kopecks)}</dd>
        </div>
        <div>
          <dt>К погашению</dt>
          <dd>{rate("maturity")}</dd>
        </div>
        <div>
          <dt>К оферте</dt>
          <dd>{rate("offer")}</dd>
        </div>
      </dl>
      {common.length > 0 && (
        <div className={conflict ? styles.warning : styles.meta}>
          Для обеих доходностей · {gaps(common)}
        </div>
      )}
      {otherGaps.length > 0 && (
        <div className={conflict ? styles.warning : styles.meta}>
          {statement ? "Отчёт брокера" : "Позиция"} · {gaps(otherGaps)}
        </div>
      )}
      {ready && <PriceSignal position={position} asOf={asOf} threshold={threshold} />}
    </section>
  );
}

function Ratings({ row }: { row: BondRow }) {
  const { card } = row;
  const checked = card.positions[0].price_signal.rating_checked_on;
  return (
    <section className={styles.ratings}>
      <div className={styles.head}>
        <strong>Последние рейтинги</strong>
        {row.stale && <span className={styles.warning}>Пора проверить</span>}
        <span className={styles.meta}>
          {[
            checked && `проверка для напоминания ${formatDate(checked)}`,
            card.next_rating_check && `квартальная сверка ${formatDate(card.next_rating_check)}`,
            card.agency_review_due_on &&
              `пересмотр агентством ${formatDate(card.agency_review_due_on)}`,
          ]
            .filter(Boolean)
            .join(" · ")}
        </span>
      </div>
      {(["issue", "issuer"] as const).map((scope) => {
        const entries = ratings(card, scope);
        return entries.length ? (
          entries.map(({ key, rating }) => (
            <div key={key}>
              {display(key, rating)}
              {Object.hasOwn(card.subsequent_observations.values, key) && " · вне снимка"}
            </div>
          ))
        ) : (
          <div key={scope}>{label(`${scope}_rating`)} · нет подтверждённой оценки</div>
        );
      })}
      {card.missing.includes("provider_rating_without_value") && (
        <div className={styles.meta}>{label("provider_rating_without_value")}</div>
      )}
    </section>
  );
}

function Evidence({ card }: { card: Card }) {
  const more = Object.entries(card.current).filter(
    ([k]) =>
      !k.startsWith("rating.") &&
      (Object.hasOwn(card.subsequent_observations.values, k) ||
        (!["coupon_rate_percent", "maturity_date", "offer_date", "offer_status"].includes(k) &&
          !k.includes("schedule."))),
  );
  const provider = Object.entries(card.provider);
  return (
    <>
      {(more.length > 0 || provider.length > 0 || card.provider_ratings.length > 0) && (
        <Disclosure title="Условия выпуска и данные поставщика">
          {() => (
            <>
              {card.checked_on && (
                <div>Последняя сверка сведений · {formatDate(card.checked_on)}</div>
              )}
              {more.map(([k, v]) => (
                <div key={k}>
                  {label(k)} · <FactValue field={k} value={v} />
                  {Object.hasOwn(card.subsequent_observations.values, k) &&
                    " · вне расчёта на дату снимка"}
                </div>
              ))}
              {card.provider_checked_on && (
                <div>Поставщик · проверка {formatDate(card.provider_checked_on)}</div>
              )}
              {provider.map(([k, v]) => (
                <div key={k}>
                  По данным поставщика · {label(k)} · {display(k, v)}
                </div>
              ))}
              {card.provider_ratings
                .filter((r) => r.agency || r.rating)
                .map((rating) => (
                  <div key={JSON.stringify(rating)}>
                    По данным поставщика · {display("rating.provider", rating)}
                  </div>
                ))}
            </>
          )}
        </Disclosure>
      )}
      {card.history.length > 0 && (
        <Disclosure title="История и источники">
          {() =>
            card.history
              .slice()
              .reverse()
              .map((h) => (
                <div key={h.revision}>
                  <a href={h.source} target="_blank" rel="noreferrer">
                    {formatDate(h.checked_on)}
                  </a>{" "}
                  · {label(h.field)} · <FactValue field={h.field} value={h.value} original />
                  {timing(h)}
                </div>
              ))
          }
        </Disclosure>
      )}
    </>
  );
}

export function BondCard({ row, asOf, ready }: { row: BondRow; asOf: string; ready: boolean }) {
  const { card, terms } = row;
  const schedule = terms[`schedule.${asOf}`];
  const offerSchedule = terms[`offer_schedule.${asOf}`];
  const plan = (row.buyback ? offerSchedule : schedule) ?? schedule ?? offerSchedule;
  const first = plan?.payments.find((payment) => payment.total_kopecks !== 0);
  const retrospective = card.positions.some((p) =>
    p.yields.some((y) => y.evidence_basis === "retrospective_published"),
  );
  const quoteKey = `quote.${asOf}`;
  const rawQuote = terms[quoteKey];
  return (
    <section className={styles.card} aria-label={`Карточка · ${card.name}`}>
      <div className={styles.head}>
        <h3>{card.name}</h3>
        <span>
          {card.isin || "Нет ISIN"} · Снимок {formatDate(asOf)}
        </span>
      </div>
      <dl className={styles.terms}>
        <div>
          <dt>Купон в год</dt>
          <dd>
            {row.coupon != null
              ? formatPercent(row.coupon, { digits: 2 })
              : terms.coupon_type === "zero"
                ? "Без купона"
                : "Ставка неизвестна"}
          </dd>
        </div>
        <div>
          <dt>
            Ближайшая выплата · план
            {plan && (plan === offerSchedule ? " до оферты" : " до погашения")}
          </dt>
          <dd>
            {plan?.end_date_confirmed === false
              ? "Проверь дату последнего платежа"
              : first
                ? [
                    formatDate(first.date),
                    first.total_kopecks != null ? rub(first.total_kopecks) : "сумма неизвестна",
                    !plan.complete && "неполный график",
                  ]
                    .filter(Boolean)
                    .join(" · ")
                : "Нет графика"}
          </dd>
        </div>
        <div>
          <dt>Погашение</dt>
          <dd>
            {terms.perpetual
              ? "Бессрочная"
              : formatDate(terms.maturity_date, { empty: "Дата неизвестна" })}
          </dd>
        </div>
        <div>
          <dt>Оферта</dt>
          <dd>
            {row.buyback
              ? `${formatDate(terms.offer_date, { empty: "Дата неизвестна" })} · ${display("offer_status", terms.offer_status)}`
              : terms.offer_status === "none"
                ? "Нет"
                : "Условия неизвестны"}
          </dd>
        </div>
      </dl>
      <div className={styles.meta}>
        Цены и план выплат за одну бумагу. Эффективная доходность в год до налогов и комиссий.
      </div>
      {row.conflicts.length > 0 && (
        <div className={styles.warning}>{row.conflicts.map(label).join(" · ")}</div>
      )}
      {!!rawQuote &&
        card.positions.some(
          (p) => !p.confirmed_quote || p.basis.reason_codes.includes("quote_conflict"),
        ) && <div>Исходная котировка · {display(quoteKey, rawQuote)}</div>}
      {card.positions.map((p) => (
        <Account
          key={p.holding}
          position={p}
          buyback={row.buyback}
          asOf={asOf}
          ready={ready}
          threshold={card.drop_threshold_percent}
        />
      ))}
      {retrospective && (
        <div className={styles.meta}>
          Ретроспективная оценка по опубликованным к дате снимка сведениям, внесённым позже.
        </div>
      )}
      <Ratings row={row} />
      {row.otherMissing.length > 0 && (
        <div className={styles.meta}>
          Прочие сведения · уточнить · {row.otherMissing.map(label).join(", ")}
        </div>
      )}
      {schedule && <BondCalendar plan={schedule} offer={false} />}
      {offerSchedule && <BondCalendar plan={offerSchedule} offer />}
      <Evidence card={card} />
    </section>
  );
}
