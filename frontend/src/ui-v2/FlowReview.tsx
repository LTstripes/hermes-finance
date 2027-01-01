import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Link, useLocation } from "react-router";
import {
  type BankLeg,
  type Crossing,
  type FlowGroup,
  type FundingMonth,
  getFlowReview,
  type Participation,
} from "../api/flowReview";
import { formatDate } from "../lib/format";
import { formatPerformancePercent } from "./CapitalPerformanceSummary";
import { type PerformanceContext, performanceDetailHref } from "./capitalPerformanceContext";
import { minorInput, minorText, ReviewDecision } from "./ReviewDecision";
import styles from "./UiV2CapitalPerformance.module.css";

const text: Record<string, string> = {
  unknown: "не проверено",
  account_fee: "Комиссия",
  broker_bonus: "Бонус брокера",
  coupon: "Купон",
  dividend: "Дивиденды",
  internal_transfer: "Между своими счетами",
  paid_nkd: "Уплата НКД",
  zero: "подтверждён ноль",
  complete: "проверено",
  movement: "есть перенос бумаг",
  reconciled: "остаток сходится",
  balance_mismatch: "остаток не сходится",
  partial: "документ покрывает часть месяца",
  missing: "выписки нет",
  outside: "внешний поток портфеля",
  historical: "внешний поток подтверждён ранее",
  internal: "между счетами портфеля",
  excluded: "вне состава",
  stale: "связь требует проверки",
  unresolved: "роль в портфеле не подтверждена",
  ineffective: "подтверждение утратило силу",
  membership: "нужно уточнить состав",
  different_purpose: "другое назначение",
  account_type_mismatch: "указан другой тип счёта",
  unconfirmed_bank_row: "нет подтверждённого списания или зачисления",
  tracked_bank_account: "счёт входит в портфель",
  already_linked: "эта строка уже связана",
  stale_manual: "обнови ручную оценку на дату снимка",
  bond_basis_unknown: "проверь, включён ли НКД в полную стоимость",
  statement_unconfirmed: "сверь состав и остаток с действующим документом",
  position_invalid: "проверь сумму и дату оценки",
};
const bankText = (b: BankLeg) =>
  [
    b.bank === "sber_pdf" ? "Сбер" : "Альфа-Банк",
    formatDate(b.day),
    b.purpose,
    b.operation_day && b.operation_day !== b.day ? `операция ${formatDate(b.operation_day)}` : "",
    b.reason ? text[b.reason] : "",
  ]
    .filter(Boolean)
    .join(" · ");

function Evidence({
  row,
  choice,
  set,
  closed,
}: {
  row: Crossing;
  choice: string;
  set: (choice: string) => void;
  closed: boolean;
}) {
  const canAssign = ["unresolved", "stale"].includes(row.scope);
  const canRevoke = row.can_revoke ?? ["outside", "stale"].includes(row.scope);
  const canEdit = !closed && row.flow_id && (canAssign || canRevoke);
  return (
    <div className={styles.compositionBlock}>
      <strong>
        {formatDate(row.day)} · {row.direction === "contribution" ? "Пополнение" : "Вывод"}{" "}
        {minorText(row.amount_kopecks, row.currency)}
      </strong>
      <p>
        {row.source === "ledger"
          ? "Журнал"
          : row.source === "historical"
            ? "Принято ранее"
            : "Выписка брокера"}{" "}
        {row.purpose} · {text[row.scope]}
        {row.documents?.length ? ` · документов ${row.documents.length}` : null}
      </p>
      {row.candidates?.map((b) => (
        <p key={b.bank_id}>
          {bankText(b)}
          {row.bank_id === b.bank_id &&
            (row.scope === "outside" ? " · подтверждено" : " · прежняя связь")}
        </p>
      ))}
      {row.flow_id && !row.candidates?.length && row.scope === "unresolved" && (
        <p>Банковская сторона не найдена.</p>
      )}
      {canEdit && (
        <label>
          Роль движения за {formatDate(row.day)}
          <select value={choice} onChange={(e) => set(e.target.value)}>
            <option value="">Оставить как есть</option>
            {canAssign && (
              <>
                {row.candidates
                  ?.filter((b) => b.eligible)
                  .map((b) => (
                    <option key={b.bank_id} value={b.bank_id}>
                      Извне портфеля · {bankText(b)}
                    </option>
                  ))}
                <option value="direct">Внешний поток по документу без связи с банком</option>
              </>
            )}
            {canRevoke && (
              <option value="revoke">
                {row.bank_id
                  ? "Снять прежнюю связь с банком и подтверждение роли"
                  : "Снять подтверждение роли"}
              </option>
            )}
          </select>
        </label>
      )}
    </div>
  );
}

function SourceCoverage({
  accountId,
  context,
}: {
  accountId: number;
  context: PerformanceContext;
}) {
  const [confirmed, setConfirmed] = useState(false);
  const [zero, setZero] = useState(false);
  return (
    <details className={styles.compositionBlock}>
      <summary>Проверить полноту денежных движений по выпискам</summary>
      <p>
        После снимка {formatDate(context.start)} по {formatDate(context.end)} включительно.
        Подтверди сначала состав и неденежные движения.
      </p>
      <label>
        <input
          type="checkbox"
          checked={confirmed}
          onChange={(e) => setConfirmed(e.target.checked)}
        />
        Проверены все документы и способы перевода. Все вводы и выводы за период учтены, расхождения
        с журналом устранены.
      </label>
      <p>
        <label>
          <input type="checkbox" checked={zero} onChange={(e) => setZero(e.target.checked)} />
          Денежных вводов и выводов на этом счёте не было.
        </label>
      </p>
      <ReviewDecision
        change={
          confirmed
            ? {
                kind: "cash",
                account_id: accountId,
                opening_date: context.start,
                closing_date: context.end,
                all_report_channels_disclosed: confirmed,
                full_interval_no_omitted_crossing: confirmed,
                every_owner_crossing_enumerated: confirmed,
                source_and_legacy_conflicts_resolved: confirmed,
                zero_owner_cash_crossings: zero,
              }
            : null
        }
      >
        Подтверждаю полноту истории денег на счёте за указанный интервал.
      </ReviewDecision>
    </details>
  );
}

function Monthly({
  month,
  accounts,
  context,
}: {
  month: FundingMonth;
  accounts: Participation[];
  context: PerformanceContext;
}) {
  const [choices, choose] = useState<Record<string, string>>({});
  const links = month.accounts
    .flatMap((a) => a.events)
    .flatMap((row) => {
      const choice = row.flow_id && choices[row.flow_id];
      if (!choice) return [];
      return [
        {
          flow_id: row.flow_id,
          material: row.material,
          decision_id: row.decision_id,
          bank_id: choice === "direct" || choice === "revoke" ? null : Number(choice),
          role: choice === "revoke" ? "unresolved" : "outside",
        },
      ];
    });
  return (
    <details className={styles.compositionBlock}>
      <summary>
        <strong>{month.period}</strong> ·{" "}
        {month.pending || month.incomplete
          ? `Движений для проверки — ${month.pending}, счетов с пробелами — ${month.incomplete}`
          : "Движения проверены"}
        {month.closed ? " · закрыт" : ""}
      </summary>
      {month.closed && (month.pending > 0 || month.incomplete > 0) && (
        <p>Для исправления подтверждений сначала снова открой месяц.</p>
      )}
      {month.accounts.map((a) => {
        const account = accounts.find((m) => m.account_id === a.account_id);
        if (!account) return null;
        const broker = ["brokerage", "iis"].includes(account.account_type);
        if (account.included === false && !a.events.length && !a.details.length) return null;
        return (
          <section key={account.account_id} className={styles.summary}>
            <strong>
              {account.name} {broker && ` · ${text[a.document]}`}
            </strong>
            <div className={styles.metricGrid}>
              <div>
                По счёту · {text[a.cash]}
                <p>
                  Ввод {minorText(a.contributions_kopecks)} · вывод{" "}
                  {minorText(a.withdrawals_kopecks)}
                </p>
                {a.statement_top_ups_kopecks !== null && (
                  <p>Из них принято по выпискам {minorText(a.statement_top_ups_kopecks)}</p>
                )}
              </div>
              <div>
                Внешние для портфеля · {text[a.portfolio_cash]}
                <p>
                  Ввод {minorText(a.portfolio_contributions_kopecks)} · вывод{" "}
                  {minorText(a.portfolio_withdrawals_kopecks)}
                </p>
              </div>
            </div>
            <p>
              Неденежные перемещения · {text[a.in_kind]}.{" "}
              <Link
                to={
                  performanceDetailHref(context) +
                  "&prepare_account=" +
                  account.account_id +
                  "#performance-preparation"
                }
              >
                Проверить журнал и бумаги
              </Link>
            </p>
            {a.events.map((event) => (
              <Evidence
                key={event.flow_id ?? event.ledger_id}
                row={event}
                closed={month.closed}
                choice={choices[event.flow_id ?? ""] ?? ""}
                set={(choice) => choose({ ...choices, [event.flow_id ?? ""]: choice })}
              />
            ))}
            {a.details.length > 0 && (
              <details>
                <summary>Другие строки выписок ({a.details.length})</summary>
                {a.details.map((d) => (
                  <p key={`${d.document}:${d.ordinal}`}>
                    {formatDate(d.day)} · {minorText(d.amount_kopecks, d.currency)} ·{" "}
                    {text[d.purpose] || "Операция брокера"} ·{" "}
                    {d.confirmed ? "учтено отдельно" : "проверь назначение в выписке"}
                  </p>
                ))}
              </details>
            )}
          </section>
        );
      })}
      {month.unmatched_bank.map((b) => (
        <p key={b.bank_id}>
          Без пары · {minorText(b.amount_kopecks)} · {bankText(b)}
        </p>
      ))}
      {links.length > 0 && (
        <ReviewDecision
          change={{ kind: "crossings", month_id: month.month_id, links }}
          onSuccess={() => choose({})}
        >
          {links.some((link) => link.role === "unresolved") &&
            "Снятие связи освобождает банковскую строку. Исходная операция не изменится. "}
          {links.some((link) => link.role === "outside") &&
            "Проверь выбранные пары. Отметка о внешнем потоке подтверждает, что вторая сторона вне выбранного портфеля. "}
          Полнота месяца подтверждается отдельно.
        </ReviewDecision>
      )}
    </details>
  );
}

function Observation({ group, accountId }: { group: FlowGroup; accountId: number | null }) {
  const [before, setBefore] = useState("");
  const [after, setAfter] = useState("");
  const [source, setSource] = useState("");
  return (
    <details className={styles.compositionBlock}>
      <summary>{group.ready ? "Исправить наблюдение" : "Внести оценки до и после"}</summary>
      <p>
        Укажи две фактические стоимости всего выбранного состава на эту дату. При нескольких
        движениях нужны оценки вокруг всей группы без промежуточной переоценки.
      </p>
      <div className={styles.metricGrid}>
        <label>
          До, ₽<input value={before} onChange={(e) => setBefore(e.target.value)} />
        </label>
        <label>
          После, ₽<input value={after} onChange={(e) => setAfter(e.target.value)} />
        </label>
      </div>
      <label>
        Источник
        <input value={source} maxLength={128} onChange={(e) => setSource(e.target.value)} />
      </label>
      <ReviewDecision
        change={
          source.trim() && minorInput(before) && minorInput(after)
            ? {
                kind: "observation",
                day: group.day,
                account_id: accountId,
                flow_ids: group.flow_ids,
                binding: group.binding,
                before_kopecks: minorInput(before),
                after_kopecks: minorInput(after),
                reference: source,
              }
            : null
        }
        onSuccess={() => {
          setAfter("");
          setBefore("");
          setSource("");
        }}
      >
        Подтверждаю обе полные оценки в рублях по указанному источнику. Они относятся ко всей группе
        операций за {formatDate(group.day)}.
      </ReviewDecision>
    </details>
  );
}

function Roster({ accounts, context }: { accounts: Participation[]; context: PerformanceContext }) {
  const [ids, setIds] = useState<number[]>([]);
  const excluded = accounts.filter((a) => !ids.includes(a.account_id));
  const included = accounts.filter((a) => ids.includes(a.account_id));
  return (
    <details className={styles.compositionBlock}>
      <summary>Заполнить пробелы участия за период</summary>
      <p>
        Отметь все счета, входившие в портфель с {formatDate(context.start)} по{" "}
        {formatDate(context.end)} включительно. Когда состав менялся, заполни историю каждого счёта
        отдельно.
      </p>
      {accounts.map((a) => (
        <p key={a.account_id}>
          <label>
            <input
              type="checkbox"
              checked={ids.includes(a.account_id)}
              onChange={(e) =>
                setIds(
                  e.target.checked ? [...ids, a.account_id] : ids.filter((i) => i !== a.account_id),
                )
              }
            />
            {a.name}
            {a.status === "hidden" && " · скрыт"}
          </label>
        </p>
      ))}
      <ReviewDecision
        change={
          ids.length
            ? {
                kind: "roster",
                start: context.start,
                end: context.end,
                account_ids: ids,
                excluded_ids: excluded.map((a) => a.account_id),
              }
            : null
        }
      >
        <p>Включить в расчёт · {included.map((a) => a.name).join(", ")}</p>
        <p>Исключить из расчёта · {excluded.map((a) => a.name).join(", ") || "нет"}</p>
        <p>
          Подтверждаю этот состав на весь период. Заполнятся только пробелы в истории. Действующие
          подтверждения сохранятся.
        </p>
      </ReviewDecision>
    </details>
  );
}

function ReviewContents({
  context,
  onDates,
}: {
  context: PerformanceContext;
  onDates: (start: string, end: string) => void;
}) {
  const { start, end, accountId } = context;
  const query = useQuery({
    queryKey: ["flow-review", start, end, accountId],
    queryFn: ({ signal }) => getFlowReview(start, end, accountId, signal),
    retry: false,
  });
  const data = query.data;
  if (query.isPending) return <p role="status">Сверяем движения и границы…</p>;
  if (
    !data ||
    query.isError ||
    data.start !== start ||
    data.end !== end ||
    data.account_id !== accountId
  )
    return (
      <p role="alert">
        Не удалось проверить этот интервал.{" "}
        <button type="button" className={styles.inlineButton} onClick={() => void query.refetch()}>
          Перечитать сверку
        </button>
      </p>
    );
  const name = (id: number) => data.accounts.find((a) => a.account_id === id)?.name ?? "Счёт";
  const best = data.longest;
  return (
    <div className={styles.preparation}>
      {best ? (
        <div>
          Самый длинный проверенный период · {formatDate(best.start)} — {formatDate(best.end)} ·{" "}
          <strong>TWRR {formatPerformancePercent(best.twrr_percentage_points)}</strong>{" "}
          {(best.start !== start || best.end !== end) && (
            <button
              type="button"
              className={styles.inlineButton}
              onClick={() => onDates(best.start, best.end)}
            >
              Выбрать этот период
            </button>
          )}
        </div>
      ) : (
        <p>Пока нет интервала между закрытыми снимками с подтверждённой TWRR.</p>
      )}
      <h4>Состав за период</h4>
      {accountId === null && data.accounts.some((a) => a.gap) && (
        <Roster accounts={data.accounts} context={context} />
      )}
      {data.accounts.map((a) => (
        <div key={a.account_id}>
          <strong>{a.name}</strong> {a.status === "hidden" && " · скрыт"}{" "}
          {a.changed && " · состав менялся"} {a.gap && " · есть пробел"}
          {a.periods.map((p) => (
            <p key={`${p.start}:${p.end}`}>
              {p.included ? "Включён" : "Исключён"} с {formatDate(p.start)}
              {p.end && ` по ${formatDate(p.end)}`}
            </p>
          ))}{" "}
          <Link
            to={
              performanceDetailHref(context) +
              "&prepare_reason=membership_history&prepare_account=" +
              a.account_id +
              "#performance-preparation"
            }
          >
            История участия
          </Link>
        </div>
      ))}
      {data.positions.map((p) => (
        <p key={`${p.account_id}:${p.instrument_id}:${p.day}`}>
          {name(p.account_id)} · {p.name} · снимок {formatDate(p.day)}{" "}
          {p.price_day && ` · цена от ${formatDate(p.price_day)}`} — {text[p.reason]}.
        </p>
      ))}
      <h4>Вводы и выводы по календарным месяцам</h4>
      <p>
        Сверь обе стороны перевода. Пополнение счёта может быть внутренним переводом для портфеля.
        Прочерк означает, что сумма пока неизвестна.
      </p>
      {data.months.map((m) => (
        <Monthly
          key={
            m.month_id +
            ":" +
            JSON.stringify(m.accounts.map((a) => a.events.map((e) => [e.material, e.decision_id])))
          }
          month={m}
          context={context}
          accounts={data.accounts}
        />
      ))}
      {data.accounts
        .filter(
          (a) =>
            a.included &&
            ["brokerage", "iis"].includes(a.account_type) &&
            data.months.some(
              (m) =>
                !m.closed &&
                m.accounts.some(
                  (r) =>
                    r.account_id === a.account_id &&
                    r.cash === "unknown" &&
                    r.document !== "missing",
                ),
            ),
        )
        .map((a) => (
          <div key={a.account_id}>
            <strong>{a.name}</strong>
            <SourceCoverage accountId={a.account_id} context={context} />
          </div>
        ))}
      {data.groups.length > 0 && (
        <>
          <h4>Стоимость вокруг внешних движений</h4>
          {data.groups.map((g) => (
            <div key={`${g.flow_ids.join(",")}:${g.binding}`}>
              {formatDate(g.day)} · {g.account_ids.map(name).join(", ")} · движений{" "}
              {g.flow_ids.length} ·{" "}
              {g.ready
                ? "обе оценки подтверждены"
                : !g.pre && !g.post
                  ? "нужны оценки до и после"
                  : !g.pre
                    ? "нет оценки до"
                    : !g.post
                      ? "нет оценки после"
                      : "проверь совместимость оценок"}
              {g.historical ? (
                g.closed ? (
                  <p>Для ввода оценок открой месяц заново.</p>
                ) : (
                  <Observation group={g} accountId={accountId} />
                )
              ) : (
                <a href="#performance-capture"> Проверить наблюдения</a>
              )}
            </div>
          ))}
          {data.groups.some((g) => !g.ready) && (
            <p>
              Если старых оценок нет, при следующем пополнении сохрани стоимость всего состава до и
              сразу после операции, дату и документ. Для XIRR внутри периода эти оценки не нужны.
            </p>
          )}
        </>
      )}
    </div>
  );
}

export function FlowReview(props: {
  context: PerformanceContext;
  onDates: (start: string, end: string) => void;
}) {
  const location = useLocation();
  const [open, setOpen] = useState(location.hash === "#funding-review");
  const summary = useRef<HTMLElement>(null);
  useEffect(() => {
    if (location.hash === "#funding-review") {
      setOpen(true);
      summary.current?.focus();
      summary.current?.scrollIntoView?.({ block: "center" });
    }
  }, [location.hash]);
  return (
    <details
      className={styles.compositionBlock}
      id="funding-review"
      open={open}
      onToggle={(e) => setOpen(e.currentTarget.open)}
    >
      <summary ref={summary}>Сверить пополнения, выводы и период TWRR</summary>
      {open && <ReviewContents {...props} />}
    </details>
  );
}
