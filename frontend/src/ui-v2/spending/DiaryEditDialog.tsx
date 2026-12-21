import { useQueryClient } from "@tanstack/react-query";
import { useState, useEffect, useRef } from "react";
import { formatApiError } from "../../api/client";
import {
  type AliasChange,
  type AnalysisChange,
  type FullAnalysis,
  type DiaryLine,
  type GroupPreview,
  type Mark,
  previewGroup,
  readAnalysis,
  saveAnalysis,
} from "../../api/diaryAnalysis";
import { Button, ConfirmDialog, Field, Input, Select } from "../../components/ui";
import { formatMoney, formatMonthKey } from "../../lib/format";
import { MonthNavigationGuard } from "../MonthNavigationGuard";
import { shortDate } from "./common";
import styles from "./Spending.module.css";

export type EditTarget = DiaryLine | "threshold";
const clear: Mark = {
  cadence: null,
  event: null,
  group_name: null,
  mortgage: null,
  refund_of: null,
};
const kinds = {
  regular: "Регулярный расход",
  subscription: "Подписка",
  one_off: "Разовая покупка",
  unknown: "Пока не разобрано",
};
const mortgage = {
  payment: "Ежемесячный платёж",
  principal: "Только основной долг",
  interest: "Только проценты",
  early: "Досрочное погашение",
  other: "Другая покупка",
};

export function DiaryEditDialog({
  initial,
  target,
  previous,
  onClose,
}: {
  initial: FullAnalysis;
  target: EditTarget;
  previous: string | null;
  onClose: (saved: boolean) => void;
}) {
  const cache = useQueryClient();
  const dialog = useRef<HTMLDialogElement>(null);
  const [discard, askDiscard] = useState(false);
  const row = target === "threshold" ? null : target;
  const [draft, setDraft] = useState<Mark>(row?.edit ?? clear);
  const [removeLink, setRemoveLink] = useState(false);
  const disputed = row?.reason === "lost_link" || row?.reason.startsWith("refund_");
  const [threshold, setThreshold] = useState(initial.life.threshold);
  const [alias, setAlias] = useState(false);
  const [group, setGroup] = useState(row?.alias_group ?? "");
  const [preview, setPreview] = useState<GroupPreview | null>(null);
  const [pending, busy] = useState(false);
  const [error, setError] = useState("");
  const [accepted, setAccepted] = useState<string | null>(null);
  const [started, setStarted] = useState(false);
  const dirty = row
    ? alias
      ? group !== (row.alias_group ?? "")
      : removeLink || JSON.stringify(row.edit) !== JSON.stringify(draft)
    : threshold !== initial.life.threshold;
  const hasRefund = Boolean(draft.refund_of);
  const isNegative = row?.amount.startsWith("-");
  const { editor, month } = initial;

  useEffect(() => {
    const node = dialog.current;
    node?.showModal();
    return () => node?.close();
  }, []);
  function close() {
    if (pending) return;
    if (dirty && !accepted) askDiscard(true);
    else onClose(false);
  }
  function edit(patch: Partial<Mark>) {
    setDraft((d) => ({ ...d, ...patch }));
    setError("");
  }
  function groupChange(value: string) {
    setPreview(null);
    setError("");
    if (alias) setGroup(value);
    else edit({ group_name: value || null });
  }
  function aliasInput(): AliasChange {
    return { kind: "alias", ref: row?.ref ?? "", group_name: group.trim() || null };
  }
  function change(): AnalysisChange {
    if (!row)
      return {
        kind: "threshold",
        amount: threshold.trim().replaceAll(/\s/g, "").replace(",", "."),
      };
    if (alias) return aliasInput();
    return { kind: "mark", ref: row.ref, ...draft };
  }
  async function submit() {
    if (pending) return;
    setError("");
    busy(true);
    let revision = accepted;
    try {
      if (alias && !preview) {
        setPreview(await previewGroup(initial, aliasInput()));
        return;
      }
      if (!revision) {
        setStarted(true);
        revision = (await saveAnalysis(initial, change())).revision;
        setAccepted(revision);
      }
      const fresh = await readAnalysis(month, previous);
      if (fresh.month !== month || fresh.editor.revision !== revision)
        throw new Error("Разбор уже изменился");
      await cache.invalidateQueries({ queryKey: ["spending", "analysis"], refetchType: "none" });
      cache.setQueryData(["spending", "analysis", month, previous], fresh);
      onClose(true);
    } catch (cause) {
      setError(
        revision
          ? "Изменения приняты, но не удалось проверить результат. Повтори чтение без повторной записи."
          : formatApiError(cause),
      );
    } finally {
      busy(false);
    }
  }
  return (
    <dialog
      className={styles.paymentDialog}
      ref={dialog}
      aria-label="Настройки разбора"
      onCancel={(e) => {
        e.preventDefault();
        close();
      }}
    >
      <form
        className={styles.paymentForm}
        inert={discard}
        onSubmit={(e) => {
          e.preventDefault();
          void submit();
        }}
      >
        <MonthNavigationGuard dirty={dirty && !accepted} pending={pending} />
        <header className={styles.paymentHeader}>
          <div>
            <h2>
              {row ? `${row.category} · ${formatMoney(row.amount)}` : "Порог крупных покупок"}
            </h2>
            {row && (
              <p>
                {shortDate(row.date, true)} · № {row.ref.slice(1)} · исходная категория «
                {row.original}»
              </p>
            )}
          </div>
          <Button
            type="button"
            variant="ghost"
            aria-label="Закрыть"
            disabled={pending}
            onClick={close}
          >
            ×
          </Button>
        </header>
        <fieldset disabled={pending || Boolean(accepted)}>
          {!row ? (
            <Field label="Сумма от, ₽" htmlFor="diary-limit">
              <Input
                id="diary-limit"
                required
                inputMode="decimal"
                maxLength={24}
                value={threshold}
                onChange={(e) => setThreshold(e.target.value)}
              />
              <small>
                Применяется ко всем месяцам и новым выгрузкам. Покупка сравнивается с порогом до
                возврата.
              </small>
            </Field>
          ) : (
            <>
              {row.reason !== "refund" && !row.edit.group_name && (
                <Field htmlFor="diary-change-scope" label="Область изменения">
                  <Select
                    id="diary-change-scope"
                    value={alias ? "alias" : "line"}
                    onChange={(e) => {
                      setAlias(e.target.value === "alias");
                      setPreview(null);
                      setError("");
                    }}
                    disabled={dirty}
                  >
                    <option value="line">Только эта строка</option>
                    <option value="alias">
                      Группа для этой категории и источника во всех месяцах
                    </option>
                  </Select>
                </Field>
              )}
              {!alias && disputed && !dirty && (
                <Button type="button" variant="ghost" onClick={() => setRemoveLink(true)}>
                  Снять спорную связь с покупкой
                </Button>
              )}
              {!alias && isNegative && (
                <Field htmlFor="diary-refund" label="Вернули за покупку">
                  <Select
                    id="diary-refund"
                    value={draft.refund_of ?? ""}
                    onChange={(e) => setDraft({ ...clear, refund_of: e.target.value || null })}
                  >
                    <option value="">Не связывать</option>
                    {editor.purchases
                      .filter((p) => !p.date || !row.date || p.date <= row.date)
                      .map((p) => (
                        <option key={p.ref} value={p.ref}>
                          {formatMonthKey(p.ref.slice(0, 7))} · {shortDate(p.date)} · {p.category} ·{" "}
                          {formatMoney(p.amount)} · № {p.ref.split(":e")[1]}
                        </option>
                      ))}
                  </Select>
                  {hasRefund && (
                    <small>Разметка и событие берутся из покупки. Дата возврата сохранится.</small>
                  )}
                </Field>
              )}
              {!hasRefund && (
                <>
                  {!alias && (
                    <div className={styles.scheduleFields}>
                      <Field htmlFor="diary-cadence" label="Регулярность">
                        <Select
                          id="diary-cadence"
                          value={draft.cadence ?? ""}
                          onChange={(e) =>
                            edit({ cadence: (e.target.value || null) as Mark["cadence"] })
                          }
                        >
                          <option value="">По текущим правилам</option>
                          {Object.entries(kinds).map(([value, name]) => (
                            <option value={value} key={value}>
                              {name}
                            </option>
                          ))}
                        </Select>
                        {row.recurring_hint && (
                          <small>
                            Похожий расход есть в другом месяце. Подтверди повтор, если это
                            регулярный платёж.
                          </small>
                        )}
                      </Field>
                      <Field htmlFor="diary-event" label="Событие">
                        <Input
                          id="diary-event"
                          list="event-names"
                          value={draft.event ?? ""}
                          placeholder="Например, отпуск"
                          maxLength={80}
                          onChange={(e) => edit({ event: e.target.value || null })}
                        />
                        <datalist id="event-names">
                          {editor.events.map((name) => (
                            <option key={name} value={name} />
                          ))}
                        </datalist>
                        <small>Одинаковое имя объединяет траты из разных месяцев и счетов.</small>
                      </Field>
                    </div>
                  )}
                  <Field htmlFor="diary-group" label="Аналитическая группа">
                    <Input
                      id="diary-group"
                      list="group-names"
                      maxLength={64}
                      placeholder={alias ? "Без правила" : (row.alias_group ?? "По категории")}
                      value={alias ? group : (draft.group_name ?? "")}
                      onChange={(e) => groupChange(e.target.value)}
                    />
                    <datalist id="group-names">
                      {editor.groups.map((name) => (
                        <option key={name} value={name} />
                      ))}
                    </datalist>
                    {row.suggestions.length > 0 && (
                      <div className={styles.actions}>
                        <small>Возможные группы</small>
                        {row.suggestions.map((name) => (
                          <Button
                            type="button"
                            key={name}
                            variant="ghost"
                            onClick={() => groupChange(name)}
                          >
                            {name}
                          </Button>
                        ))}
                      </div>
                    )}
                    {alias && row.alias_group && (
                      <Button type="button" variant="ghost" onClick={() => groupChange("")}>
                        Отменить объединение
                      </Button>
                    )}
                  </Field>
                  {!alias && !isNegative && (
                    <Field htmlFor="diary-mortgage" label="Связь с ипотекой">
                      <Select
                        id="diary-mortgage"
                        value={draft.mortgage ?? ""}
                        onChange={(e) =>
                          edit({ mortgage: (e.target.value || null) as Mark["mortgage"] })
                        }
                      >
                        <option value="">По записи и подтверждённым связям</option>
                        {Object.entries(mortgage).map(([value, name]) => (
                          <option key={value} value={value}>
                            {name}
                          </option>
                        ))}
                      </Select>
                    </Field>
                  )}
                </>
              )}
              {!alias && Object.values(row.edit).some(Boolean) && (
                <Button type="button" variant="ghost" onClick={() => setDraft(clear)}>
                  Убрать личные пометки
                </Button>
              )}
              {alias && preview && (
                <p role="status">
                  Изменятся операции во всех месяцах · {preview.count}, месяцев · {preview.months}.
                  В этом месяце · {preview.refs.length} на {formatMoney(preview.amount)}. Группа «
                  {preview.target}» · {formatMoney(preview.before)} → {formatMoney(preview.after)}.
                  Общая сумма не изменится.
                </p>
              )}
            </>
          )}
        </fieldset>
        {error && (
          <p className="inline-alert inline-alert--error" role="alert">
            {error}
          </p>
        )}
        <div className={styles.dialogActions}>
          <Button type="button" variant="ghost" disabled={pending} onClick={close}>
            Закрыть
          </Button>
          <Button type="submit" variant="primary" disabled={!dirty || pending}>
            {accepted
              ? "Проверить сохранение"
              : pending
                ? "Проверяем…"
                : alias && !preview
                  ? "Показать изменения"
                  : started && error
                    ? "Повторить"
                    : "Сохранить"}
          </Button>
        </div>
      </form>
      <ConfirmDialog
        open={discard}
        title="Закрыть без сохранения?"
        description="Пометки останутся без изменений."
        cancelLabel="Продолжить редактирование"
        confirmLabel="Закрыть без сохранения"
        onCancel={() => askDiscard(false)}
        onConfirm={() => onClose(false)}
      />
    </dialog>
  );
}
