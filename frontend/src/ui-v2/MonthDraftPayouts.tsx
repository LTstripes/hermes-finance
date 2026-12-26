import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useId, useLayoutEffect, useRef } from "react";
import { Link, useLocation } from "react-router";
import { formatApiError } from "../api/client";
import {
  type DraftPayoutResult,
  getDraftPayoutContext,
  getPayoutRefreshStatus,
  listPayoutCalendar,
  type PayoutCalendarMonth,
  type PayoutRefreshStatus,
  refreshDraftPayouts,
} from "../api/payouts";
import { Button } from "../components/ui";
import { formatDate } from "../lib/format";
import { reasonCopy } from "../lib/reasonCopy";
import { queryKeys } from "../queryClient";
import styles from "./UiV2MonthWorkspace.module.css";
import { UiV2Panel } from "./UiV2Panel";

type PayoutOperation = {
  busy: boolean;
  unconfirmed: boolean;
  unknownResult?: boolean;
  result: DraftPayoutResult | null;
  resultDigest?: string;
  resultSourceVersion?: string;
  notice: string | null;
};

export function MonthDraftPayouts({
  monthId,
  closed,
  disabled = false,
  sourceVersion,
  current = false,
  onCalendarRead,
  onBusyChange,
}: {
  monthId: number;
  closed: boolean;
  disabled?: boolean;
  sourceVersion?: string;
  current?: boolean;
  onCalendarRead?: (rows: PayoutCalendarMonth[], refreshStatus?: PayoutRefreshStatus) => void;
  onBusyChange?: (busy: boolean) => void;
}) {
  const client = useQueryClient();
  const refreshHint = useId();
  const location = useLocation();
  const sourceParams = new URLSearchParams(location.search);
  sourceParams.set("month", String(monthId));
  sourceParams.set("panel", "brokers");
  sourceParams.delete("section");
  sourceParams.delete("step");
  const context = useQuery({
    queryKey: ["draft-payouts", monthId, sourceVersion, ...(current ? ["current"] : [])],
    queryFn: ({ signal }) =>
      current
        ? getDraftPayoutContext(monthId, signal, true)
        : getDraftPayoutContext(monthId, signal),
    retry: false,
  });
  const refreshStatus = useQuery({
    queryKey: ["payout-refresh-status", monthId],
    queryFn: () => getPayoutRefreshStatus(monthId),
    enabled: !current && !onCalendarRead,
    retry: false,
  });
  const calendar = useQuery({
    queryKey: ["draft-payout-calendar", monthId, ...(current ? ["current"] : [])],
    queryFn: async ({ signal }) => {
      const value = await (current
        ? listPayoutCalendar(monthId, "v1", signal, true)
        : listPayoutCalendar(monthId, "v1", signal));
      if (!Array.isArray(value) || value.some((month) => !Array.isArray(month.items)))
        throw new Error("Сохранённый календарь не подтверждён.");
      return value;
    },
    retry: false,
    enabled: !onCalendarRead,
  });
  const operationKey = [
    "draft-payout-operation",
    monthId,
    ...(current ? ["current"] : []),
  ] as const;
  const storageKey = `draft-payout-unconfirmed:${monthId}${current ? ":current" : ""}`;
  const wasUnconfirmed = (() => {
    try {
      return sessionStorage.getItem(storageKey);
    } catch {
      return null;
    }
  })();
  const operation = useQuery({
    queryKey: operationKey,
    queryFn: () =>
      ({ busy: false, unconfirmed: false, result: null, notice: null }) as PayoutOperation,
    enabled: false,
    initialData: {
      busy: false,
      unconfirmed: Boolean(wasUnconfirmed && wasUnconfirmed !== "unknown-reviewed"),
      unknownResult: Boolean(wasUnconfirmed && wasUnconfirmed !== "readback"),
      result: null,
      notice:
        wasUnconfirmed && wasUnconfirmed !== "unknown-reviewed"
          ? "Результат предыдущего запроса не подтверждён."
          : null,
    } as PayoutOperation,
    gcTime: Infinity,
  }).data;
  const { busy, unconfirmed, notice } = operation;
  const result =
    !context.isFetching &&
    operation.resultDigest === context.data?.view_digest &&
    operation.resultSourceVersion === sourceVersion
      ? operation.result
      : null;
  const setOperation = (patch: Partial<PayoutOperation>) => {
    const previous = client.getQueryData<PayoutOperation>(operationKey);
    const next = {
      busy: false,
      unconfirmed: false,
      result: null,
      notice: null,
      ...previous,
      ...patch,
    };
    try {
      if (next.unknownResult)
        sessionStorage.setItem(storageKey, next.unconfirmed ? "unknown" : "unknown-reviewed");
      else if (next.unconfirmed) sessionStorage.setItem(storageKey, "readback");
      else sessionStorage.removeItem(storageKey);
    } catch {
      /* Cache still protects navigation within this session. */
    }
    client.setQueryData<PayoutOperation>(operationKey, next);
  };
  const sourceVersionRef = useRef(sourceVersion);
  sourceVersionRef.current = sourceVersion;
  const generation = useRef(0);
  const inFlight = useRef(false);
  // biome-ignore lint/correctness/useExhaustiveDependencies: a changed month invalidates pending callbacks even when React reuses this instance.
  useLayoutEffect(() => {
    generation.current++;
    return () => {
      generation.current++;
    };
  }, [monthId]);
  useEffect(() => {
    const dependencies = [
      "broker-months",
      "source-intakes",
      "instruments",
      "positions",
      "instrument-market-mapping",
    ];
    const fingerprints = new Map(
      client
        .getQueryCache()
        .getAll()
        .filter((query) => dependencies.includes(String(query.queryKey[0])))
        .map((query) => [query.queryHash, JSON.stringify(query.state.data)]),
    );
    let active = true;
    let queued = false;
    let dependencyEpoch = 0;
    const readEpochs = new Map<string, number>();
    const invalidate = () => {
      if (queued) return;
      queued = true;
      // One global invalidation emits several dependency events and already
      // refetches this panel. Do not cancel/restart that read for every event.
      queueMicrotask(() => {
        queued = false;
        if (!active) return;
        void client.invalidateQueries({
          predicate: (query) =>
            ["draft-payouts", "draft-payout-calendar"].includes(String(query.queryKey[0])) &&
            query.queryKey[1] === monthId &&
            (readEpochs.get(query.queryHash) ?? 0) < dependencyEpoch,
        });
      });
    };
    const unsubscribe = client.getQueryCache().subscribe((event) => {
      if (event.type !== "updated") return;
      if (
        ["draft-payouts", "draft-payout-calendar"].includes(String(event.query.queryKey[0])) &&
        event.query.queryKey[1] === monthId
      ) {
        if (event.action.type === "fetch") readEpochs.set(event.query.queryHash, dependencyEpoch);
        // An initial GET without cached data may finish despite invalidation.
        // Its old snapshot must be followed by a read covering the later edit.
        if (
          event.action.type === "success" &&
          (readEpochs.get(event.query.queryHash) ?? 0) < dependencyEpoch
        )
          invalidate();
        return;
      }
      if (!dependencies.includes(String(event.query.queryKey[0]))) return;
      if (event.action.type === "invalidate") {
        dependencyEpoch++;
        invalidate();
        return;
      }
      if (event.action.type !== "success") return;
      const before = fingerprints.get(event.query.queryHash);
      const after = JSON.stringify(event.query.state.data);
      fingerprints.set(event.query.queryHash, after);
      if (event.action.manual || (before !== undefined && before !== after)) {
        dependencyEpoch++;
        invalidate();
      }
    });
    return () => {
      active = false;
      unsubscribe();
    };
  }, [client, monthId]);

  async function readSaved() {
    const [currentContext, currentCalendar, currentStatus] = await Promise.all([
      context.refetch({ throwOnError: true }),
      calendar.refetch({ throwOnError: true }),
      current ? Promise.resolve() : refreshStatus.refetch(),
    ]);
    if (!currentContext.data || !currentCalendar.data)
      throw new Error("Сохранённые данные не подтверждены.");
    onCalendarRead?.(currentCalendar.data, currentStatus?.data);
    return currentContext.data;
  }

  async function recover() {
    const operationGeneration = generation.current;
    try {
      await readSaved();
      if (operationGeneration === generation.current) {
        setOperation({ unconfirmed: false, notice: null });
      }
    } catch (error) {
      if (operationGeneration === generation.current)
        setOperation({ notice: formatApiError(error) });
    }
  }

  async function retireForecastReads() {
    // A lost reply or a failed readback can still follow a committed update.
    // Cancel first so a pending pre-write GET cannot refill a retired key.
    const calendarReads = [
      queryKeys.cashFlowLadder(monthId),
      ...(!current ? [queryKeys.riskAllocation(monthId)] : []),
    ];
    const summaryReads = current
      ? [queryKeys.incomePlanOverview(monthId), queryKeys.incomePlanSummary(monthId)]
      : [];
    await Promise.all(
      [...calendarReads, ...summaryReads].map((queryKey) => client.cancelQueries({ queryKey })),
    );
    // Calendar rows are reread explicitly. Fetch the matching totals only
    // when those rows arrive, never against the preceding calendar.
    for (const queryKey of calendarReads)
      void client.invalidateQueries({ queryKey, refetchType: "none" });
    for (const queryKey of summaryReads)
      void client.invalidateQueries({ queryKey, refetchType: "active" });
  }

  async function refresh() {
    const currentOperation = client.getQueryData<PayoutOperation>(operationKey);
    if (
      inFlight.current ||
      currentOperation?.busy ||
      currentOperation?.unconfirmed ||
      !ready ||
      !context.data
    )
      return;
    if (
      (window.history.state?.key ?? "default") !== location.key ||
      window.location.pathname !== location.pathname ||
      window.location.search !== location.search ||
      window.location.hash !== location.hash
    )
      return;
    const priorUnknown = Boolean(currentOperation?.unknownResult);
    inFlight.current = true;
    onBusyChange?.(true);
    setOperation({
      busy: true,
      result: null,
      notice: null,
      unconfirmed: true,
      unknownResult: true,
    });
    const guardUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", guardUnload);
    try {
      const saved = await (current
        ? refreshDraftPayouts(monthId, context.data.context_digest, true)
        : refreshDraftPayouts(monthId, context.data.context_digest)
      ).finally(retireForecastReads);
      setOperation({ unknownResult: priorUnknown });
      const readback = await readSaved();
      if (
        !saved.readback_digest ||
        readback.view_digest !== saved.readback_digest ||
        sourceVersionRef.current !== sourceVersion
      ) {
        setOperation({
          result: null,
          unconfirmed: false,
          notice:
            "Данные изменились во время обновления. Перечитанные данные доступны в календаре.",
        });
      } else {
        setOperation({
          result: saved,
          resultDigest: readback.view_digest,
          resultSourceVersion: sourceVersion,
          unconfirmed: false,
        });
      }
    } catch (error) {
      setOperation({
        notice: `Результат всего запроса не подтверждён. Часть прогнозов могла сохраниться. ${formatApiError(error)}`,
      });
    } finally {
      window.removeEventListener("beforeunload", guardUnload);
      inFlight.current = false;
      onBusyChange?.(false);
      setOperation({ busy: false });
    }
  }

  const reading = context.isFetching || calendar.isFetching;
  const ready =
    (current ? context.data?.status === "closed" : !closed && context.data?.status === "draft") &&
    !disabled &&
    !busy &&
    !unconfirmed &&
    !reading &&
    !context.isError &&
    !calendar.isError &&
    (context.data?.eligible_positions ?? 0) > 0;
  const canResolveReason =
    !closed &&
    !disabled &&
    !busy &&
    !unconfirmed &&
    !reading &&
    !context.isError &&
    context.data?.status === "draft" &&
    context.data.reporting_month_id === monthId;
  const issues =
    result?.items.filter((item) => item.reason_codes.length) ??
    context.data?.items.filter((item) => item.reason_codes.length) ??
    [];
  const checkedAt = current ? context.data?.forecast_as_of : refreshStatus.data?.forecast_as_of;
  return (
    <UiV2Panel
      id="month-draft-payouts"
      testIdPrefix="month"
      title={current ? "Текущий прогноз" : "Будущие выплаты"}
      eyebrow=""
      wide
    >
      <div className={styles.forecastContent}>
        {(current || !onCalendarRead) && (
          <p>
            {current && context.data
              ? `Количество на ${formatDate(context.data.snapshot_date)}. `
              : ""}
            {checkedAt
              ? `${current ? "Дата обновления прогноза" : "Дата сохранённого прогноза"}: ${formatDate(checkedAt.slice(0, 10))}`
              : "Дата сохранённого прогноза неизвестна."}
          </p>
        )}
        <div className={styles.forecastActions}>
          {current || (!closed && context.data?.status !== "closed") ? (
            <>
              <Button
                variant="primary"
                type="button"
                disabled={!ready}
                aria-describedby={onCalendarRead ? refreshHint : undefined}
                onClick={() => void refresh()}
              >
                {busy ? "Обновляем прогноз…" : "Обновить прогноз Т-Инвест"}
              </Button>
              {onCalendarRead && (
                <span id={refreshHint} className="muted">
                  Запросит обновление у Т-Инвест.
                </span>
              )}
            </>
          ) : null}
          {!onCalendarRead && (
            <Link to={`/v2/data/payouts?month=${monthId}`}>Календарь выплат</Link>
          )}
        </div>
        {unconfirmed && !busy && (
          <Button type="button" disabled={reading} onClick={() => void recover()}>
            Проверить сохранённые прогнозы
          </Button>
        )}
        {!closed &&
        context.data?.status !== "closed" &&
        context.data &&
        context.data.items.length === 0 ? (
          <p>
            Сначала сохрани позиции из брокерских выписок:{" "}
            <Link to={`/v2/close?${sourceParams}#month-source-review`}>Брокерские выписки</Link>.
          </p>
        ) : null}
        {current && context.data?.items.length === 0 && (
          <p>В снимке нет подтверждённых брокерских позиций для прогноза.</p>
        )}
        {reading && <p role="status">Читаем сохранённые данные…</p>}
        {(context.isError || calendar.isError) && (
          <div role="alert">
            Не удалось прочитать сохранённые данные.
            <details>
              <summary>Подробнее об ошибке</summary>
              {formatApiError(context.error ?? calendar.error)}
            </details>
          </div>
        )}
        {refreshStatus.isError && (
          <div role="alert">
            Не удалось прочитать статус автоматического обновления.
            <details>
              <summary>Подробнее об ошибке</summary>
              {formatApiError(refreshStatus.error)}
            </details>
          </div>
        )}
        {operation.unknownResult && !busy && (
          <p role="status">
            Результат предыдущего запроса неизвестен: он может ещё выполняться. Перечитывание
            показывает сохранённые данные, но не подтверждает его завершение.
          </p>
        )}
        {notice && (
          <div role="alert">
            Не удалось подтвердить результат. Часть данных могла сохраниться.
            <details>
              <summary>Подробнее об ошибке</summary>
              {notice}
            </details>
          </div>
        )}
        {result && (
          <p role="status">{`Обновлено позиций: ${result.summary.updated}; без изменений: ${result.summary.unchanged}.`}</p>
        )}
        {refreshStatus.data?.automatic_refresh &&
          ["error", "partial", "needs_review"].includes(
            refreshStatus.data.automatic_refresh.status,
          ) && (
            <div role="alert">
              При автоматическом обновлении часть данных могла остаться прежней.
              <details>
                <summary>Подробнее об ошибке</summary>
                {refreshStatus.data.automatic_refresh.reason_codes.map((code) => (
                  <p key={code}>{reasonCopy(code, { surface: "draftPayouts", closed }).message}</p>
                ))}
              </details>
            </div>
          )}
        {[true, false].map((isError) => {
          const group = issues.filter(
            (item) => ("status" in item && item.status === "error") === isError,
          );
          return (
            group.length > 0 && (
              <div role="alert" key={String(isError)}>
                <p>
                  {isError
                    ? "Не удалось обновить часть данных; они могли остаться прежними."
                    : "Некоторые данные требуют проверки и могли остаться прежними."}
                </p>
                <details>
                  <summary>{isError ? "Подробнее об ошибке" : "Подробнее"}</summary>
                  <ul>
                    {group.map((item) => (
                      <li key={item.position_snapshot_id}>
                        {item.account_name} ·{" "}
                        {item.short_name === undefined
                          ? item.instrument_name
                          : (item.short_name ?? "Без названия")}{" "}
                        · {item.isin}:{" "}
                        {item.reason_codes.map((code) => {
                          const copy = reasonCopy(code, {
                            surface: "draftPayouts",
                            closed,
                            actions: {
                              instrumentMapping: {
                                available: canResolveReason,
                                href: "/v2/data/catalogs",
                              },
                              payouts: {
                                available: canResolveReason,
                                href: `/v2/data/payouts?month=${monthId}`,
                              },
                            },
                          });
                          return (
                            <p key={code}>
                              {copy.message}
                              {copy.action && (
                                <>
                                  {" "}
                                  <Link to={copy.action.href}>{copy.action.label}</Link>
                                </>
                              )}
                            </p>
                          );
                        })}
                        <details>
                          <summary>Подробности</summary>
                          <code>{item.reason_codes.join(", ")}</code>
                        </details>
                      </li>
                    ))}
                  </ul>
                </details>
              </div>
            )
          );
        })}
      </div>
    </UiV2Panel>
  );
}
