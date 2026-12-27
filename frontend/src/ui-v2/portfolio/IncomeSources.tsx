import type {
  InvestmentIncomeSource,
  InvestmentPosition,
  InvestmentWindow,
} from "../../api/investmentResults";
import { formatDate, pluralRu } from "../../lib/format";
import { kopecks } from "./investmentPresentation";
import styles from "./Portfolio.module.css";

const sources = [
  ["statement", "Купоны и дивиденды по выпискам"],
  ["booked", "Подтверждённые зачисления по бумагам"],
  ["deposit", "Проценты из закрытых отчётов"],
] as const;

export function sameSources(a: InvestmentWindow, b: InvestmentWindow) {
  return sources.every(([key]) => {
    const x = a.income_sources?.[key];
    const y = b.income_sources?.[key];
    return (
      x?.first === y?.first &&
      x?.last === y?.last &&
      x?.count === y?.count &&
      x?.months === y?.months &&
      x?.known_kopecks === y?.known_kopecks
    );
  });
}

function dates(row: InvestmentIncomeSource, deposit: boolean) {
  if (row.count === null) return "Число строк требует сверки";
  if (!row.first || !row.last) return "";
  const range =
    row.first === row.last
      ? formatDate(row.first)
      : `${formatDate(row.first)} – ${formatDate(row.last)}`;
  const quantity = deposit
    ? pluralRu(row.count, ["запись", "записи", "записей"])
    : pluralRu(row.count, ["выплата", "выплаты", "выплат"]);
  return `${row.count} ${quantity} · ${row.months} мес. · ${range}`;
}

export function IncomeSources({ window }: { window: InvestmentWindow }) {
  const data = window.income_sources;
  if (!data || !Object.keys(data).length) return null;
  const observed = data.statement?.known_kopecks;
  const booked = data.booked?.known_kopecks;
  const difference = observed != null && booked != null ? BigInt(observed) - BigInt(booked) : null;
  return (
    <div className={styles.lines}>
      <h3>Какие выплаты учтены</h3>
      <dl className={styles.facts}>
        {sources.map(([key, label]) => {
          const row = data[key];
          if (!row) return null;
          return (
            <div key={key}>
              <dt>
                {label}
                <small>{dates(row, key === "deposit")}</small>
              </dt>
              <dd>{kopecks(row.known_kopecks, false, true)}</dd>
            </div>
          );
        })}
      </dl>
      {difference !== null && difference !== 0n && (
        <p>
          Разница по бумагам между выписками и зачислениями ·{" "}
          {kopecks(difference.toString(), true, true)}.
        </p>
      )}
      {observed != null && booked == null && <p>По бумагам нет подтверждённой суммы зачислений.</p>}
      {(data.statement || data.booked) && (
        <p>
          В результат входят выплаты по выпискам после удержаний, без отдельных комиссий и налогов
          счёта. В полученные выплаты входят только подтверждённые зачисления. Складывать эти суммы
          нельзя.
        </p>
      )}
      {data.deposit && (
        <p>Проценты входят и в результат, и в выплаты. Указаны даты отчётов по вкладам.</p>
      )}
      {window.months > 1 && <p>Показаны месяцы с записями. Между датами возможны пропуски.</p>}
      {window.class_results.gold && (
        <p>
          {window.class_results.gold.known_kopecks === null
            ? "Для золота нет оценки за выбранный период."
            : "Результат золота по истории покупок и продаж входит в изменение цены."}
        </p>
      )}
    </div>
  );
}

export function CreditRows({ position }: { position: InvestmentPosition }) {
  if (!position.credits?.length) return null;
  return (
    <details>
      <summary>Строки выписки · {position.credits.length}</summary>
      <dl className={styles.facts}>
        {position.credits.map((credit) => (
          <div key={credit.line}>
            <dt>
              {formatDate(credit.date)} · {credit.kind === "coupon" ? "Купон" : "Дивиденд"}
              <small>
                {credit.booked ? "Зачисление подтверждено" : "Зачисление не подтверждено"}
              </small>
            </dt>
            <dd>{kopecks(credit.amount_kopecks, false, true)}</dd>
          </div>
        ))}
      </dl>
    </details>
  );
}
