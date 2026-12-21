import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { apiRequest, ApiClientError } from "../api/client";
import { flowsPath, type FlowPreview } from "../api/flowReview";
import { fromKopecks, normalizeMoneyInput, toKopecks } from "../lib/money";
import { formatMoney, formatDate } from "../lib/format";
import styles from "./UiV2CapitalPerformance.module.css";

export function minorText(value: string | null, currency = "RUB") {
  return value === null
    ? "—"
    : formatMoney(fromKopecks(BigInt(value)), { currency: currency === "RUB" ? "₽" : currency });
}
export function minorInput(value: string) {
  const money = normalizeMoneyInput(value);
  return money && !money.startsWith("-") ? toKopecks(money).toString() : null;
}

const reasons: Record<string, string> = {
  closed_reporting_month_requires_reopen: "Сначала снова открой затронутый месяц.",
  historical_membership_not_continuously_included:
    "Проверь историю участия счёта с даты первого снимка.",
  money_disposition_unresolved:
    "В документе остались неразобранные движения. Проверь их при сверке выписки.",
  source_range_gap:
    "Выписка не охватывает весь период. Добавь недостающий документ или сократи период.",
  legacy_cash_or_transfer_overlap: "Сверь выписку с ручными движениями в журнале.",
  in_kind_boundary_exposure: "Есть перенос бумаг. Для него нужна отдельная оценка.",
  zero_owner_cash_crossings_unconfirmed: "Если пересечений не было, подтверди это отдельно.",
  zero_owner_cash_crossings_conflicts:
    "В документе есть движения. Проверь их и сними отметку об отсутствии операций.",
  overlapping_cash_coverage: "Даты пересекаются с уже принятым периодом. Выбери только пробел.",
  already_confirmed: "Эти факты уже подтверждены.",
  observation_difference:
    "Разница оценок расходится с суммой потоков за день. Проверь исходные значения.",
  bank_link_changed: "Банковская строка недоступна или уже связана. Обнови сверку.",
  roster_conflict:
    "Выбор противоречит существующим подтверждениям. Сверь историю отдельно для каждого счёта.",
  roster_changed: "Состав счетов изменился. Обнови сверку.",
  balance_mismatch: "Итоговый остаток расходится с суммой операций в выписке. Проверь документ.",
  ineffective_funding: "У пополнения изменился источник. Заново сверь документ.",
  payment_changed: "Выплата изменилась. Перечитай сведения и выбери её заново.",
  invalid_route: "Проверь вид выплаты и действующее правило.",
  rule_scope: "Проверь выбранные счета и дату начала.",
  allocation_overflow:
    "Распределение превышает полученную сумму или сумму подтверждающей операции.",
  rule_order:
    "Уже есть правило на эту или более позднюю дату. Выбери дату после последней настройки.",
};
function failure(code: string) {
  return reasons[code] ?? "Проверь сведения в исходной выписке и перечитай данные.";
}

export function ReviewDecision({
  change,
  children,
  onSuccess,
  path = flowsPath,
  disabled = false,
}: {
  change: object | null;
  children: React.ReactNode;
  onSuccess?: () => void;
  path?: string;
  disabled?: boolean;
}) {
  const client = useQueryClient();
  const key = JSON.stringify(change);
  const [preview, setPreview] = useState<{ key: string; data: FlowPreview } | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const locked = useRef(false);
  const plan = preview?.key === key ? preview.data : null;
  useEffect(() => {
    if (!plan) return;
    const guard = (event: BeforeUnloadEvent) => {
      event.preventDefault();
    };
    window.addEventListener("beforeunload", guard);
    return () => window.removeEventListener("beforeunload", guard);
  }, [plan]);
  async function refresh(strict = false) {
    const income =
      change &&
      "kind" in change &&
      (change.kind === "allocation" ||
        change.kind === "release_purchase" ||
        change.kind === "rule");
    if (income)
      return client.invalidateQueries({ queryKey: ["income-routes"] }, { throwOnError: strict });
    await Promise.all([
      client.invalidateQueries({ queryKey: ["flow-review"] }, { throwOnError: strict }),
      client.invalidateQueries({ predicate: (q) => q.queryKey[0] !== "flow-review" }),
    ]);
  }
  async function run() {
    if (locked.current || !change || disabled) return;
    locked.current = true;
    setBusy(true);
    setNotice("");
    try {
      if (!plan) {
        const data = await apiRequest<FlowPreview>(`${path}/preview`, {
          method: "POST",
          body: change,
        });
        setPreview({ key, data });
      } else {
        const saved = await apiRequest<{ saved: boolean }>(`${path}/apply`, {
          method: "POST",
          body: { change, attested: true, confirmation_digest: plan.confirmation_digest },
        });
        setPreview(null);
        await refresh(true);
        if (!saved.saved) throw new Error("readback");
        setNotice("Сохранено и проверено.");
        onSuccess?.();
      }
    } catch (error) {
      setPreview(null);
      if (plan) {
        setNotice(
          error instanceof ApiClientError && error.status === 409
            ? "Данные изменились. Обнови сверку и проверь изменения заново."
            : "Не удалось проверить сохранение. Перечитай данные перед повтором.",
        );
        await refresh();
      } else {
        setNotice(
          error instanceof ApiClientError
            ? failure(error.message)
            : "Предпросмотр недоступен. Повтори проверку.",
        );
      }
    } finally {
      locked.current = false;
      setBusy(false);
    }
  }
  return (
    <div className={styles.preparation}>
      {plan && (
        <>
          {plan.lines?.map((l) => (
            <p key={l.flow_id}>
              {formatDate(l.day)} · {l.direction === "contribution" ? "Пополнение" : "Вывод"}{" "}
              {minorText(l.amount_kopecks)} ·{" "}
              {l.role === "unresolved"
                ? "снять подтверждение"
                : l.bank
                  ? `связать с банковской операцией за ${formatDate(l.bank.day)} · ${l.bank.purpose}`
                  : "внешний поток по документу"}
            </p>
          ))}
          {plan.count !== undefined && (
            <p>Движений по выписке за выбранный интервал — {plan.count}.</p>
          )}
          {plan.blockers.length ? (
            <div role="alert">{[...new Set(plan.blockers.map(failure))].join(" ")}</div>
          ) : (
            <div>{children}</div>
          )}
        </>
      )}
      <div className={styles.actionRow}>
        {!plan?.blockers.length ? (
          <button
            className={styles.inlineButton}
            type="button"
            disabled={disabled || !change || busy}
            onClick={() => void run()}
          >
            {busy ? "Проверяем…" : plan ? "Подтвердить и сохранить" : "Предпросмотр"}
          </button>
        ) : null}
        {plan && (
          <button
            className={styles.inlineButton}
            type="button"
            disabled={busy}
            onClick={() => setPreview(null)}
          >
            Отмена
          </button>
        )}
      </div>
      {notice && <p role="status">{notice}</p>}
    </div>
  );
}
