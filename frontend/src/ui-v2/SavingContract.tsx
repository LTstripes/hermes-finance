import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { createPortal } from "react-dom";
import { apiRequest, formatApiError } from "../api/client";
import styles from "./OwnerReference.module.css";

const purpose = {
  unknown: "Без назначения",
  goal: "Целевые деньги",
  liquid_reserve: "Доступный резерв",
  restricted_reserve: "Резерв с ограничением",
  obligation: "Под обязательство",
};
const access = { unknown: "Доступ не указан", immediate: "Сразу", restricted: "С ограничением" };
const kinds = { unknown: "Срок неизвестен", fixed: "Срочный вклад", open: "Без срока" };
const change = {
  confirm: "Уточнение условий",
  continue: "Продление",
  replace: "Новый договор",
  redeem: "Погашение",
};
const early = {
  unknown: "Пока неизвестно",
  on_demand: "Без потери процентов",
  rate_loss: "С потерей процентов",
  prohibited: "Не предусмотрено",
};
const source = { owner: "Мои данные", statement: "Выписка", agreement: "Договор" };
type Terms = {
  purpose: keyof typeof purpose;
  access: keyof typeof access;
  term_kind: keyof typeof kinds;
  end_date: string | null;
  start_date: string | null;
  source: keyof typeof source;
  rate_bps: number | null;
  early_exit: keyof typeof early;
  change: keyof typeof change;
  obligation_kopecks: number | null;
  returned_kopecks: number | null;
  interest_kopecks: number | null;
  reused_kopecks: number | null;
  added_kopecks: number | null;
  effective_on: string;
};
type Row = {
  account_id: number;
  deposit_id: number;
  state: string;
  terms: Terms | null;
  id: number | null;
  free_after_obligation_kopecks: number | null;
  rollover_matches: boolean | null;
  upcoming: boolean;
};
type Report = {
  as_of: string;
  records: Row[];
  groups: { purpose: Terms["purpose"]; access: Terms["access"]; balance_kopecks: number }[];
};
export function useTerms(monthId: number, enabled: boolean) {
  return useQuery({
    queryKey: ["saving-terms", monthId],
    queryFn: ({ signal }) =>
      apiRequest<Report>("/api/owner-reference/savings/" + monthId, { signal }),
    retry: false,
    enabled,
  });
}
function money(n: number) {
  return (n / 100).toLocaleString("ru-RU", { maximumFractionDigits: 2 }) + " ₽";
}
function minor(value: FormDataEntryValue | null) {
  if (!value) return null;
  const raw = String(value).trim().replace(",", ".");
  if (!/^\d{1,12}(\.\d{1,2})?$/.test(raw))
    throw new Error("Проверь сумму и ставку. Допустимы две цифры после запятой.");
  const [whole, part = ""] = raw.split(".");
  return Number(whole + part.padEnd(2, "0"));
}
function field(name: string, label: string, value: number | null | undefined) {
  return (
    <label>
      {label}
      <input
        name={name}
        inputMode="decimal"
        defaultValue={value == null ? "" : (value / 100).toFixed(2)}
      />
    </label>
  );
}
function options(o: Record<string, string>) {
  return Object.entries(o).map(([v, t]) => (
    <option key={v} value={v}>
      {t}
    </option>
  ));
}
export function SavingTotals({ data }: { data?: Report }) {
  const groups = data?.groups?.filter((g) => g.purpose !== "unknown");
  if (!groups?.length) return null;
  return (
    <div className={styles.compact}>
      {groups.map((g) => (
        <div key={g.purpose + g.access}>
          {purpose[g.purpose]} · {access[g.access]} · {money(g.balance_kopecks)}
        </div>
      ))}
    </div>
  );
}
export function SavingContract({
  data,
  deposit,
  name,
}: {
  data?: Report;
  deposit: number;
  name: string;
}) {
  const row = data?.records?.find((i) => i.deposit_id === deposit);
  const dialog = useRef<HTMLDialogElement>(null);
  const client = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [activity, setActivity] = useState("confirm");
  const [kind, setKind] = useState("unknown");
  const [goal, setGoal] = useState("unknown");
  if (!data || !row) return null;
  if (row.state === "multiple") return <small>Нужно уточнить связь договоров</small>;
  const t = row.terms;
  const savedAction = t?.effective_on === data.as_of ? t.change : "confirm";
  const replacing = savedAction === "replace";
  const a =
    (activity === "replace" && !replacing) ||
    row.state === "check_rollover" ||
    row.state === "redeemed"
      ? null
      : t;
  const same = a?.effective_on === data.as_of;
  function reset(v: string) {
    setActivity(v);
    setKind(
      (v === "replace" && !replacing) || row?.state === "check_rollover"
        ? "unknown"
        : (t?.term_kind ?? "unknown"),
    );
    setGoal(t?.purpose ?? "unknown");
    setError("");
  }
  const deadline = t?.end_date?.split("-").reverse().join(".");
  return (
    <>
      <button
        className={styles.link}
        type="button"
        onClick={() => {
          reset(savedAction);
          setEditing(true);
          dialog.current?.showModal();
        }}
      >
        {t
          ? row.state === "check_rollover"
            ? "Срок прошёл · уточнить"
            : row.state === "redeemed"
              ? "Погашен · проверить остаток"
              : purpose[t.purpose] +
                " · " +
                (deadline
                  ? (row.state === "ending" || row.upcoming ? "скоро до " : "до ") + deadline
                  : kinds[t.term_kind])
          : "Назначение и срок"}
      </button>
      {row.free_after_obligation_kopecks != null && (
        <small>После обязательства {money(row.free_after_obligation_kopecks)}</small>
      )}
      {row.rollover_matches != null && (
        <small>{row.rollover_matches ? "Перенос сходится" : "Суммы переноса расходятся"}</small>
      )}
      {replacing && t?.interest_kopecks != null && (
        <small>
          Проценты прежнего договора {money(t.interest_kopecks)}. Перенос повторного дохода не
          создаёт.
        </small>
      )}
      {createPortal(
        <dialog
          ref={dialog}
          className={styles.dialog}
          aria-label={"Условия " + name}
          onClose={() => setEditing(false)}
        >
          {editing && (
            <form
              className={styles.content}
              onSubmit={async (e) => {
                e.preventDefault();
                e.stopPropagation();
                if (busy) return;
                setError("");
                setBusy(true);
                try {
                  const v = new FormData(e.currentTarget);
                  const terms = {
                    effective_on: data.as_of,
                    purpose: goal,
                    access: v.get("access"),
                    term_kind: kind,
                    start_date: v.get("start_date") || null,
                    end_date: v.get("end_date") || null,
                    rate_bps: minor(v.get("rate")),
                    early_exit: v.get("early"),
                    change: activity,
                    source: v.get("source"),
                    obligation_kopecks: minor(v.get("obligation")),
                    returned_kopecks: minor(v.get("returned")),
                    interest_kopecks: minor(v.get("interest")),
                    reused_kopecks: minor(v.get("reused")),
                    added_kopecks: minor(v.get("added")),
                  };
                  await apiRequest("/api/owner-reference/savings/accounts/" + row.account_id, {
                    method: "PUT",
                    body: { terms, previous_id: row.id, confirmed: true },
                  });
                  await client.invalidateQueries({ queryKey: ["saving-terms"] });
                  dialog.current?.close();
                } catch (e) {
                  setError(formatApiError(e));
                } finally {
                  setBusy(false);
                }
              }}
            >
              <h3>{name}</h3>
              <p>
                Условия на {data.as_of.split("-").reverse().join(".")}. Баланс, операции и закрытый
                отчёт сохранятся.
              </p>
              {t && (
                <label>
                  Действие{" "}
                  <select value={activity} onChange={(e) => reset(e.target.value)}>
                    {options(change)}
                  </select>
                </label>
              )}
              <div className={styles.fields} key={activity}>
                <label>
                  Назначение
                  <select value={goal} onChange={(e) => setGoal(e.target.value)}>
                    {options(purpose)}
                  </select>
                </label>
                <label>
                  Доступ к деньгам
                  <select name="access" defaultValue={a?.access ?? "unknown"}>
                    {options(access)}
                  </select>
                </label>
                <label>
                  Срок
                  <select value={kind} onChange={(e) => setKind(e.target.value)}>
                    {options(kinds)}
                  </select>
                </label>
                {kind === "fixed" && (
                  <label>
                    Дата окончания
                    <input type="date" name="end_date" required defaultValue={a?.end_date ?? ""} />
                  </label>
                )}
                <label>
                  Начало, если известно
                  <input
                    type="date"
                    name="start_date"
                    max={data.as_of}
                    defaultValue={a?.start_date ?? ""}
                  />
                </label>
                {field("rate", "Ставка, % годовых", a?.rate_bps)}
                <label>
                  Досрочное снятие
                  <select name="early" defaultValue={a?.early_exit ?? "unknown"}>
                    {options(early)}
                  </select>
                </label>
                <label>
                  Источник
                  <select name="source" defaultValue={a?.source ?? "owner"}>
                    {options(source)}
                  </select>
                </label>
                {goal === "obligation" &&
                  field(
                    "obligation",
                    "Сверено под обязательство, ₽",
                    same ? a?.obligation_kopecks : null,
                  )}
                {activity === "replace" && (
                  <>
                    {field(
                      "returned",
                      "Возвращено тело, ₽",
                      replacing ? t?.returned_kopecks : null,
                    )}
                    {field("interest", "Проценты, ₽", replacing ? t?.interest_kopecks : null)}
                    {field(
                      "reused",
                      "Из прежних сбережений, ₽",
                      replacing ? t?.reused_kopecks : null,
                    )}
                    {field("added", "Новые деньги, ₽", replacing ? t?.added_kopecks : null)}
                  </>
                )}
              </div>
              {error && <p role="alert">{error}</p>}
              <div className={styles.actions}>
                <button disabled={busy} type="submit">
                  Подтвердить условия
                </button>
                <button type="button" disabled={busy} onClick={() => dialog.current?.close()}>
                  Отмена
                </button>
              </div>
            </form>
          )}
        </dialog>,
        document.body,
      )}
    </>
  );
}
