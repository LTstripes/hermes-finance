import { useState } from "react";
import type { PendingDecision, PreviewRow } from "../../api/spending";
import { Button } from "../../components/ui";
import sheet from "../ReportSheet.module.css";
import styles from "./Spending.module.css";
import { PreviewRowText } from "./SpendingExceptions";

function identity(row: PreviewRow) {
  return `${row.fingerprint}:${row.ordinal}`;
}

const answers = {
  accept: "Принять в расходы",
  exclude: "Исключить",
  defer: "Отложить",
} as const;

export function PendingPayments({
  items,
  disabled,
  saved = false,
  onChoose,
}: {
  items: PreviewRow[];
  disabled: boolean;
  saved?: boolean;
  onChoose: (decisions: PendingDecision[]) => void;
}) {
  const [checked, setChecked] = useState<string[]>([]);
  const picked = items.filter((row) => checked.includes(identity(row)));
  function decide(action: PendingDecision["action"]) {
    if (disabled || !picked.length) return;
    setChecked([]);
    onChoose(picked.map(({ fingerprint, ordinal }) => ({ fingerprint, ordinal, action })));
  }
  return (
    <fieldset className={styles.group} disabled={disabled}>
      <legend>Платежи в обработке · {items.length}</legend>
      <p className={sheet.muted}>
        Отметь проверенные операции. Отложенные платежи входят в предварительный итог и мешают
        принять дневник в отчёт. Исключение сохранится и после проведения той же операции. Статус
        банка не изменится.
      </p>
      {items.length > 1 && (
        <label>
          <input
            type="checkbox"
            checked={picked.length === items.length}
            onChange={(e) => setChecked(e.target.checked ? items.map(identity) : [])}
          />{" "}
          Выбрать все платежи в обработке
        </label>
      )}
      <ul>
        {items.map((row) => {
          const key = identity(row);
          return (
            <li key={key}>
              <label>
                <input
                  type="checkbox"
                  checked={checked.includes(key)}
                  onChange={(e) =>
                    setChecked(
                      e.target.checked ? [...checked, key] : checked.filter((x) => x !== key),
                    )
                  }
                />{" "}
                <PreviewRowText row={row} /> ·{" "}
                <strong>
                  {row.pending_decision === "accept"
                    ? "Принят"
                    : row.pending_decision === "exclude"
                      ? "Исключён"
                      : "Отложен"}
                </strong>
              </label>
            </li>
          );
        })}
      </ul>
      <div className={styles.actions}>
        Выбрано {picked.length}
        {(Object.keys(answers) as PendingDecision["action"][]).map((action) => (
          <Button key={action} disabled={!picked.length || disabled} onClick={() => decide(action)}>
            {answers[action]}
          </Button>
        ))}
      </div>
      <small>
        {saved
          ? "Решение сохранится в дневнике сразу. Уже принятый отчёт останется прежним."
          : "Проверь итог перед применением выписки. Решения действуют только для этих операций."}
      </small>
    </fieldset>
  );
}
