import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import {
  type IncomeRoutes,
  type Payment,
  getIncomeRoutes,
  getSavingsAtDate,
} from "../api/incomeRoutes";
import { formatDate } from "../lib/format";
import { fromKopecks } from "../lib/money";
import { ReviewDecision, minorInput, minorText } from "./ReviewDecision";
import styles from "./UiV2CapitalPerformance.module.css";

const labels: Record<string, string> = {
  coupon: "Купон",
  dividend: "Дивиденды",
  interest: "Проценты",
  other: "Прочий доход",
  broker_money: "Принятая операция брокера",
  statement: "Принятая выписка",
  manual: "Запись владельца",
  bank_schedule: "Капитализация по выписке банка",
  deposit_interest: "Полученные проценты по счёту",
  income_entry: "Учтено в доходах",
  unresolved: "Проверь источник поступления",
  rule: "Действует правило",
  owner: "Распределение владельца",
  stale: "Нужна новая сверка распределения",
  unknown: "Назначение неизвестно",
};

function Reserve({ monthId }: { monthId: number }) {
  const query = useQuery({
    queryKey: ["income-reserve", monthId],
    queryFn: ({ signal }) => getSavingsAtDate(monthId, signal),
    retry: false,
  });
  const data = query.data;
  let known = 0n;
  let partial = false;
  let evidence = false;
  for (const row of data?.records ?? []) {
    if (row.purpose === "unknown" || row.access === "unknown") {
      partial = true;
      continue;
    }
    if (row.access !== "immediate" || !["obligation", "liquid_reserve"].includes(row.purpose))
      continue;
    const free =
      row.purpose === "obligation" ? row.free_after_obligation_kopecks : row.balance_kopecks;
    if (free === null || !Number.isSafeInteger(free)) partial = true;
    else {
      known += BigInt(free);
      evidence = true;
    }
  }
  return (
    <div className={styles.metricCard}>
      <strong>Доступный резерв {data?.as_of && `на ${formatDate(data.as_of)}`}</strong>
      {query.isPending ? (
        <p>Проверяем остатки…</p>
      ) : !data?.as_of || !data.records.length || query.isError || (partial && !evidence) ? (
        <p>Нет подтверждённого остатка.</p>
      ) : (
        <p>
          {partial ? "Известно " : ""}
          {minorText(known.toString())}
          {partial && " · часть остатка неизвестна"}
        </p>
      )}
      <p>
        Учитываем только доступные сразу средства после обязательств. В резерве могут быть и деньги
        из выплат. Эти суммы не складываются.{" "}
        <Link to={`/v2/close?month=${monthId}&panel=assets`}>Проверить активы</Link>
      </p>
    </div>
  );
}

function Rule({ data }: { data: IncomeRoutes }) {
  const [ids, setIds] = useState<number[]>([]);
  const [date, setDate] = useState("");
  const [disable, setDisable] = useState(false);
  const names = (values: number[]) =>
    data.accounts
      .filter((a) => values.includes(a.account_id))
      .map((a) => a.name)
      .join(", ");
  const latest = data.rules.at(-1);
  if (!data.accounts.length) return <p>Для правила нужен брокерский счёт или ИИС.</p>;
  return (
    <details className={styles.compositionBlock}>
      <summary>Правило реинвестирования · {latest ? "история и изменение" : "настроить"}</summary>
      <p>
        Все принятые дивиденды и купоны выбранных счетов после удержаний будут предназначены для
        реинвестирования. Это назначение денег. Покупку нужно подтвердить отдельно. Правило не
        меняет доход, остатки или доходность.
      </p>
      {data.rules.map((r) => (
        <p key={r.effective_from}>
          С {formatDate(r.effective_from)} ·{" "}
          {names(r.account_ids) || (!r.changed ? "отключено" : "нет действующих счетов")}
          {r.changed && " · проверь состав"}
        </p>
      ))}
      <div className={styles.preparation}>
        <label>
          Действует с<input type="date" value={date} onChange={(e) => setDate(e.target.value)} />
        </label>
        {latest && (
          <label>
            <input
              type="checkbox"
              checked={disable}
              onChange={(e) => setDisable(e.target.checked)}
            />
            Отключить правило с этой даты
          </label>
        )}
        {!disable &&
          data.accounts.map((a) => (
            <label key={a.account_id}>
              <input
                type="checkbox"
                checked={ids.includes(a.account_id)}
                onChange={(e) =>
                  setIds(
                    e.target.checked
                      ? [...ids, a.account_id]
                      : ids.filter((i) => i !== a.account_id),
                  )
                }
              />
              {a.name} · {a.account_type === "iis" ? "ИИС" : "Брокерский"}
              {a.status === "hidden" && " · скрыт"}
            </label>
          ))}
        {latest && date && date <= latest.effective_from && (
          <p role="alert">
            Выбери дату после {formatDate(latest.effective_from)}. Разовое исключение доступно у
            самой выплаты.
          </p>
        )}
        <ReviewDecision
          change={
            date && (!latest || date > latest.effective_from) && (ids.length || disable)
              ? { kind: "rule", effective_from: date, account_ids: disable ? [] : ids }
              : null
          }
        >
          С {date && formatDate(date)}{" "}
          {disable
            ? "отключить правило"
            : `направлять на реинвестирование дивиденды и купоны по счетам · ${names(ids)}`}
          . Сохранятся предыдущие периоды и разовые решения.
        </ReviewDecision>
      </div>
    </details>
  );
}

const fields = {
  purchased_kopecks: "Из выплаты на эту покупку",
  capitalized_kopecks: "Капитализировано",
  to_card_kopecks: "Переведено на свой счёт или карту",
  spent_kopecks: "Потрачено",
  available_kopecks: "Доступно для расходования",
};
const keys = Object.keys(fields) as (keyof typeof fields)[];
function Allocation({ item, monthId }: { item: Payment; monthId: number }) {
  const [follow, setFollow] = useState(
    Boolean(item.rule_from) && (item.allocation?.follow_rule ?? true),
  );
  const [trade, setTrade] = useState(item.allocation?.purchase_key ?? "");
  const [values, setValues] = useState(() =>
    Object.fromEntries(
      keys.map((k) => [
        k,
        item.allocation && item.allocation[k] !== "0"
          ? fromKopecks(BigInt(item.allocation[k]))
          : "",
      ]),
    ),
  );
  const amounts = Object.fromEntries(keys.map((k) => [k, values[k] ? minorInput(values[k]) : "0"]));
  const remainder =
    BigInt(item.received_kopecks) -
    Object.values(amounts).reduce<bigint>((sum, s) => sum + BigInt(s ?? "0"), 0n);
  const valid =
    Object.values(amounts).every((v) => v !== null) &&
    remainder >= 0n &&
    Boolean(trade) === (amounts.purchased_kopecks !== "0");
  return (
    <div className={styles.preparation}>
      <p>
        Укажи каждую часть выплаты один раз. Пустые поля означают ноль. Перевод между своими счетами
        повторно в доход не попадает.
      </p>
      {item.purchases.length > 0 && (
        <label>
          Подтверждённая покупка в этом месяце
          <select
            value={trade}
            onChange={(e) => {
              setTrade(e.target.value);
              setValues({ ...values, purchased_kopecks: "" });
            }}
          >
            <option value="">Без связи с покупкой</option>
            {item.purchases.map((p) => (
              <option key={p.purchase_key} value={p.purchase_key}>
                {formatDate(p.day)} · {p.instrument_name} · до {minorText(p.remaining_kopecks)}
              </option>
            ))}
          </select>
        </label>
      )}
      {item.rule_from && !item.purchases.length && (
        <p>Покупок с подтверждённым списанием после выплаты на этом счёте за месяц не найдено.</p>
      )}
      <div className={styles.metricGrid}>
        {keys.map((k) =>
          (k === "purchased_kopecks" && !trade) ||
          (k === "capitalized_kopecks" && item.kind !== "interest") ? null : (
            <label key={k}>
              {fields[k]}, ₽
              <input
                inputMode="decimal"
                value={values[k]}
                onChange={(e) => setValues({ ...values, [k]: e.target.value })}
              />
            </label>
          ),
        )}
      </div>
      {item.rule_from && (
        <label>
          <input type="checkbox" checked={follow} onChange={(e) => setFollow(e.target.checked)} />
          Оставить покупку и нераспределённую часть в сумме по правилу
        </label>
      )}
      {valid ? (
        <p>
          {follow ? "Осталось на реинвестирование" : "Неизвестно"} ·{" "}
          {minorText(remainder.toString())}
        </p>
      ) : (
        <p role="alert">
          Проверь суммы. Укажи долю для выбранной покупки и уложись в сумму выплаты.
        </p>
      )}
      <ReviewDecision
        change={
          valid
            ? {
                kind: "allocation",
                month_id: monthId,
                income_key: item.income_key,
                allocation_id: item.allocation_id,
                follow_rule: follow,
                purchase_key: trade || null,
                ...amounts,
              }
            : null
        }
      >
        Подтверждаю распределение только этой выплаты {minorText(item.received_kopecks)}.{" "}
        {trade && "Указанная часть покупки оплачена из этой выплаты."} Новых операций не появится.
      </ReviewDecision>
    </div>
  );
}

function Contents({ monthId }: { monthId: number }) {
  const query = useQuery({
    queryKey: ["income-routes", monthId],
    queryFn: ({ signal }) => getIncomeRoutes(monthId, signal),
    retry: false,
  });
  const data = query.data;
  if (query.isPending) return <p role="status">Сверяем назначения выплат…</p>;
  if (query.isError || !data || data.month_id !== monthId || !data.balanced)
    return (
      <p role="alert">
        Не удалось сверить суммы.{" "}
        <button type="button" onClick={() => void query.refetch()}>
          Проверить снова
        </button>
      </p>
    );
  const total = data.totals;
  return (
    <div className={styles.summary}>
      <div className={styles.metricGrid}>
        <div className={styles.metricCard}>
          <strong>Получено после удержаний · {minorText(total.received_kopecks)}</strong>
          <p>По правилу на реинвестирование · {minorText(total.by_rule_kopecks)}</p>
          <p>Из них подтверждено покупками · {minorText(total.purchase_within_rule_kopecks)}</p>
          <p>Покупки вне правила · {minorText(total.purchase_outside_rule_kopecks)}</p>
          <p>Капитализировано · {minorText(total.capitalized_kopecks)}</p>
          <p>На свой счёт или карту · {minorText(total.to_card_kopecks)}</p>
          <p>Потрачено · {minorText(total.spent_kopecks)}</p>
          <p>Доступно из выплат · {minorText(total.available_kopecks)}</p>
          <p>Назначение неизвестно · {minorText(total.unknown_kopecks)}</p>
          <p>
            В распределённых суммах подтверждено операциями ·{" "}
            {minorText(total.confirmed_operations_kopecks)}
          </p>
        </div>
        <Reserve monthId={monthId} />
      </div>
      <Rule key={JSON.stringify(data.rules)} data={data} />
      {data.payments.map((p) => (
        <details
          key={JSON.stringify([
            p.income_key,
            p.allocation_id,
            p.rule_from,
            p.purchases,
            p.payment_basis,
            p.allocation_basis,
            p.received_kopecks,
          ])}
          className={styles.compositionBlock}
        >
          <summary>
            {p.day ? formatDate(p.day) : data.period} · {labels[p.kind]} ·{" "}
            {p.instrument_name ?? p.account_name ?? "Выплата"} · {minorText(p.received_kopecks)}
            {p.allocation_basis === "stale" && " · проверь распределение"}
          </summary>
          {p.allocation_basis === "stale" && (
            <p role="alert">
              {p.allocation
                ? "Подтверждение банка изменилось. Указанные тобой суммы сохранены. Сверь их с выпиской и подтверди распределение."
                : "Изменились данные выплаты или покупки. Прежнее распределение временно не учитывается. Проверь основание и укажи суммы заново."}
            </p>
          )}
          <p>
            {p.account_name} · {labels[p.payment_basis]} · {labels[p.allocation_basis]}
          </p>
          {p.rule_from && (
            <p>
              По правилу от {formatDate(p.rule_from)} · {minorText(p.by_rule_kopecks)}, из них
              куплено на {minorText(p.purchase_within_rule_kopecks)}
            </p>
          )}
          <p>Неизвестно · {minorText(p.unknown_kopecks)}</p>
          {p.stale_purchase_kopecks && (
            <details>
              <summary>
                Снять прежнюю связь с покупкой · {minorText(p.stale_purchase_kopecks)}
              </summary>
              <p>
                Эта доля покупки пока недоступна другим выплатам. Снятие связи освободит её и
                сохранит исходные операции.
              </p>
              <ReviewDecision
                change={{
                  kind: "release_purchase",
                  month_id: monthId,
                  income_key: p.income_key,
                  allocation_id: p.allocation_id,
                }}
              >
                Снять связь на {minorText(p.stale_purchase_kopecks)}. Основание выплаты нужно
                проверить отдельно.
              </ReviewDecision>
            </details>
          )}
          {p.payment_basis !== "unresolved" && <Allocation item={p} monthId={monthId} />}
        </details>
      ))}
    </div>
  );
}

export function IncomeRoutesPanel({ monthId }: { monthId: number }) {
  const [open, setOpen] = useState(false);
  return (
    <details
      className={styles.compositionBlock}
      open={open}
      onToggle={(e) => setOpen(e.currentTarget.open)}
    >
      <summary>Распределение выплат и правило реинвестирования</summary>
      {open && <Contents key={monthId} monthId={monthId} />}
    </details>
  );
}
