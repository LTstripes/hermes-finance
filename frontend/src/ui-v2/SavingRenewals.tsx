import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { apiRequest, formatApiError } from "../api/client";
import { Button } from "../components/ui";
import { formatDate, formatMoney, formatPercent } from "../lib/format";
import styles from "./OwnerReference.module.css";
import ui from "./SavingRenewals.module.css";
import type { MonthEditorContext } from "./UiV2MonthEditorPage";

const parts = {
  returned: "Вернулось тело",
  interest: "Получены проценты",
  opening: "Сумма открытия",
  principal_used: "Из прежней суммы",
  interest_used: "Из процентов",
  other: "Из других накоплений",
  fresh: "Новые деньги",
  withdrawn: "Изъято на другие цели",
};
const sources = { agreement: "Договор", statement: "Выписка", screenshot: "Снимок экрана" };
const missing: Record<string, string> = {
  ...parts,
  rate: "Ставка",
  returned_on: "Дата возврата",
  maturity: "Срок",
};
const legNames = {
  opening: "Открытие",
  bridge: "Списание с промежуточного счёта",
  principal: "Возврат",
  interest: "Проценты",
};
type Key = keyof typeof legNames;
type Part = keyof typeof parts;
type Terms = {
  id: number;
  opened: string | null;
  maturity: string | null;
  rate: string | null;
  redeemed: boolean;
  kind: string;
};
type Account = {
  id: number;
  name: string;
  terms: Terms | null;
  last_closed: { day: string; kind: string; amount: string; rate: string } | null;
  kind: string;
  status: string;
  snapshots: { kind: string; amount: string; rate: string; interest: string }[];
};
type Leg = {
  key: string;
  kind: string;
  suffix: string;
  contract_hint?: string | null;
  booked: string;
  started: string | null;
  maturity: string | null;
  amount: string;
  account_key: string;
  account_id: number | null;
  ordinal: number;
  occurrences: number;
  reserved_by: number | null;
};
type Item = {
  previous_id: number;
  target_id: number;
  kind: string;
  source: keyof typeof sources;
  reference: string;
  opened: string;
  maturity: string | null;
  rate: string | null;
  returned_on: string | null;
  legs: Partial<Record<Key, Leg>>;
  missing: string[];
  amounts: Record<Part | "remaining" | "unallocated", string | null>;
  previous_terms: Terms | null;
  prior_difference: string | null;
};
type Saved = Item & {
  id: number;
  terms_id: number;
  receipt: string;
  stale: boolean;
  parent_id: number | null;
};
type Report = {
  month_id: number;
  start: string;
  end: string;
  editable: boolean;
  accounts: Account[];
  history: Saved[];
  legs: Leg[];
  suggestions: { opening: string; bridge: string; principal: string[]; interest: string[] }[];
  context: string;
};
type Proposal = { item: Item; token: string; month_id: number };
type Draft = Record<string, string>;
type Props = { context: MonthEditorContext; disabled: boolean };
const roles = Object.keys(legNames) as Key[];
const amounts = Object.keys(parts) as Part[];
const rate = (value: string | null) => formatPercent(value, { digits: 2 });
function oldTerms(t: Terms) {
  return [
    t.opened && `с ${formatDate(t.opened)}`,
    t.maturity && `до ${formatDate(t.maturity)}`,
    t.rate && rate(t.rate),
  ]
    .filter(Boolean)
    .join(" · ");
}
function legLabel(leg: Leg, alternatives: Leg[] = []) {
  return [
    formatDate(leg.booked),
    formatMoney(leg.amount),
    "счёт ··" + leg.suffix,
    leg.contract_hint ? "договор ··" + leg.contract_hint : "",
    leg.started ? "от " + formatDate(leg.started) : "",
    leg.maturity ? "до " + formatDate(leg.maturity) : "",

    alternatives.some(
      (other) =>
        other.key !== leg.key &&
        other.suffix === leg.suffix &&
        other.booked === leg.booked &&
        other.amount === leg.amount &&
        other.contract_hint === leg.contract_hint &&
        other.started === leg.started &&
        other.ordinal === leg.ordinal,
    )
      ? "метка " + leg.key.slice(0, 6)
      : "",
    leg.occurrences > 1 ? `строка ${leg.ordinal} из ${leg.occurrences}` : "",
  ]
    .filter(Boolean)
    .join(" · ");
}

function Summary({ item, accounts }: { item: Item; accounts: Account[] }) {
  const name = (id: number) => accounts.find((a) => a.id === id)?.name ?? "Прежний счёт";
  const a = item.amounts;
  return (
    <div className={styles.content}>
      <p>
        <b>
          {name(item.previous_id)}
          {item.previous_id === item.target_id ? " · новый договор" : ` → ${name(item.target_id)}`}
        </b>{" "}
        · {sources[item.source]} · {item.reference}
      </p>
      {item.previous_terms && (
        <p>Прежние условия · {oldTerms(item.previous_terms) || "срок и ставка неизвестны"}</p>
      )}
      <p>
        Возврат {formatDate(item.returned_on)} · {formatMoney(a.returned)} · Проценты{" "}
        {formatMoney(a.interest)}
      </p>
      <p>
        Открытие {formatDate(item.opened)}
        {item.kind === "deposit" && ` до ${formatDate(item.maturity)}`} ·{" "}
        <b>{formatMoney(a.opening)}</b> · {rate(item.rate)}
      </p>
      <div className={ui.figures}>
        {amounts.slice(3).map((k) => (
          <div key={k}>
            {parts[k]}
            <strong>{formatMoney(a[k])}</strong>
          </div>
        ))}
        <div>
          Остаток после переноса
          <strong>{formatMoney(a.remaining)}</strong>
        </div>
      </div>
      {item.prior_difference && item.prior_difference !== "0.00" && (
        <p>
          Разница с телом при прошлом открытии {formatMoney(item.prior_difference)}. Проверь
          пополнения и изъятия.
        </p>
      )}
      {item.missing.length > 0 && (
        <p>
          Пока неизвестно · {item.missing.map((k) => missing[k]).join(", ")}.{" "}
          {a.unallocated !== null &&
            a.unallocated !== "0.00" &&
            `Осталось распределить ${formatMoney(a.unallocated)}.`}
        </p>
      )}
      {roles.some((k) => item.legs[k]) && (
        <details>
          <summary>Выбранные проводки</summary>
          {roles.map(
            (k) =>
              item.legs[k] && (
                <p key={k}>
                  {legNames[k]} · {legLabel(item.legs[k])}
                </p>
              ),
          )}
        </details>
      )}
    </div>
  );
}

function revise(row: Saved): Draft {
  const d: Draft = {
    kind: row.kind,
    previous_id: String(row.previous_id),
    target_id: String(row.target_id),
    source: row.source,
    reference: row.reference,
    opened: row.opened,
    maturity: row.maturity ?? "",
    rate: row.rate ?? "",
    returned_on: row.returned_on ?? "",
    revises_id: String(row.id),
  };
  for (const k of amounts) d[k] = row.amounts[k] ?? "";
  for (const k of roles) d[`${k}_key`] = row.legs[k]?.key ?? "";
  return d;
}
function payload(d: Draft, context: string) {
  return {
    ...Object.fromEntries(
      Object.entries(d).map(([k, v]) => [
        k,
        !v
          ? null
          : k.endsWith("_id")
            ? Number(v)
            : k in parts || k === "rate"
              ? v.trim().replace(",", ".")
              : v,
      ]),
    ),
    context,
  };
}

// Restrict the displayed choices by identity and chronology. The server checks every link again.
function choices(data: Report, d: Draft, role: Key) {
  const fixed = d.kind === "deposit";
  const kind = {
    opening: fixed ? "deposit_opening" : "own_credit",
    principal: fixed ? "principal" : "own_credit",
    bridge: "bridge",
    interest: fixed ? "deposit_interest" : "savings_interest",
  }[role];
  const chosen = (key: Key) => data.legs.find((l) => l.key === d[`${key}_key`]);
  const bridge = chosen("bridge"),
    opening = chosen("opening");
  return data.legs.filter((l) => {
    if (l.kind !== kind || (l.reserved_by && l.reserved_by !== Number(d.revises_id))) return false;
    if (role === "opening")
      return (
        l.booked >= data.start &&
        (!d.revises_id || d.opened === l.booked) &&
        (!l.account_id || l.account_id === Number(d.target_id))
      );
    if (d.opened && l.booked > d.opened) return false;
    if (role === "bridge")
      return !opening || (l.account_key !== opening.account_key && l.amount === opening.amount);
    if (bridge && (l.account_key !== bridge.account_key || l.booked > bridge.booked)) return false;
    return role !== "principal" || !opening || l.account_key !== opening.account_key;
  });
}

function Fields({ data, d, set }: { data: Report; d: Draft; set: (patch: Draft) => void }) {
  const previous = data.accounts.find((a) => a.id === Number(d.previous_id));
  const target = data.accounts.find((a) => a.id === Number(d.target_id));
  const fixed = d.kind === "deposit";
  const picked =
    !!d.revises_id ||
    roles.some((k) => d[`${k}_key`]) ||
    !!(d.opening || d.returned || d.interest || d.opened || d.reference);
  const accountChoice = (old: boolean) => {
    const key = old ? "previous_id" : "target_id";
    return (
      <label>
        {old ? "Прежний счёт" : "Новый договор на счёте"}
        <select
          value={d[key] ?? ""}
          required
          disabled={picked}
          onChange={(e) => {
            const id = e.target.value;
            const a = data.accounts.find((a) => a.id === Number(id));
            if (old) {
              const kind =
                a?.snapshots[0]?.kind ??
                (a?.terms?.kind === "open"
                  ? "savings"
                  : a?.terms?.kind === "fixed"
                    ? "deposit"
                    : (a?.last_closed?.kind ?? a?.kind ?? "deposit"));
              set({
                previous_id: id,
                target_id: kind === "deposit" && a?.status === "active" ? id : "",
                kind,
              });
            } else set({ target_id: id });
          }}
        >
          <option value="">Выбери счёт</option>
          {data.accounts
            .filter(
              (a) =>
                old ||
                (a.status === "active" && (d.kind !== "savings" || String(a.id) !== d.previous_id)),
            )
            .map((a) => (
              <option value={a.id} key={a.id}>
                {a.name}
                {data.accounts.some((other) => other.id !== a.id && other.name === a.name) &&
                  " · №" + a.id}
                {a.status !== "active" ? " · архив" : ""}
              </option>
            ))}
        </select>
      </label>
    );
  };
  function field(key: string, label: string, type = "text", locked = false) {
    return (
      <label>
        {label}
        <input
          type={type}
          inputMode={type === "text" ? "decimal" : undefined}
          readOnly={locked}
          required={key === "opened"}
          value={d[key] ?? ""}
          onChange={(e) => set({ [key]: e.target.value })}
          min={key === "opened" ? data.start : undefined}
          max={key === "opened" ? data.end : undefined}
          pattern={type === "text" ? "[0-9]{1,14}([.,][0-9]{1,2})?" : undefined}
        />
      </label>
    );
  }
  function selectLeg(role: Key) {
    const key = `${role}_key`;
    const options = choices(data, d, role);
    const absent = d[key] && !options.some((o) => o.key === d[key]);
    if (!options.length && !absent) return null;
    return (
      <label key={role}>
        {legNames[role]}
        <select
          value={d[key] ?? ""}
          onChange={(e) => {
            const found = options.find((l) => l.key === e.target.value);
            const patch: Draft = { [key]: found?.key ?? "" };
            if (role === "opening") {
              patch.opening = found?.amount ?? "";
              if (!d.revises_id) patch.opened = found?.booked ?? "";
              patch.maturity = found?.maturity ?? "";
            }
            if (role === "principal") {
              patch.returned = found?.amount ?? "";
              patch.returned_on = found?.booked ?? "";
            }
            if (role === "interest") patch.interest = found?.amount ?? "";
            set(patch);
          }}
        >
          <option value="">Указать отдельно</option>
          {absent && (
            <option disabled value={d[key]}>
              Проверь выбор заново
            </option>
          )}
          {options.map((l) => (
            <option key={l.key} value={l.key}>
              {legLabel(l, options)}
            </option>
          ))}
        </select>
      </label>
    );
  }
  const snapshot = target?.snapshots[0];
  const prior = d.revises_id
    ? data.history.find((h) => h.id === Number(d.revises_id))?.previous_terms
    : previous?.terms;
  return (
    <>
      <div className={styles.fields}>
        {accountChoice(true)}
        <label>
          Что изменилось
          <select
            value={d.kind}
            disabled={picked}
            onChange={(e) =>
              set({
                kind: e.target.value,
                maturity: "",
                target_id:
                  e.target.value === "savings" && d.target_id === d.previous_id ? "" : d.target_id,
              })
            }
          >
            <option value="deposit">Новый срочный вклад</option>
            <option value="savings">Переезд накопительного счёта</option>
          </select>
        </label>
        {accountChoice(false)}
      </div>
      {previous && !fixed && !target && (
        <p>
          Выбери отдельный счёт для нового банковского номера. Если его ещё нет в списке, добавь в
          справочник счетов.
        </p>
      )}
      {prior && oldTerms(prior) && <p>Прежние условия · {oldTerms(prior)}</p>}
      {!prior && previous?.last_closed && (
        <p>
          В закрытом отчёте на {formatDate(previous.last_closed.day)} ·{" "}
          {formatMoney(previous.last_closed.amount)} · {rate(previous.last_closed.rate)}. Сумму
          возврата сверь отдельно.
        </p>
      )}
      {previous && target && (
        <>
          {fixed &&
            !picked &&
            data.suggestions.map((s) => {
              const byKey = (key: string) => data.legs.find((l) => l.key === key);
              const opening = byKey(s.opening);
              const debit = byKey(s.bridge);
              if (!opening || !debit || !choices(data, d, "opening").includes(opening)) return null;
              const returned = s.principal.length === 1 ? byKey(s.principal[0]) : undefined;
              const interest = s.interest
                .map(byKey)
                .filter((l) => l && (!prior?.opened || l.started === prior.opened));
              const payout = interest.length === 1 ? interest[0] : undefined;
              return (
                <button
                  key={s.opening + s.bridge}
                  className={styles.link}
                  type="button"
                  onClick={() =>
                    set({
                      source: "statement",
                      reference: `Открытие ${formatDate(opening.booked)} · ${target.name}`.slice(
                        0,
                        100,
                      ),
                      opening_key: opening.key,
                      opened: opening.booked,
                      opening: opening.amount,
                      maturity: opening.maturity ?? "",
                      bridge_key: debit.key,
                      principal_key: returned?.key ?? "",
                      returned: returned?.amount ?? "",
                      returned_on: returned?.booked ?? "",
                      interest_key: payout?.key ?? "",
                      interest: payout?.amount ?? "",
                    })
                  }
                >
                  Подставить из выписки · {legLabel(opening)} · через ··{debit.suffix} · метка{" "}
                  {debit.key.slice(0, 6)} {debit.occurrences > 1 && ` · списание ${debit.ordinal}`}
                  {s.principal.length > 1 && " · нужно выбрать возврат"}
                  {interest.length > 1 && " · нужно выбрать проценты"}
                </button>
              );
            })}
          {data.legs.length > 0 && <div className={styles.fields}>{roles.map(selectLeg)}</div>}
          <div className={styles.fields}>
            <label>
              Источник
              <select value={d.source} onChange={(e) => set({ source: e.target.value })}>
                {Object.entries(sources).map(([k, title]) => (
                  <option key={k} value={k}>
                    {title}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Метка документа
              <input
                value={d.reference ?? ""}
                maxLength={100}
                placeholder="Без реквизитов, например «Май · первый»"
                required
                onChange={(e) => set({ reference: e.target.value })}
              />
            </label>
          </div>
          <div className={styles.fields}>
            {field("returned_on", "Дата возврата", "date", !!d.principal_key)}
            {field("returned", parts.returned, "text", !!d.principal_key)}
            {field("interest", parts.interest, "text", !!d.interest_key)}
          </div>
          <div className={styles.fields}>
            {field("opened", "Дата открытия", "date", !!(d.opening_key || d.revises_id))}
            {field("opening", parts.opening, "text", !!d.opening_key)}
            {fixed && field("maturity", "Дата окончания", "date")}
            {field("rate", "Новая ставка, % годовых")}
          </div>
          {d.opening_key && fixed && (
            <small>Дата окончания предложена по числу дней из выписки. Сверь её с договором.</small>
          )}
          {snapshot && (
            <p>
              В отчёте на конец месяца · {formatMoney(snapshot.amount)} · {rate(snapshot.rate)} ·
              получено {formatMoney(snapshot.interest)}
            </p>
          )}
          <strong>Из чего сложилась сумма открытия</strong>
          <div className={[styles.fields, ui.parts].join(" ")}>
            {amounts.slice(3).map((k) => (
              <div key={k}>{field(k, parts[k])}</div>
            ))}
          </div>
          <div className={ui.tools}>
            <button
              className={styles.link}
              type="button"
              disabled={!d.returned || !d.interest}
              onClick={() =>
                set({
                  principal_used: d.returned,
                  interest_used: d.interest,
                  other: "0",
                  fresh: "0",
                  withdrawn: "0",
                })
              }
            >
              Перенести всё, включая проценты, без добавлений и изъятий
            </button>
          </div>
        </>
      )}
    </>
  );
}

const initial: Draft = { kind: "deposit", source: "agreement" };
export function SavingRenewals({ context, disabled }: Props) {
  const [open, setOpen] = useState(() => window.location.hash === "#saving-renewals");
  const { month, readOnly, setDirty, setPending } = context;
  const monthId = month.id;
  const path = `/api/owner-reference/renewals/${monthId}`;
  const client = useQueryClient();
  const { data, isError, isFetching, refetch } = useQuery({
    queryKey: ["saving-renewals", monthId],
    queryFn: async ({ signal }) => {
      const r = await apiRequest<Report>(path, { signal });
      if (r.month_id !== monthId) throw new Error("Проверь выбранный месяц.");
      return r;
    },
    enabled: open,
    retry: false,
    refetchOnWindowFocus: false,
    gcTime: 0,
  });
  const [draft, setDraft] = useState(initial);
  const [preview, setPreview] = useState<(Proposal & { body: ReturnType<typeof payload> }) | null>(
    null,
  );
  const [busy, setBusy] = useState(false);
  const lock = useRef(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [unverified, setUnverified] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const panel = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (window.location.hash === "#saving-renewals")
      panel.current?.scrollIntoView?.({ block: "start" });
  }, []);
  const dirty = draft !== initial;
  useEffect(() => {
    if (!dirty) return;
    setDirty("renewals", true);
    return () => setDirty("renewals", false);
  }, [dirty, setDirty]);
  useEffect(() => {
    if (!busy) return;
    setPending?.("renewals", true);
    return () => setPending?.("renewals", false);
  }, [busy, setPending]);
  const editable = !readOnly && month.status !== "closed" && data?.editable;
  const plan = preview && preview.body.context === data?.context ? preview : null;
  function reset(next: Draft) {
    setPreview(null);
    setConfirmed(false);
    setDraft(next);
    setNotice("");
    setError("");
  }
  async function readback(receipt: string) {
    const state = await refetch();
    if (state.isError || !state.data) {
      setError("Не получилось перечитать договоры. Проверь сохранение ещё раз.");
      return;
    }
    setUnverified("");
    if (receipt) {
      if (state.data.history.some((h) => h.receipt === receipt)) {
        reset(initial);
        setNotice(
          "Связь договоров сохранена и проверена. Сверь остаток и проценты в таблице депозитов.",
        );
        await client.invalidateQueries({ queryKey: ["saving-terms"] });
      } else setError("В истории нет такого подтверждения. Сверь данные заново.");
    } else {
      setError("");
      setNotice("Проверь данные перед повторной сверкой.");
    }
  }
  async function run(action: "save" | "preview" | "reload") {
    if (lock.current || !open) return;
    lock.current = true;
    setBusy(true);
    setError("");
    setNotice("");
    setConfirmed(false);
    setPreview(null);
    try {
      if (action === "reload") {
        await readback(unverified);
        return;
      }
      if (!data || !editable || disabled || isFetching || unverified) return;
      if (action === "preview") {
        const body = payload(draft, data.context);
        const view = await apiRequest<Proposal>(`${path}/preview`, { method: "POST", body });
        if (view.month_id !== monthId) throw new Error("Проверь выбранный месяц.");
        setPreview({ ...view, body });
      } else if (plan && confirmed) {
        setUnverified(plan.token);
        try {
          await apiRequest(`${path}/apply`, {
            method: "POST",
            body: { proposal: plan.body, token: plan.token, confirmed: true },
          });
        } finally {
          // A lost response cannot authorize a second write. Check the bound receipt.
          await readback(plan.token);
        }
      }
    } catch (e) {
      if (action !== "save") setError(formatApiError(e));
    } finally {
      lock.current = false;
      setBusy(false);
    }
  }
  const invalidLeg =
    data &&
    roles.some(
      (role) =>
        draft[`${role}_key`] &&
        !choices(data, draft, role).some((l) => l.key === draft[`${role}_key`]),
    );
  return (
    <div id="saving-renewals" className={ui.wrap} ref={panel}>
      <Button
        variant="secondary"
        type="button"
        aria-expanded={open}
        disabled={busy}
        onClick={() => setOpen(!open)}
      >
        {readOnly || month.status === "closed"
          ? "История переоткрытия вкладов"
          : "Переоткрыть вклад"}
      </Button>
      {open && (
        <div className={ui.sheet}>
          <p>
            До закрытия счёта в банке сохрани выписку с возвратом, процентами и переводами, прежние
            условия и договор открытия.
          </p>
          {isFetching && <p role="status">Сверяем договоры и операции…</p>}
          {isError && <p role="alert">Не удалось прочитать договоры.</p>}
          {error && (
            <p role="alert" className="inline-alert inline-alert--error">
              {error}
            </p>
          )}
          {notice && (
            <p role="status" className={styles.notice}>
              {notice}
            </p>
          )}
          {(isError || error || unverified) && (
            <Button type="button" disabled={busy || isFetching} onClick={() => void run("reload")}>
              {unverified ? "Проверить сохранение" : "Перечитать договоры"}
            </Button>
          )}
          {data && !isError && (
            <>
              {data.history
                .filter((h) => h.opened <= data.end)
                .map((h) => (
                  <details key={h.id} className={ui.history}>
                    <summary>
                      {data.accounts.find((a) => a.id === h.target_id)?.name} ·{" "}
                      {formatDate(h.opened)} · {formatMoney(h.amounts.opening)} · {rate(h.rate)}
                      {h.stale
                        ? " · выписка изменилась"
                        : h.missing.length
                          ? " · есть пропуски"
                          : ""}
                    </summary>
                    <Summary item={h} accounts={data.accounts} />
                    {h.stale && <p>Связанная операция изменилась или исчезла. Проверь источник.</p>}
                    {editable &&
                      h.opened >= data.start &&
                      data.accounts.some((a) => a.terms?.id === h.terms_id) && (
                        <button
                          className={styles.link}
                          type="button"
                          disabled={busy || disabled || draft !== initial || !!unverified}
                          onClick={() => reset(revise(h))}
                        >
                          Уточнить перенос
                        </button>
                      )}
                  </details>
                ))}
              {!editable && <p>Месяц доступен только для просмотра.</p>}
              {editable && (
                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    void run("preview");
                  }}
                >
                  <fieldset
                    className={ui.entry}
                    disabled={disabled || busy || isFetching || !!unverified}
                  >
                    <legend>{draft.revises_id ? "Уточнение переноса" : "Связь договоров"}</legend>
                    <p>
                      Подходящие проводки берутся из дневника Альфы за этот и предыдущий месяц. Если
                      выписки нет, оставь неизвестные суммы пустыми. Ноль означает, что движения
                      точно не было.
                    </p>
                    <Fields data={data} d={draft} set={(patch) => reset({ ...draft, ...patch })} />
                    {invalidLeg && (
                      <p role="alert">
                        Одна из проводок больше не подходит. Выбери её заново или укажи данные по
                        документу.
                      </p>
                    )}
                    <div className={ui.tools}>
                      <Button
                        type="submit"
                        disabled={!draft.previous_id || !draft.target_id || !!invalidLeg}
                      >
                        Сверить перенос
                      </Button>
                      {draft !== initial && (
                        <Button type="button" variant="secondary" onClick={() => reset(initial)}>
                          Сбросить ввод
                        </Button>
                      )}
                    </div>
                    {plan && (
                      <div className={ui.check}>
                        <strong>Предложение до записи</strong>
                        <Summary item={plan.item} accounts={data.accounts} />
                        <label>
                          <input
                            type="checkbox"
                            checked={confirmed}
                            onChange={(e) => setConfirmed(e.target.checked)}
                          />{" "}
                          Я проверил связь договоров и суммы. Перенос сохраняет условия и не меняет
                          остатки, доходы и взносы в отчёте.
                        </label>
                        <Button
                          type="button"
                          disabled={!confirmed}
                          onClick={() => void run("save")}
                        >
                          Подтвердить перенос
                        </Button>
                      </div>
                    )}
                  </fieldset>
                </form>
              )}
            </>
          )}
        </div>
      )}
    </div>
  );
}
