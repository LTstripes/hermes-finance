import type { ReactNode } from "react";
import type { BalanceCheck, BrokerCheck, CapitalCheck, MoneyValue } from "../api/types";
import { formatDate } from "../lib/format";
import styles from "./CapitalGrowthHistory.module.css";
import home from "./UiV2Home.module.css";
import { moneyDeltaText, moneyText, moneyTone } from "./valueFormat";

const movementNames: Record<string, string> = {
  personal_deposit: "Личное пополнение",
  other_deposit: "Зачисление без подтверждения личного взноса",
  withdrawal: "Вывод",
  internal_transfer: "Перевод между счетами",
  broker_bonus: "Подарок брокера",
};

const money = (v: MoneyValue | null) => moneyText(v, "—");
const delta = (v: MoneyValue | null) => moneyDeltaText(v, "—");
const day = (v: string | null) => (v ? formatDate(v) : "—");

// Identical same-day postings and same-name accounts remain distinct.
function occurrences<T>(rows: T[], identity: (row: T) => string) {
  const seen = new Map<string, number>();
  return rows.map((row) => {
    const id = identity(row);
    const count = (seen.get(id) ?? 0) + 1;
    seen.set(id, count);
    return { row, key: `${id}-${count}` };
  });
}

function Broker({ check: b }: { check: BrokerCheck }) {
  return (
    <>
      <dl>
        <div>
          <dt>По выписке</dt>
          <dd>
            {money(b.statement_opening)} → {money(b.statement_closing)}
          </dd>
        </div>
        <div>
          <dt>Внесено и выведено по выписке</dt>
          <dd>
            {money(b.contributions)} / {money(b.withdrawals)}
          </dd>
        </div>
        {occurrences(b.movements, (m) => `${m.day}-${m.kind}-${m.amount.amount}`).map(
          ({ row: m, key }) => (
            <div key={key}>
              <dt>
                {day(m.day)} ·{" "}
                {m.confirmed ? (movementNames[m.kind] ?? "Движение") : "Назначение не подтверждено"}
              </dt>
              <dd>{delta(m.amount)}</dd>
            </div>
          ),
        )}
        {occurrences(b.transfers, (t) => `${t.day}-${t.amount?.amount}`).map(({ row: t, key }) => (
          <div key={key}>
            <dt>
              {day(t.day)} ·{" "}
              {t.pending
                ? "Проверь назначение и привязку перевода"
                : t.bank_matched
                  ? "Сверено с банком"
                  : t.internal
                    ? "Внутренний перевод"
                    : "Нет привязки к операции банка"}
            </dt>
            <dd>{delta(t.amount)}</dd>
          </div>
        ))}
        {(moneyTone(b.incoming_difference) !== "neutral" ||
          moneyTone(b.outgoing_difference) !== "neutral") && (
          <div>
            <dt>Разница с переводами · ввод / вывод</dt>
            <dd>
              {delta(b.incoming_difference)} / {delta(b.outgoing_difference)}
            </dd>
          </div>
        )}
        <div>
          <dt>Результат выписки с выплатами</dt>
          <dd>{delta(b.statement_growth)}</dd>
        </div>
        {moneyTone(b.adjustment) !== "neutral" && (
          <div>
            <dt>Поправка в выписке · справочно</dt>
            <dd>{delta(b.adjustment)}</dd>
          </div>
        )}
        <div>
          <dt>Комиссии в движении денег</dt>
          <dd>{delta(b.fees)}</dd>
        </div>
        <div>
          <dt>Подарки брокера за месяц</dt>
          <dd>{money(b.gifts)}</dd>
        </div>
        <div>
          <dt>Выплаты в доходах месяца</dt>
          <dd>{money(b.payouts_in_flow)}</dd>
        </div>
        <div data-total="true">
          <dt>Вклад счёта без этих выплат</dt>
          <dd>{delta(b.market)}</dd>
        </div>
        <div>
          <dt>Разница оценки</dt>
          <dd>{delta(b.valuation_difference)}</dd>
        </div>
        <div>
          <dt>Осталось сверить по счёту</dt>
          <dd>{delta(b.residual)}</dd>
        </div>
      </dl>
      {b.hint && <p>{b.hint}</p>}
      {moneyTone(b.residual) !== "neutral" && (
        <p>Сверь встречную операцию в банке и дату перевода.</p>
      )}
    </>
  );
}

function Balances({ rows }: { rows: BalanceCheck[] }) {
  return occurrences(rows, (r) => r.name).map(({ row, key }) => (
    <div key={key}>
      <dl>
        <div data-total="true">
          <dt>{row.name}</dt>
          <dd>
            {money(row.opening)} → {money(row.closing)}
            {row.change && <> · {delta(row.change)}</>}
          </dd>
        </div>
      </dl>
      {!row.change && <p>Нужны остатки на обе даты. Пропуск не означает ноль.</p>}
      {row.broker && <Broker check={row.broker} />}
    </div>
  ));
}

/** These are alternative checks of the report, never additional bridge steps. */
export function CapitalFlowCheck({
  check,
  children,
}: {
  check: CapitalCheck;
  children?: ReactNode;
}) {
  const brokers = check.accounts.some((a) => a.broker);
  return (
    <details className={home.growthDetails}>
      <summary>
        Сверка по отчёту · активы {delta(check.assets_change)} · влияние долгов{" "}
        {delta(check.debt_effect)}
        {check.needs_review && " · есть что проверить"}
      </summary>
      <div className={styles.breakdown}>
        <p>
          Это движение остатков. Долги уже вычтены из капитала, их изменение не прибавляется к
          графику.
        </p>
        {check.broker_residual && check.remaining_residual && (
          <>
            <dl>
              <div>
                <dt>Остаток по брокерским и ИИС</dt>
                <dd>{delta(check.broker_residual)}</dd>
              </div>
              <div>
                <dt>Остаток по остальным активам и долгам</dt>
                <dd>{delta(check.remaining_residual)}</dd>
              </div>
            </dl>
            <p>
              Вместе это один необъяснённый остаток по отчёту. Встречные суммы могут погасить друг
              друга.
            </p>
          </>
        )}
        {brokers && (
          <p>
            Вклад счёта учитывает подтверждённые подарки и фактические списания комиссий. Подарки не
            входят в личные пополнения. Поправка для доходности снята, выплаты уже в доходах месяца.
            Ввод и вывод без подарков сверяются с известными переводами по отдельности.
          </p>
        )}
        <Balances rows={check.accounts} />
        {check.accounts.some((a) => !a.broker && moneyTone(a.change) === "positive") &&
          check.accounts.some((a) => !a.broker && moneyTone(a.change) === "negative") && (
            <p>
              Встречные изменения остатков сами по себе не подтверждают перевод. Сверь списание и
              зачисление по обеим выпискам.
            </p>
          )}
        {check.debts.length > 0 && (
          <>
            <h4>Обязательства в капитале</h4>
            <Balances rows={check.debts} />
            <p>
              Погашение со своего счёта уменьшает и деньги, и долг. Исчезновение строки само по себе
              не подтверждает погашение или списание. Сверь выписку или документ о списании.
            </p>
          </>
        )}
        {check.excluded_debts.length > 0 && (
          <>
            <h4>Вне расчёта капитала</h4>
            <Balances rows={check.excluded_debts} />
            <p>
              Если это резерв из собственных денег, он уже в остатках. Освобождение резерва не даёт
              дохода. Учитывается сама покупка один раз.
            </p>
          </>
        )}
        {occurrences(check.gold, (g) => g.name).map(({ row: g, key }) => (
          <div key={key}>
            <h4>Золото · {g.name}</h4>
            <p>
              {g.opening_price_date && g.closing_price_date ? (
                <>
                  Цены на {day(g.opening_price_date)} и {day(g.closing_price_date)}.
                </>
              ) : (
                <>
                  {g.opening_price_date && <>Цена на начало · {day(g.opening_price_date)}.</>}
                  {g.closing_price_date && <>Цена на конец · {day(g.closing_price_date)}.</>}
                  {g.result && <> Нулевой остаток подтверждён историей сделок.</>}
                </>
              )}
              {g.result && g.closing_price_date && <> Итог на {day(g.closing_price_date)}.</>}
              {g.covered_from && g.covered_to && (
                <>
                  {" "}
                  История операций с {day(g.covered_from)} по {day(g.covered_to)}.
                </>
              )}
            </p>
            <dl>
              <div>
                <dt>Стоимость остатка</dt>
                <dd>
                  {money(g.opening)} → {money(g.closing)}
                </dd>
              </div>
              {g.purchases && g.sales && (
                <>
                  <div>
                    <dt>Плюс продажи</dt>
                    <dd>{money(g.sales)}</dd>
                  </div>
                  <div>
                    <dt>Минус покупки</dt>
                    <dd>{money(g.purchases)}</dd>
                  </div>
                  <div>
                    <dt>Отдельные комиссии · справочно</dt>
                    <dd>{moneyText(g.separate_fees, "неизвестны")}</dd>
                  </div>
                </>
              )}
              <div data-total="true">
                <dt>За месяц до отдельных комиссий</dt>
                <dd>{delta(g.result)}</dd>
              </div>
            </dl>
            {g.hint && <p>{g.hint}</p>}
          </div>
        ))}
        {children}
      </div>
    </details>
  );
}
