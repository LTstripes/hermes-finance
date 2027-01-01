import { Link } from "react-router";
import { formatDate, formatMoney } from "../lib/format";
import styles from "./MonthIntake.module.css";

type Holding = {
  account_id: number;
  instrument_id: number;
  account: string;
  name: string;
  value_rub: string | null;
  gaps: string[];
  price_date: string | null;
};
type Gold = Holding & {
  confirmed_through: string | null;
  gap_from: string | null;
  gap_to: string | null;
  can_preview_extension: boolean;
  history_result_date: string | null;
  history_result_rub: string | null;
  estimated: boolean;
};
type Bond = Holding & {
  isin: string | null;
  checks: string[];
  maturity_percent: string | null;
  offer_percent: string | null;
};
export type Valuations = { as_of: string; gold: Gold[]; bonds: Bond[] };

const missing: Record<string, string> = {
  conflict: "расхождение источников",
  price_source: "источник цены на дату снимка",
  clean_unit: "чистую цену",
  dirty_unit: "полную цену",
  accrued_unit: "НКД на бумагу",
  statement_basis: "входит ли НКД в стоимость из выписки",
  nominal: "номинал",
  schedule: "график выплат",
  offer_schedule: "график до оферты",
  terms: "условия выпуска",
};

function GoldCheck({ row }: { row: Gold }) {
  const query = new URLSearchParams({
    capital_account: String(row.account_id),
    gold_instrument: String(row.instrument_id),
  });
  return (
    <div className={styles.file}>
      <div>
        <b>
          {row.name} · {row.account}
        </b>{" "}
        · {formatMoney(row.value_rub)} на {formatDate(row.price_date)}
        {row.gap_from && row.gap_to && (
          <p>
            История подтверждена по {formatDate(row.confirmed_through)}. Осталось проверить период с{" "}
            {formatDate(row.gap_from)} по {formatDate(row.gap_to)}. Даже при том же весе могли быть
            сделки, переводы и комиссии. Переоценка за месяц пока не подтверждена.
          </p>
        )}
        {row.gaps.includes("gold_snapshot_quantity_mismatch") && (
          <p>Вес золота в истории и снимке различается. Сверь количество и операции за период.</p>
        )}
        {row.gaps.includes("history_unconfirmed") && (
          <p>Для проверки переоценки нужна полная история операций.</p>
        )}
        {row.gaps.includes("carried_price") && (
          <p>Цена относится к другой дате. Проверь оценку на конец периода.</p>
        )}
        {row.gaps.includes("unverified_scope") && <p>Уточни тип актива и валюту.</p>}
        {row.history_result_rub !== null && (
          <small>
            {row.estimated ? "Оценка результата" : "Результат"} за доступную историю по{" "}
            {formatDate(row.history_result_date)} без отдельных комиссий ·{" "}
            {formatMoney(row.history_result_rub)}
          </small>
        )}
      </div>
      <Link to={`/v2/returns?${query}#returns-gold`}>
        {row.can_preview_extension
          ? "Проверить продление или внести операции"
          : "Проверить операции с золотом"}{" "}
        →
      </Link>
    </div>
  );
}

const identity = (row: Holding) => [row.account_id, row.instrument_id].join("-");
export function ValuationChecks({ data }: { data: Valuations }) {
  if (!data.gold.length && !data.bonds.length) return null;
  return (
    <section>
      <h3>Оценка активов · что проверить на {formatDate(data.as_of)}</h3>
      <p className={styles.note}>
        По сохранённым данным. Стоимость остаётся в отчёте. Пробелы в расчётах не мешают закрыть
        месяц.
      </p>
      {data.gold.map((row) => (
        <GoldCheck key={identity(row)} row={row} />
      ))}
      {data.bonds.length > 0 && (
        <>
          <details>
            <summary>Облигации · позиций для проверки {data.bonds.length}</summary>
            <p>
              Стоимость позиции, изменение цены и твой результат с выплатами считаются отдельно.
              Доходность к погашению или оферте зависит от будущих выплат. Известные купоны
              сохраняются и без цены.
            </p>
            {data.bonds.map((row) => (
              <div key={identity(row)} className={styles.block}>
                <b>
                  {row.name} · {row.account}
                </b>{" "}
                · {formatMoney(row.value_rub)}
                {row.isin && ` · ${row.isin}`}
                {row.price_date &&
                  row.price_date !== data.as_of &&
                  ` · оценка на ${formatDate(row.price_date)}`}
                <p>
                  Проверь {row.gaps.map((key) => missing[key] ?? "условия выпуска").join(", ")}.
                </p>
                {row.maturity_percent != null && (
                  <small>К погашению · {row.maturity_percent}% годовых</small>
                )}
                {row.offer_percent != null && (
                  <small>К оферте · {row.offer_percent}% годовых</small>
                )}
                {row.checks.includes("dated_quote") && (
                  <small>В справочнике есть котировка за этот день. Сверь её с оценкой.</small>
                )}
                {row.checks.includes("xml_pdf") && (
                  <small>
                    Цена и состав стоимости · сверь исходные XML и PDF Альфы за этот период.
                  </small>
                )}
                {row.checks.includes("saved_reference") && (
                  <small>Сравни условия с сохранёнными данными брокера.</small>
                )}
              </div>
            ))}
          </details>
          <Link to="/v2/data/files#files-exports-title">Проверить справочник облигаций →</Link>
          <small>В справочнике выбери снимок на {formatDate(data.as_of)}.</small>
        </>
      )}
    </section>
  );
}
