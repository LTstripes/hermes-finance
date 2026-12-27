import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { listSberCredits, type SberCredit } from "../api/sberIncome";
import type { IncomeEntry } from "../api/types";
import { Button } from "../components/ui";
import { formatDate, formatMoney, formatMoneyDelta } from "../lib/format";
import { fromKopecks, sumMoneyAmounts, toKopecks } from "../lib/money";
import styles from "./SberIncomePanel.module.css";

type Group = {
  title: string;
  payments: SberCredit[];
};

export type SberNetChange = {
  credits: SberCredit[];
  entry: IncomeEntry;
  net: string;
};

type PanelProps = {
  monthId: number;
  incomes: IncomeEntry[];
  readOnly: boolean;
  disabled: boolean;
  onApply: (change: SberNetChange) => void;
};

export const creditLabels = {
  salary: "Зарплата",
  advance: "Аванс",
  vacation: "Отпускные",
  annual_bonus: "Годовая премия",
  bonus: "Обычная премия",
  travel_reimbursement: "Командировочные",
};

function total(payments: SberCredit[]) {
  return sumMoneyAmounts(payments.map((item) => item.net_amount.amount));
}

function breakdown(payments: SberCredit[]) {
  return payments
    .map((item) =>
      [formatDate(item.day), creditLabels[item.kind], formatMoney(item.net_amount.amount)].join(
        " · ",
      ),
    )
    .join(" / ");
}

function Comparison({
  groups,
  credits,
  type,
  monthId,
  incomes,
  readOnly,
  disabled,
  onApply,
}: PanelProps & { groups: Group[]; credits: SberCredit[]; type: "salary" | "bonus" }) {
  const [checked, setChecked] = useState<string[]>([]);
  const available = groups.filter((group) => group.payments.length);
  if (!available.length) return null;
  const title = type === "salary" ? "Зарплата на руки" : "Премии на руки";
  const entries = incomes.filter(
    (row) => row.reporting_month_id === monthId && row.income_type === type,
  );
  const actual = entries.filter((row) => row.actual_fact_origin !== "clone_template_v1");
  const saved = actual.length ? sumMoneyAmounts(actual.map((row) => row.net_amount.amount)) : null;
  const target = actual.length === 1 && entries.length === 1 ? actual[0] : null;
  const chosen = !readOnly && checked.length > 0;
  const selected = chosen ? available.filter((group) => checked.includes(group.title)) : available;
  const net = total(selected.flatMap((group) => group.payments));
  const difference = saved === null ? null : toKopecks(net) - toKopecks(saved);
  return (
    <section className={styles.comparison} aria-label={title}>
      <h4>{title}</h4>
      {available.map(({ title: label, payments }) => (
        <div className={styles.line} key={label}>
          {!readOnly && (
            <input
              id={`sber-${payments[0].kind}`}
              type="checkbox"
              aria-label={label}
              disabled={disabled}
              checked={checked.includes(label)}
              onChange={(event) =>
                setChecked(
                  event.target.checked
                    ? [...checked, label]
                    : checked.filter((name) => name !== label),
                )
              }
            />
          )}
          <span>
            {readOnly ? label : <label htmlFor={`sber-${payments[0].kind}`}>{label}</label>}
            <small>{breakdown(payments)}</small>
          </span>
          <strong>{formatMoney(total(payments))}</strong>
        </div>
      ))}
      <div className={styles.summary}>
        <span>
          {chosen ? "Выбрано" : "В выписке"} <strong>{formatMoney(net)}</strong>
        </span>
        <span>
          Сохранено <strong>{formatMoney(saved)}</strong>
        </span>
        {difference !== null && (
          <span>
            {difference === 0n
              ? "Совпадает"
              : `Разница ${formatMoneyDelta(fromKopecks(difference))}`}
          </span>
        )}
      </div>
      {!readOnly && !target && (
        <small>
          {entries.length > 1
            ? "Есть несколько записей. Сверь их вручную."
            : entries.length
              ? "Сначала проверь и подтверди перенесённую строку."
              : "Записи пока нет. Сверь начисление и налог по расчётному листку. Выписка показывает только сумму на руки."}
        </small>
      )}
      {!readOnly && target && chosen && difference !== 0n && (
        <Button
          size="sm"
          disabled={disabled}
          onClick={() => onApply({ credits, entry: target, net })}
        >
          Заменить и сохранить · {title} · {formatMoney(net)}
        </Button>
      )}
    </section>
  );
}

export function SberIncomePanel(props: PanelProps) {
  const { monthId, readOnly, disabled } = props;
  const query = useQuery({
    queryKey: ["sber-income", monthId],
    queryFn: ({ signal }) => listSberCredits(monthId, signal),
    refetchOnMount: "always",
    gcTime: 0,
  });
  if (query.isError)
    return (
      <p>
        Не удалось сверить доходы Сбера.{" "}
        <Button size="sm" onClick={() => void query.refetch()}>
          Повторить сверку
        </Button>
      </p>
    );
  const credits = query.data;
  if (!credits || query.isFetching) return null;
  const byKind = (...kinds: SberCredit["kind"][]) =>
    credits.filter((row) => kinds.includes(row.kind));
  const travel = byKind("travel_reimbursement");
  return (
    <details key={JSON.stringify(credits)} className={styles.panel} open>
      <summary>Доходы Сбера</summary>
      {!credits.length ? <p>В выписке нет распознанных выплат от работодателя.</p> : null}
      {credits.length > travel.length && (
        <>
          <p>Только поступившие суммы после налога. Проверь, что выписка охватывает весь месяц.</p>
          {!readOnly && (
            <p>
              {disabled
                ? "Дождись сохранения или заверши ручные изменения перед сверкой."
                : "Отметь выплаты для сверки. Замена меняет только сумму на руки, начисление и налог сохранятся."}
            </p>
          )}
          <Comparison
            {...props}
            credits={credits}
            type="salary"
            groups={[
              { title: "Зарплата и аванс", payments: byKind("salary", "advance") },
              { title: creditLabels.vacation, payments: byKind("vacation") },
            ]}
          />
          <Comparison
            {...props}
            credits={credits}
            type="bonus"
            groups={[
              { title: creditLabels.annual_bonus, payments: byKind("annual_bonus") },
              { title: creditLabels.bonus, payments: byKind("bonus") },
            ]}
          />
        </>
      )}
      {!!travel.length && (
        <p>
          Командировочные · {formatMoney(total(travel))} · только для справки
          <small>{breakdown(travel)}</small>
        </p>
      )}
    </details>
  );
}
