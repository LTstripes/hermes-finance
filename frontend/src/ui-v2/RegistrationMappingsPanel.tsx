import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { ApiClientError, formatApiError } from "../api/client";
import { listInstruments } from "../api/instruments";
import {
  listRegistrationMappings,
  previewRegistrationMapping,
  saveRegistrationMapping,
  type RegistrationMapping,
  type RegistrationPreview,
} from "../api/registrationMappings";
import { Button, ConfirmDialog, Field, Select } from "../components/ui";
import { formatDate, formatMoney } from "../lib/format";
import { fromKopecks } from "../lib/money";
import { MonthNavigationGuard } from "./MonthNavigationGuard";
import { validIsin } from "./returns/navigation";
import { UiV2Loading, UiV2Notice, isQueryReady } from "./UiV2StateBlocks";
import styles from "./UiV2Catalogs.module.css";

export const registrationKey = ["security-reg-isin-mappings"] as const;

type Receipt = {
  expected: Pick<RegistrationPreview["target"], "instrument_id" | "isin">;
  saved?: RegistrationMapping;
  rejection?: string;
};

function conflictMessage(error: unknown) {
  if (!(error instanceof ApiClientError) || error.status !== 409) return;
  if (error.message === "payout_involved_scope_requires_reopen")
    return "Исправление затронет закрытый период сверки выплат. Повторная проверка не поможет.";
  return error.message === "security_reg_mapping_in_use"
    ? "Изменение затронет подтверждённую выплату или её сверку. Исправить связь здесь нельзя."
    : "Данные изменились. Сверь текущую связь и проверь исправление заново.";
}

function DraftChanges({ preview }: { preview: RegistrationPreview }) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => heading.current?.focus(), []);
  return (
    <div className={styles.cellStack}>
      <h3 className={styles.groupTitle} ref={heading} tabIndex={-1}>
        Будет · {preview.target.instrument_name} · {preview.target.isin}
      </h3>
      {preview.reference_conflict && (
        <p className={styles.brokerIntro}>
          T-Invest предлагает другой ISIN. Приоритет у твоей связи.
        </p>
      )}
      {preview.drafts.length === 0 ? (
        <p>В черновиках нет строк для изменения.</p>
      ) : (
        <>
          <h3 className={styles.groupTitle}>
            Изменения в черновиках <span>{preview.drafts.length}</span>
          </h3>
          <div className={styles.draftRows}>
            <table className={styles.table}>
              <thead>
                <tr>
                  <th>Дата и выплата</th>
                  <th>Сейчас</th>
                  <th>После исправления</th>
                </tr>
              </thead>
              <tbody>
                {preview.drafts.map((row) => (
                  <tr key={row.id}>
                    <td>
                      {formatDate(row.date)} ·{" "}
                      {row.classification === "coupon" ? "Купон" : "Дивиденд"}
                      <div>
                        {formatMoney(fromKopecks(BigInt(row.amount_kopecks)), {
                          currency: row.currency === "RUB" ? "₽" : row.currency,
                        })}
                      </div>
                    </td>
                    <td>{row.instrument_name ?? "Бумага не определена"}</td>
                    <td>
                      {row.will_link
                        ? preview.target.instrument_name
                        : "Нужно выбрать бумагу вручную"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
      <p className={styles.cellHint}>
        Выплаты не записываются. Закрытые месяцы, учтённые выплаты, отказы и ручные решения
        останутся без изменений.
      </p>
    </div>
  );
}

export function RegistrationMappingsPanel() {
  const client = useQueryClient();
  const list = useQuery({
    queryKey: registrationKey,
    queryFn: ({ signal }) => listRegistrationMappings(signal),
    gcTime: 0,
    networkMode: "always",
    refetchOnMount: "always",
  });
  const [editing, setEditing] = useState<RegistrationMapping | null>(null);
  const [choice, setChoice] = useState("");
  const [preview, setPreview] = useState<RegistrationPreview>();
  const [receipt, setReceipt] = useState<Receipt>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");
  const [discard, setDiscard] = useState(false);
  const [notice, setNotice] = useState<{ time: number; text: string; warning: boolean }>();
  const dialog = useRef<HTMLDialogElement>(null);
  const result = useRef<HTMLParagraphElement>(null);
  // Fetch the choice list independently of market-provider mappings, only on edit.
  const instruments = useQuery({
    queryKey: ["registration-instruments"],
    queryFn: ({ signal }) => listInstruments({}, signal),
    enabled: !!editing,
    networkMode: "always",
    staleTime: 0,
    refetchOnWindowFocus: false,
  });
  const options = (instruments.data ?? []).filter(
    (row) => validIsin(row.isin) && row.isin !== editing?.isin,
  );
  const selected = options.find((row) => String(row.id) === choice);
  const dirty = !!choice;
  useEffect(() => {
    if (!editing) return;
    const node = dialog.current;
    node?.showModal();
    return () => node?.close();
  }, [editing]);
  useEffect(() => {
    if (notice) result.current?.focus();
  }, [notice]);
  useEffect(() => {
    if (editing && !instruments.isFetching) dialog.current?.querySelector("select")?.focus();
  }, [editing, instruments.isFetching]);

  function close() {
    setEditing(null);
    setChoice("");
    setPreview(undefined);
    setError("");
    setReceipt(undefined);
    setDiscard(false);
  }

  function cancel() {
    if (busy) return;
    if (dirty) setDiscard(true);
    else close();
  }

  async function readResult(original: RegistrationMapping, request: Receipt) {
    // Retire suggestions even on a concurrent edit (409 has no local write event).
    for (const key of [
      "broker-sources",
      "broker-months",
      "source-intakes",
      "source-intake-instrument-result",
    ]) {
      client.removeQueries({ queryKey: [key], type: "inactive" });
    }
    setReceipt(request);
    setBusy("Проверяем сохранённую связь…");
    setError("");
    const read = await list.refetch();
    setBusy("");
    if (!isQueryReady(read) || !read.data) {
      setError(
        "Не удалось перечитать справочник. Результат не подтверждён. Повторная проверка не отправит исправление ещё раз.",
      );
      return;
    }
    const current = read.data.find(
      (row) => row.id === original.id && row.reg_number === original.reg_number,
    );
    const matches =
      current &&
      !!current.updated_at &&
      current.instrument_id === request.expected.instrument_id &&
      current.isin === request.expected.isin &&
      current.updated_at !== original.updated_at;
    const ack = request.saved;
    const confirmed =
      matches &&
      ack?.id === current.id &&
      ack.reg_number === current.reg_number &&
      ack.isin === current.isin &&
      ack.instrument_id === current.instrument_id &&
      ack.updated_at === current.updated_at;
    const fact = current
      ? `${original.reg_number} → ${current.isin}`
      : `Связь для ${original.reg_number} больше не найдена.`;
    const message =
      request.rejection ??
      (confirmed
        ? "Исправление сохранено."
        : !ack && matches
          ? "Ответ на сохранение не получен. В справочнике уже указан выбранный ISIN."
          : "Исправление не подтверждено. Проверь актуальные данные.");
    close();
    setNotice({ time: read.dataUpdatedAt, text: `${message} ${fact}`, warning: !confirmed });
  }

  async function submit() {
    if (busy || !editing || !selected?.isin || !isQueryReady(instruments)) return;
    const body = {
      reg_number: editing.reg_number,
      expected_isin: editing.isin,
      expected_updated_at: editing.updated_at,
      instrument_id: selected.id,
      isin: selected.isin,
    };
    setError("");
    if (!preview) {
      setBusy("Проверяем изменения…");
      try {
        const view = await previewRegistrationMapping(editing.id, body);
        if (
          view?.current?.id !== editing.id ||
          view.current.reg_number !== body.reg_number ||
          view.current.isin !== body.expected_isin ||
          view.current.updated_at !== body.expected_updated_at ||
          view.target?.instrument_id !== body.instrument_id ||
          view.target.isin !== body.isin ||
          !view.preview_token ||
          !Array.isArray(view.drafts) ||
          view.drafts.some(
            (row) => !/^\d+$/.test(row?.amount_kopecks) || typeof row.will_link !== "boolean",
          )
        ) {
          setError("Проверка не подтвердила выбранные бумаги. Обнови справочник.");
          return;
        }
        setPreview(view);
      } catch (error) {
        const conflict = conflictMessage(error);
        if (conflict) {
          await readResult(editing, {
            expected: body,
            rejection: conflict,
          });
        } else setError(formatApiError(error));
      } finally {
        setBusy("");
      }
      return;
    }
    setBusy("Сохраняем исправление…");
    setPreview(undefined);
    const request: Receipt = { expected: preview.target };
    try {
      const response = await saveRegistrationMapping(editing.id, {
        ...body,
        preview_token: preview.preview_token,
      });
      request.saved = response?.mapping;
    } catch (error) {
      if (error instanceof ApiClientError && error.status >= 400 && error.status < 500) {
        request.rejection = conflictMessage(error) ?? formatApiError(error);
      }
    }
    await readResult(editing, request);
  }

  return (
    <section className={styles.catalogPanel}>
      <div className={styles.panelHeader}>
        <div>
          <h2>Регистрационные номера бумаг</h2>
          <p>
            Для распознавания выплат во всех месяцах. Сохранённая вручную связь важнее подсказки
            T-Invest.
          </p>
        </div>
      </div>
      {list.isError ? (
        <UiV2Notice title="Не удалось загрузить связи" retry={() => void list.refetch()}>
          {formatApiError(list.error)}
        </UiV2Notice>
      ) : !isQueryReady(list) || !list.data ? (
        <UiV2Loading label="Загружаем связи…" />
      ) : (
        <>
          {notice?.time === list.dataUpdatedAt && (
            <p
              ref={result}
              tabIndex={-1}
              className={styles.semanticNote}
              role={notice.warning ? "alert" : "status"}
            >
              {notice.text}
            </p>
          )}
          {!list.data.length ? (
            <p className={styles.empty}>Пока нет сохранённых связей.</p>
          ) : (
            <div className={styles.tableWrap}>
              <table className={styles.table}>
                <thead>
                  <tr>
                    <th style={{ width: "22%" }}>Рег. номер</th>
                    <th style={{ width: "34%" }}>Бумага и ISIN</th>
                    <th>Примечание</th>
                    <th style={{ width: "130px" }}>Действие</th>
                  </tr>
                </thead>
                <tbody>
                  {list.data.map((row) => (
                    <tr key={row.id}>
                      <td>
                        <strong>{row.reg_number}</strong>
                      </td>
                      <td>
                        <div className={styles.cellStack}>
                          {row.instrument_name ?? "Бумага не определена однозначно"}
                          <span className={styles.cellHint}>{row.isin}</span>
                        </div>
                      </td>
                      <td>{row.note || "—"}</td>
                      <td>
                        <Button
                          size="sm"
                          onClick={() => {
                            setNotice(undefined);
                            setEditing(row);
                          }}
                        >
                          Исправить
                        </Button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}
      <dialog
        ref={dialog}
        className={styles.registrationDialog}
        aria-label="Исправление связи"
        onKeyDownCapture={(event) => {
          if (
            event.key === "Escape" &&
            event.target instanceof Element &&
            event.target.closest('[role="alertdialog"]')
          )
            event.preventDefault();
        }}
        onCancel={(event) => {
          event.preventDefault();
          cancel();
        }}
      >
        <MonthNavigationGuard
          dirty={dirty}
          pending={!!busy}
          onDiscard={close}
          discardTitle={receipt ? "Результат не подтверждён" : undefined}
          discardDescription={
            receipt
              ? "Можно остаться и перечитать связи без повторной отправки исправления."
              : undefined
          }
          discardLabel={receipt ? "Перейти без проверки" : undefined}
        />
        {editing && (
          <div className={styles.registrationForm} inert={discard}>
            <h2>Рег. номер {editing.reg_number}</h2>
            <p>
              Сейчас ·{" "}
              {(preview?.current ?? editing).instrument_name ?? "Бумага не определена однозначно"} ·{" "}
              {editing.isin}
            </p>
            {instruments.isError ? (
              <UiV2Notice
                title="Не удалось загрузить бумаги"
                retry={() => void instruments.refetch()}
              >
                {formatApiError(instruments.error)}
              </UiV2Notice>
            ) : !isQueryReady(instruments) ? (
              <UiV2Loading label="Загружаем бумаги…" />
            ) : !options.length ? (
              <p>Нет других бумаг с ISIN. Проверь вкладку «Инструменты».</p>
            ) : (
              <Field label="Новая бумага" htmlFor="registration-target">
                <Select
                  id="registration-target"
                  disabled={!!busy || !!receipt}
                  value={choice}
                  onChange={(event) => {
                    setChoice(event.target.value);
                    setPreview(undefined);
                    setError("");
                  }}
                >
                  <option value="">Выбери бумагу по названию и ISIN</option>
                  {options.map((row) => (
                    <option key={row.id} value={row.id}>
                      {row.name} · {row.isin}
                      {row.is_active ? "" : " · неактивна"}
                    </option>
                  ))}
                </Select>
              </Field>
            )}
            {preview && <DraftChanges preview={preview} />}
            {busy && <p role="status">{busy}</p>}
            {error && <p role="alert">{error}</p>}
            <div className={styles.rowActions}>
              <Button disabled={!!busy} onClick={cancel}>
                Отмена
              </Button>
              {receipt ? (
                <Button
                  disabled={!!busy}
                  variant="primary"
                  onClick={() => void readResult(editing, receipt)}
                >
                  Перечитать связи
                </Button>
              ) : (
                <Button
                  key={preview ? "save" : "preview"}
                  disabled={!!busy || !selected || !isQueryReady(instruments)}
                  variant="primary"
                  onClick={() => void submit()}
                >
                  {preview ? "Подтвердить исправление" : "Проверить изменения"}
                </Button>
              )}
            </div>
          </div>
        )}
        <ConfirmDialog
          open={discard}
          title={receipt ? "Закрыть без проверки?" : "Закрыть без сохранения?"}
          description={
            receipt
              ? "Результат не подтверждён. После закрытия проверь сохранённую связь."
              : "Выбранная бумага не сохранится."
          }
          cancelLabel="Остаться"
          confirmLabel="Закрыть"
          onCancel={() => setDiscard(false)}
          onConfirm={close}
        />
      </dialog>
    </section>
  );
}
