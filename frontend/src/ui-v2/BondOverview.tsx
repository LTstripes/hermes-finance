import { Fragment, memo, useState } from "react";
import { formatDate, formatPercent, pluralRu } from "../lib/format";
import { BondCard } from "./BondCard";
import type { BondRow, YieldType } from "./bondReferenceModel";
import styles from "./BondReference.module.css";
import { compareDecimal } from "./returns/model";

type Measure = YieldType | "change";
type SortKey = "name" | "coupon" | Measure | "date";

function orderedValue(row: BondRow, key: SortKey) {
  return key === "name" || key === "coupon" || key === "date" ? row[key] : row[key].value;
}

function summary(rows: BondRow[], metric: YieldType) {
  const eligible = rows.filter((row) => !row[metric].unavailable);
  if (!eligible.length) return "оферт нет";
  const full = eligible.filter((r) => r[metric].count === r.card.positions.length).length;
  const partial = eligible.filter((r) => r[metric].count > 0).length - full;
  return `${full} из ${eligible.length}${partial ? ` · ещё ${partial} по части счетов` : ""}`;
}

function Coverage({ rows }: { rows: BondRow[] }) {
  const stale = rows.filter((r) => r.stale).length;
  return (
    <dl className={styles.summary} aria-label="Полнота по выпускам">
      <div>
        <dt>К погашению</dt>
        <dd>{summary(rows, "maturity")}</dd>
      </div>
      <div>
        <dt>К оферте</dt>
        <dd>{summary(rows, "offer")}</dd>
      </div>
      <div>
        <dt>Рейтинг выпуска</dt>
        <dd>
          {rows.filter((r) => r.issue.length).length} из {rows.length}
        </dd>
      </div>
      <div>
        <dt>Рейтинг эмитента</dt>
        <dd>
          {rows.filter((r) => r.issuer.length).length} из {rows.length}
        </dd>
      </div>
      <div>
        <dt>Прочие сведения</dt>
        <dd>
          {rows.filter((r) => !r.otherMissing.length).length} из {rows.length}
        </dd>
      </div>
      {stale > 0 && (
        <div>
          <dt>Пора сверить рейтинги</dt>
          <dd>{stale}</dd>
        </div>
      )}
    </dl>
  );
}

function ResultCell({ row, metric }: { row: BondRow; metric: Measure }) {
  const { count, value, reason, distinct, unavailable } = row[metric];
  const n = row.card.positions.length;
  return (
    <td>
      {distinct ? (
        "Разные значения"
      ) : value != null ? (
        <strong>{formatPercent(value, { signed: metric === "change", share: true })}</strong>
      ) : null}
      {count > 0 && count < n && (
        <small>
          {count} из {n} счетов
        </small>
      )}
      {!count && <small>{unavailable ? "Оферты нет" : reason || "Нет данных"}</small>}
    </td>
  );
}

function RatingCell({ row }: { row: BondRow }) {
  return (
    <td className={styles.ratingsCell}>
      {(["issue", "issuer"] as const).map((scope) => (
        <div key={scope}>
          {scope === "issue" ? "Выпуск" : "Эмитент"} ·{" "}
          {row[scope].map(({ rating }) => rating.value).join(", ") || "нет оценки"}
        </div>
      ))}
      {row.stale && <small className={styles.attention}>Пора проверить</small>}
      {row.conflicts.length > 0 && <small className={styles.attention}>Сверить источники</small>}
    </td>
  );
}

export const BondOverview = memo(function BondOverview({
  rows,
  asOf,
  ready,
  selected,
}: {
  rows: BondRow[];
  selected?: BondRow | null;
  asOf: string;
  ready: boolean;
}) {
  const [sort, setSort] = useState<{ key: SortKey; ascending: boolean }>({
    key: "name",
    ascending: true,
  });
  const [expanded, setExpanded] = useState<string | null>(null);
  if (selected) return <BondCard key={selected.key} row={selected} asOf={asOf} ready={ready} />;
  const known = rows.filter((row) => row.card.isin);
  const ordered = rows.slice().sort((a, b) => {
    const x = orderedValue(a, sort.key);
    const y = orderedValue(b, sort.key);
    if (x == null || y == null) return x === y ? 0 : x == null ? 1 : -1;
    const order =
      sort.key === "name" || sort.key === "date" ? x.localeCompare(y, "ru") : compareDecimal(x, y);
    return order * (sort.ascending ? 1 : -1) || a.key.localeCompare(b.key);
  });
  function heading(key: SortKey, title: string) {
    const active = sort.key === key;
    return (
      <th scope="col" aria-sort={!active ? "none" : sort.ascending ? "ascending" : "descending"}>
        <button
          type="button"
          onClick={() =>
            setSort({ key, ascending: active ? !sort.ascending : key === "date" || key === "name" })
          }
        >
          {title}
          <span aria-hidden="true">{active ? (sort.ascending ? "↑" : "↓") : "↕"}</span>
        </button>
      </th>
    );
  }
  return (
    <>
      {known.length > 0 && <Coverage rows={known} />}
      <div className={styles.meta}>
        Купон и эффективная доходность · % годовых до налогов и комиссий. Изменение цены без НКД · %
        к предыдущему закрытому месяцу.
      </div>
      <table className={styles.table} aria-label="Сравнение облигаций">
        <colgroup>
          <col style={{ width: "22%" }} />
          <col style={{ width: "9%" }} />
          <col style={{ width: "13%" }} />
          <col style={{ width: "12%" }} />
          <col style={{ width: "12%" }} />
          <col style={{ width: "18%" }} />
          <col style={{ width: "14%" }} />
        </colgroup>
        <thead>
          <tr>
            {heading("name", "Выпуск")}
            {heading("coupon", "Купон")}
            {heading("maturity", "К погашению")}
            {heading("offer", "К оферте")}
            {heading("date", "Срок")}
            <th scope="col" className={styles.ratingsCell}>
              Последние рейтинги
            </th>
            {heading("change", "Цена без НКД")}
          </tr>
        </thead>
        <tbody>
          {ordered.map((row) => {
            const { card, key } = row;
            const open = expanded === key;
            const n = card.positions.length;
            return (
              <Fragment key={key}>
                <tr className={open ? styles.selected : undefined}>
                  <th scope="row">
                    <button
                      type="button"
                      className={styles.issue}
                      aria-expanded={open}
                      onClick={() => setExpanded(open ? null : key)}
                      title={card.name}
                    >
                      <span aria-hidden="true">{open ? "▾" : "▸"}</span>
                      <span>{card.name}</span>
                    </button>
                    <small>
                      {card.isin || "Нет ISIN"}
                      {n > 1 && ` · ${n} ${pluralRu(n, ["счёт", "счета", "счетов"])}`}
                    </small>
                    {ready && row.early && (
                      <small className={styles.attention}>Проверить рейтинг досрочно</small>
                    )}
                  </th>
                  <td>
                    {row.coupon != null ? (
                      formatPercent(row.coupon, { digits: 2 })
                    ) : (
                      <small>
                        {row.terms.coupon_type === "zero" ? "Без купона" : "Нет ставки"}
                      </small>
                    )}
                  </td>
                  <ResultCell row={row} metric="maturity" />
                  <ResultCell row={row} metric="offer" />
                  <td>
                    {row.date != null
                      ? formatDate(row.date)
                      : row.terms.perpetual && !row.buyback
                        ? "Бессрочная"
                        : "Нет даты"}
                    {(row.date || row.buyback) && (
                      <small>{row.buyback ? "Выкуп" : "Погашение"}</small>
                    )}
                  </td>
                  <RatingCell row={row} />
                  <ResultCell row={row} metric="change" />
                </tr>
                {open && (
                  <tr>
                    <td colSpan={7} className={styles.detail}>
                      <BondCard row={row} asOf={asOf} ready={ready} />
                    </td>
                  </tr>
                )}
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </>
  );
});
