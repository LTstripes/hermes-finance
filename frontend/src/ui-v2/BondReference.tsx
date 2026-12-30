import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useMemo, useState, useSyncExternalStore } from "react";
import { ApiClientError, apiRequest, formatApiError } from "../api/client";
import {
  addThreshold,
  saveThreshold,
  savedThreshold,
  subscribeThreshold,
  temporaryThreshold,
  thresholds,
} from "../lib/bondThreshold";
import type { ReportingMonth } from "../api/types";
import { formatDate, pluralRu } from "../lib/format";
import { FactValue } from "./BondCalendar";
import { BondOverview } from "./BondOverview";
import { BondPriceRecheck } from "./BondPriceRecheck";
import {
  bondRow,
  type Coverage,
  label,
  type Preview,
  statuses,
  timing,
} from "./bondReferenceModel";
import layout from "./BondReference.module.css";
import styles from "./OwnerReference.module.css";
import { useNearViewport } from "./useNearViewport";
import { useReturnsInvalidated } from "./returns/useReturnsInvalidated";

const url = "/api/owner-reference/bonds";

export function BondReference({
  monthId: initialMonth,
  months = [],
  isin,
  restoring = false,
  onProofPendingChange,
}: {
  monthId?: number;
  months?: ReportingMonth[];
  isin?: string;
  restoring?: boolean;
  onProofPendingChange?: (pending: boolean) => void;
}) {
  const [monthId, setMonthId] = useState(initialMonth);
  const [open, setOpen] = useState(false);
  // A single issue's reference sits below the whole trade history. Keep its
  // summary reachable by keyboard without starting work for an unseen footer.
  const { near, ref } = useNearViewport(Boolean(isin));
  const client = useQueryClient();
  const threshold = useSyncExternalStore(subscribeThreshold, savedThreshold);
  const params = new URLSearchParams();
  if (monthId) params.set("month_id", String(monthId));
  if (isin) params.set("isin", isin);
  addThreshold(params, threshold);
  const queryKey = ["bond-reference", monthId, isin, threshold];
  const invalidated = useReturnsInvalidated(queryKey);
  const query = useQuery<Coverage>({
    queryKey,
    enabled: !isin || near || open,
    placeholderData: (prior, old) =>
      old && !old.state.isInvalidated && old.queryKey[1] === monthId && old.queryKey[2] === isin
        ? prior
        : undefined,
    queryFn: ({ signal }) =>
      apiRequest<Coverage>(url + (params.size ? `?${params.toString()}` : ""), { signal }),
    retry: false,
  });
  const [text, setText] = useState("");
  const [preview, setPreview] = useState<Preview | null>(null);
  const [editing, setEditing] = useState(false);
  const [proofPending, setProofPending] = useState(false);
  const proofState = useCallback(
    (pending: boolean) => {
      setProofPending(pending);
      onProofPendingChange?.(pending);
    },
    [onProofPendingChange],
  );
  const busy = editing || proofPending;
  const [message, setMessage] = useState("");
  const [selected, setSelected] = useState("");
  // Retire the old issue immediately, but keep any open editor mounted
  // while a successful write invalidates and refreshes its reference.
  const refreshing = Boolean(isin && invalidated);
  const data = query.data;
  const rows = useMemo(() => data?.records?.map(bondRow) ?? [], [data]);
  const issues = rows.filter((row) => row.card.isin).length;
  const ready = !refreshing && !query.isPlaceholderData && !query.isError;
  const reminders = ready ? rows.filter((row) => row.early).length : 0;
  const chosen = selected || isin;
  const snapshot = months.find((m) => m.id === monthId);
  const single = chosen && !refreshing ? rows.find((row) => row.card.isin === chosen) : null;
  function edit(v: string) {
    setText(v);
    setPreview(null);
    setMessage("");
  }
  async function run(apply: boolean) {
    setEditing(true);
    setMessage("");
    try {
      const batch = JSON.parse(text);
      if (
        !Array.isArray(batch?.instruments) ||
        ((isin || selected) &&
          batch.instruments.some((b: { isin: string }) => b.isin !== (isin || selected)))
      ) {
        setMessage("Проверь набор и выбранный выпуск.");
        return;
      }
      if (apply && preview) {
        // A lost reply can follow a committed change. Never re-use its consent.
        setPreview(null);
        let saved: number | undefined;
        try {
          const result = await apiRequest<Preview>(`${url}/apply`, {
            method: "POST",
            body: { batch, token: preview.token },
          });
          saved = result?.write_count;
        } catch (error) {
          if (error instanceof ApiClientError && error.status >= 400 && error.status < 500)
            throw error;
        }
        if (saved == null) {
          setMessage(
            "Не удалось подтвердить сохранение. Сверь данные карточки перед новой проверкой изменений.",
          );
        } else {
          edit("");
          setMessage(`Сохранено полей · ${saved}`);
        }
        // The read has its own error and retry UI. Keep the write result independently.
        await client.invalidateQueries({ queryKey: ["bond-reference"] });
      } else {
        setPreview(await apiRequest<Preview>(`${url}/preview`, { method: "POST", body: batch }));
      }
    } catch (e) {
      setMessage(e instanceof SyntaxError ? "Проверь формат JSON" : formatApiError(e));
    } finally {
      setEditing(false);
    }
  }
  const heading = isin ? "Карточка облигации" : "Облигации";
  const retry = (
    <div role="alert">
      Не удалось проверить облигации.{" "}
      <button type="button" onClick={() => void query.refetch()}>
        Повторить
      </button>
    </div>
  );
  if (!open && query.isError && months.length <= 1 && !text && !message) return retry;
  return (
    <details
      ref={isin ? ref : undefined}
      className={`${styles.compact} ${layout.panel}`}
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary>
        {heading}
        {query.isError && " · не удалось загрузить снимок"}
        {!isin &&
          !query.isError &&
          data &&
          ` · ${issues} ${pluralRu(issues, ["выпуск", "выпуска", "выпусков"])}`}
        {!isin && !query.isError && rows.length > issues && ` · ${rows.length - issues} без ISIN`}
        {!refreshing && !query.isError && data?.as_of && ` · ${formatDate(data.as_of)}`}
        {reminders > 0 && ` · досрочная проверка рейтинга ${reminders}`}
      </summary>
      <div className={styles.content}>
        <div className={layout.filters}>
          {!isin && months.length > 1 && (
            <label>
              Снимок облигаций{" "}
              <select
                value={monthId}
                disabled={busy || !!text}
                onChange={(e) => {
                  setSelected("");
                  setMonthId(Number(e.target.value));
                  edit("");
                }}
              >
                {months.map((m) => (
                  <option key={m.id} value={m.id}>
                    {formatDate(m.snapshot_date)}
                    {m.status === "draft" ? " · черновик" : ""}
                  </option>
                ))}
              </select>
            </label>
          )}
          {!isin && !query.isError && rows.length > 0 && (
            <label>
              Выпуск{" "}
              <select
                disabled={busy || !!text}
                value={selected}
                onChange={(e) => {
                  setSelected(e.target.value);
                  edit("");
                }}
              >
                <option value="">Все</option>
                {rows.map(
                  ({ card }) =>
                    card.isin && (
                      <option value={card.isin} key={card.isin}>
                        {card.name} · {card.isin}
                      </option>
                    ),
                )}
              </select>
            </label>
          )}
          {monthId !== initialMonth && (
            <span className={layout.meta}>
              Выбор снимка действует только в таблице. Дата выгрузки не меняется.
            </span>
          )}
          {text && !isin && (
            <span className={layout.meta}>
              Для смены выпуска или снимка заверши импорт или очисти поле изменений.
            </span>
          )}
        </div>
        {message && <p role="status">{message}</p>}
        {text && (query.isError || (data && !rows.length)) && (
          <>
            <label>
              Черновик изменений по ISIN
              <textarea rows={5} readOnly value={text} />
            </label>
            <button type="button" disabled={busy} onClick={() => edit("")}>
              Очистить черновик
            </button>
          </>
        )}
        {query.isError ? (
          retry
        ) : !data || (refreshing && !rows.length) ? (
          <span aria-live="polite">Загружаю облигации…</span>
        ) : !rows.length ? (
          <span className={layout.meta}>
            {isin ? "Этого выпуска нет в снимке." : "На эту дату в портфеле нет облигаций."}
          </span>
        ) : (
          <>
            {query.isPlaceholderData && <span role="status">Обновляю напоминания…</span>}
            {open &&
              (refreshing ? (
                <span aria-live="polite">Загружаю облигации…</span>
              ) : chosen && !single ? (
                <span>Этого выпуска нет в снимке.</span>
              ) : (
                <BondOverview rows={rows} selected={single} asOf={data.as_of} ready={ready} />
              ))}
            <div className={layout.filters}>
              <label>
                Досрочно проверить рейтинг при снижении цены без НКД{" "}
                <select
                  value={threshold}
                  disabled={busy || refreshing}
                  onChange={(event) => saveThreshold(event.target.value)}
                >
                  <option value="" disabled>
                    Порог не задан или недоступен
                  </option>
                  <option value="off">Выключено</option>
                  {thresholds.map((value) => (
                    <option key={value} value={value}>
                      от {value} %
                    </option>
                  ))}
                </select>
              </label>
              <span className={layout.meta}>
                {temporaryThreshold()
                  ? "Выбор действует до перезагрузки."
                  : "Выбор хранится в этом браузере."}{" "}
                Он применяется и при выгрузке.
              </span>
            </div>
            <details>
              <summary>Как сравниваются цены</summary>
              Сравниваются цены одной облигации без НКД в соседних закрытых месяцах при одинаковой
              базе и без амортизации. Стоимость позиции на штуку для этого не используется. Рейтинг
              проверяется вручную.
            </details>
            {!chosen &&
              !restoring &&
              snapshot?.status === "closed" &&
              snapshot.snapshot_date === data.as_of && (
                <BondPriceRecheck
                  key={`${snapshot.id}:${snapshot.snapshot_date}`}
                  month={snapshot}
                  disabled={editing || !!text || !ready || query.isFetching}
                  pending={proofPending}
                  onPendingChange={proofState}
                />
              )}
            <details>
              <summary>Добавить или уточнить данные</summary>
              <div className={styles.content}>
                <label>
                  Локальный набор JSON{" "}
                  <input
                    type="file"
                    accept=".json"
                    disabled={busy}
                    onChange={async (e) => {
                      const file = e.target.files?.[0];
                      if (file) edit(await file.text());
                    }}
                  />
                </label>
                {(selected || isin) && (
                  <div className={styles.actions}>
                    <button
                      type="button"
                      disabled={busy || refreshing}
                      onClick={() =>
                        edit(
                          JSON.stringify(
                            {
                              schema: "manual_bond_reference",
                              version: 1,
                              checked_on: new Date().toLocaleDateString("sv-SE", {
                                timeZone: "Europe/Moscow",
                              }),
                              instruments: [
                                {
                                  isin: selected || isin,
                                  issuer: single?.card.current.issuer ?? "",
                                  terms_source: "",
                                },
                              ],
                            },
                            null,
                            2,
                          ),
                        )
                      }
                    >
                      Заполнить шаблон
                    </button>
                  </div>
                )}
                <label>
                  Изменения по ISIN
                  <textarea
                    rows={7}
                    disabled={busy}
                    onChange={(e) => edit(e.target.value)}
                    value={text}
                  />
                </label>
                <div className={styles.actions}>
                  <button type="button" disabled={busy || !text} onClick={() => void run(false)}>
                    Проверить изменения
                  </button>
                </div>
                {preview && (
                  <>
                    <div className={styles.notice}>
                      {preview.instruments.map((i) => (
                        <div key={i.isin}>
                          <strong>
                            {i.isin}
                            {i.status === "unknown" ? " · нет однозначной связи" : ""}
                          </strong>
                          {i.changes
                            .filter((c) => c.status !== "unchanged")
                            .map((c) => (
                              <div key={c.field}>
                                {statuses[c.status]} · {label(c.field)} ·{" "}
                                <FactValue field={c.field} value={c.before} original /> →{" "}
                                <FactValue field={c.field} value={c.after} original />
                                {timing(c)}
                              </div>
                            ))}
                          {i.missing?.length ? (
                            <p>Не хватает · {i.missing.map(label).join(", ")}</p>
                          ) : null}
                        </div>
                      ))}
                    </div>
                    <div className={styles.actions}>
                      <button
                        type="button"
                        disabled={busy || !preview.write_count}
                        onClick={() => void run(true)}
                      >
                        Подтвердить изменения ({preview.write_count})
                      </button>
                    </div>
                  </>
                )}
              </div>
            </details>
          </>
        )}
      </div>
    </details>
  );
}
