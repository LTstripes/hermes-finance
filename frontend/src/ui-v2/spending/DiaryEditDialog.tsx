import { useQueryClient } from "@tanstack/react-query";
import { useLayoutEffect, useRef, useState } from "react";
import { formatApiError } from "../../api/client";
import {
  type AliasChange,
  type AnalysisChange,
  type DiaryLine,
  type ExportLabel,
  type FullAnalysis,
  type GroupPreview,
  type LabelChange,
  type Mark,
  previewGroup,
  previewLabels,
  readAnalysis,
  saveAnalysis,
} from "../../api/diaryAnalysis";
import { Button, ConfirmDialog, Field, Input, Select } from "../../components/ui";
import { formatMoney, formatMonthKey } from "../../lib/format";
import { MonthNavigationGuard } from "../MonthNavigationGuard";
import { shortDate, typeLabels, types } from "./common";
import styles from "./Spending.module.css";

export type EditTarget = DiaryLine | ExportLabel | "threshold";
const clear: Mark = {
  category: null,
  expense_type: null,
  payment_part: null,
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
const refundReasons = {
  merchant: "совпадает получатель",
  category_amount: "совпадают категория и остаток",
  category_date: "совпадают категория и дата",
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
  onClose: (saved: boolean, revision?: string) => void;
}) {
  const cache = useQueryClient();
  const dialog = useRef<HTMLDialogElement>(null);
  const [discard, askDiscard] = useState(false);
  const row = target !== "threshold" && "edit" in target ? target : null;
  const label = target !== "threshold" && "choice" in target ? target : null;
  const [choice, setChoice] = useState(label?.choice ?? "");
  const [labels, setLabels] = useState<ExportLabel[] | null>(null);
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
  const dirty = label
    ? choice !== (label.choice ?? "")
    : row
      ? alias
        ? group !== (row.alias_group ?? "")
        : removeLink ||
          (Object.keys(clear) as (keyof Mark)[]).some((key) => row.edit[key] !== draft[key])
      : threshold !== initial.life.threshold;
  const hasRefund = Boolean(draft.refund_of);
  const isNegative = row?.amount.startsWith("-");
  const { editor, month } = initial;
  const candidates = row?.refund_candidates ?? [];
  const selectedHint = candidates.find((item) => item.ref === draft.refund_of);

  useLayoutEffect(() => {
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
  function labelInput(): LabelChange {
    return { kind: "label", ref: label?.ref ?? "", label: choice || null };
  }
  function change(): AnalysisChange {
    if (label) return labelInput();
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
      if (label && !labels) {
        setLabels((await previewLabels(initial, labelInput())).labels);
        return;
      }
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
      onClose(true, fresh.editor.revision);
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
              {label
                ? "Название в выгрузке"
                : row
                  ? `${row.category} · ${formatMoney(row.amount)}`
                  : "Порог крупных покупок"}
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
          {label ? (
            <>
              <p>
                В дневнике «{label.category}». Сейчас в файле «{label.label}».
              </p>
              <Field label="Безопасное название" htmlFor="diary-safe-label">
                <Select
                  id="diary-safe-label"
                  value={choice}
                  onChange={(e) => {
                    setLabels(null);
                    setChoice(e.target.value);
                    setError("");
                  }}
                >
                  <option value="">По умолчанию</option>
                  {editor.safe_labels.map((name) => (
                    <option key={name}>{name}</option>
                  ))}
                </Select>
                <small>
                  Для этой категории во всех месяцах. Без выбора незнакомое название скрыто.
                </small>
              </Field>
              {label.choice && choice && (
                <Button
                  type="button"
                  variant="ghost"
                  onClick={() => {
                    setChoice("");
                    setLabels(null);
                    setError("");
                  }}
                >
                  Отменить свой выбор
                </Button>
              )}
              {labels && (
                <div role="status">
                  <strong>В следующей выгрузке</strong>
                  {labels.map((entry, index) =>
                    entry.ref === label.ref || entry.label !== editor.labels[index].label ? (
                      <div key={entry.ref}>
                        {entry.category} → {entry.label}
                      </div>
                    ) : null,
                  )}
                  <small>Совпавшие названия различаются по номеру только в этом файле.</small>
                </div>
              )}
            </>
          ) : !row ? (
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
                    {candidates.length > 0 && (
                      <optgroup label="Возможные покупки">
                        {candidates.map((hint) => {
                          const p = editor.purchases.find((item) => item.ref === hint.ref);
                          return (
                            p && (
                              <option key={p.ref} value={p.ref}>
                                {p.date
                                  ? shortDate(p.date, true)
                                  : formatMonthKey(p.ref.slice(0, 7))}{" "}
                                · {p.category} · {formatMoney(p.amount)} · № {p.ref.split(":e")[1]}{" "}
                                · {refundReasons[hint.reason]} · доступно{" "}
                                {formatMoney(hint.available)}
                              </option>
                            )
                          );
                        })}
                      </optgroup>
                    )}
                    {editor.purchases
                      .filter((p) => !candidates.some((hint) => hint.ref === p.ref))
                      .filter((p) => !p.date || !row.date || p.date <= row.date)
                      .map((p) => (
                        <option key={p.ref} value={p.ref}>
                          {formatMonthKey(p.ref.slice(0, 7))} · {shortDate(p.date)} · {p.category} ·{" "}
                          {formatMoney(p.amount)} · № {p.ref.split(":e")[1]}
                        </option>
                      ))}
                  </Select>
                  {candidates.length > 0 && !hasRefund && (
                    <small>
                      В начале списка — возможные покупки. Проверь совпадение перед сохранением.
                    </small>
                  )}
                  {selectedHint && (
                    <small>
                      Можно вернуть {formatMoney(selectedHint.available)}. После этого возврата
                      останется {formatMoney(selectedHint.after)}.
                    </small>
                  )}
                  {hasRefund && (
                    <small>Разметка и событие берутся из покупки. Дата возврата сохранится.</small>
                  )}
                </Field>
              )}
              {!hasRefund && (
                <>
                  {!alias && row.payment && !isNegative && (
                    <Field htmlFor="diary-part" label={`Запись отчёта «${row.payment.category}»`}>
                      <small>
                        {row.payment.automatic
                          ? "По запомненному получателю"
                          : "По подтверждённой связи"}{" "}
                        · в отчёте {formatMoney(row.payment.report)} · списаний {row.payment.count}{" "}
                        на {formatMoney(row.payment.paid)} · разница{" "}
                        {formatMoney(row.payment.difference)}.
                      </small>
                      <Select
                        id="diary-part"
                        value={draft.payment_part === null ? "" : String(draft.payment_part)}
                        onChange={(e) =>
                          edit({ payment_part: e.target.value ? e.target.value === "true" : null })
                        }
                      >
                        <option value="">
                          {row.payment.count > 1 || row.payment.automatic
                            ? "Назначение не подтверждено"
                            : "По подтверждённой записи"}
                        </option>
                        <option value="true">Часть этого платежа</option>
                        <option value="false">Самостоятельная покупка</option>
                      </Select>
                      <small>
                        Списания уже учтены один раз. Выбор уточняет назначение платежа.
                      </small>
                    </Field>
                  )}
                  {!alias && (
                    <div className={styles.scheduleFields}>
                      <Field htmlFor="diary-category" label="Категория для разбора">
                        <Input
                          id="diary-category"
                          list="diary-category-names"
                          maxLength={128}
                          value={draft.category ?? ""}
                          placeholder={row.base_category}
                          onChange={(e) => edit({ category: e.target.value || null })}
                        />
                        <datalist id="diary-category-names">
                          {editor.labels.map((entry) => (
                            <option key={entry.ref} value={entry.category} />
                          ))}
                        </datalist>
                      </Field>
                      <Field htmlFor="diary-class" label="Тип для разбора">
                        <Select
                          id="diary-class"
                          value={draft.expense_type ?? ""}
                          onChange={(e) =>
                            edit({ expense_type: (e.target.value || null) as Mark["expense_type"] })
                          }
                        >
                          <option value="">По текущим правилам</option>
                          {types.map((value) => (
                            <option key={value} value={value}>
                              {typeLabels[value]}
                            </option>
                          ))}
                        </Select>
                        <small>
                          В дневнике · {typeLabels[row.source_type]}
                          {row.report_type && ` · в отчёте · ${typeLabels[row.report_type]}`}
                        </small>
                      </Field>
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
              {!alias && Object.values(row.edit).some((value) => value !== null) && (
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
                : (alias && !preview) || (label && !labels)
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
