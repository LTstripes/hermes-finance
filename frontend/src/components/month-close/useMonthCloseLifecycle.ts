import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { ApiClientError, formatApiError } from "../../api/client";
import { type MonthCloseWorkflow, useMonthCloseWorkflow } from "../../api/monthCloseWorkflow";
import { closeMonth, getMonth, reopenMonth } from "../../api/months";
import type { ReportingMonth, ReportingMonthStatus } from "../../api/types";
import { queryKeys } from "../../queryClient";

type Lifecycle = "close" | "reopen";
const WORKFLOW_CONTRACT_VERSION = "monthly_close_workflow_v1";

function assertLifecycleWorkflowIdentity(
  workflow: MonthCloseWorkflow,
  expectedMonthId: number,
  expectedPeriod?: Pick<ReportingMonth, "year" | "month">,
): MonthCloseWorkflow {
  if (workflow.contract_version !== WORKFLOW_CONTRACT_VERSION) {
    throw new Error("Состояние закрытия имеет неподдерживаемую версию. Действие отменено.");
  }
  if (
    workflow.month.id !== expectedMonthId ||
    (expectedPeriod &&
      (workflow.month.year !== expectedPeriod.year ||
        workflow.month.month !== expectedPeriod.month))
  ) {
    throw new Error("Получено состояние другого месяца. Действие отменено.");
  }
  const periodMatches = (period: Pick<ReportingMonth, "id" | "year" | "month">) =>
    period.id === workflow.month.id &&
    period.year === workflow.month.year &&
    period.month === workflow.month.month;
  if (
    (workflow.final_review.available &&
      (!periodMatches(workflow.final_review.month_header) ||
        workflow.final_review.month_header.status !== workflow.month.status)) ||
    (workflow.outlook && !periodMatches(workflow.outlook.source_month))
  ) {
    throw new Error("Получено состояние другого месяца. Действие отменено.");
  }
  return workflow;
}

function assertPersistedMonthIdentity(
  persisted: ReportingMonth,
  expectedMonthId: number,
  expectedStatus: ReportingMonthStatus,
  expectedPeriod?: Pick<ReportingMonth, "year" | "month">,
) {
  if (
    persisted.id !== expectedMonthId ||
    (expectedPeriod &&
      (persisted.year !== expectedPeriod.year || persisted.month !== expectedPeriod.month))
  ) {
    throw new Error("Изменение подтверждено для другого месяца. Новое состояние не доказано.");
  }
  if (persisted.status !== expectedStatus) {
    throw new Error("Новое состояние месяца не подтверждено.");
  }
}

/**
 * Non-optimistic lifecycle for the Month workspace.
 * Refresh the authoritative review before the dialog and check the month's
 * identity/status before the command; POST revalidates financial guards
 * under its writer reservation. Verify persisted status, invalidate, then refetch.
 */
export function useMonthCloseLifecycle(
  monthId: number | null,
  expectedPeriod?: Pick<ReportingMonth, "year" | "month">,
) {
  const workflowQuery = useMonthCloseWorkflow(monthId, { includeChecklist: true });
  const queryClient = useQueryClient();
  const [pendingLifecycle, setPendingLifecycle] = useState<Lifecycle | null>(null);
  const [lifecycleBusy, setLifecycleBusy] = useState(false);
  const [preparingClose, setPreparingClose] = useState(false);
  const [lifecycleError, setLifecycleError] = useState<string | null>(null);
  const [lifecycleRecovery, setLifecycleRecovery] = useState(false);
  const { refetch } = workflowQuery;
  const identityKey = `${monthId}:${expectedPeriod?.year}:${expectedPeriod?.month}`;
  const currentIdentity = useRef(identityKey);
  const previousIdentity = useRef(identityKey);
  const expectedReadback = useRef<ReportingMonthStatus | null>(null);
  const protocolError = useRef<string | null>(null);
  currentIdentity.current = identityKey;
  useEffect(() => {
    if (previousIdentity.current === identityKey) return;
    previousIdentity.current = identityKey;
    setPendingLifecycle(null);
    setLifecycleError(null);
    expectedReadback.current = null;
    protocolError.current = null;
    setLifecycleRecovery(false);
  }, [identityKey]);

  // A lost ACK is resolved by the ordinary workflow GET. No command is replayed.
  useEffect(() => {
    const expected = expectedReadback.current;
    const value = workflowQuery.data;
    if (!expected || !value || workflowQuery.isFetching || workflowQuery.isError) return;
    try {
      assertLifecycleWorkflowIdentity(value, monthId as number, expectedPeriod);
      if (value.month.status !== expected) return;
      expectedReadback.current = null;
      setLifecycleRecovery(false);
      setLifecycleError(protocolError.current);
      void queryClient.invalidateQueries({
        predicate: (query) => query.queryKey[0] !== "month-close-workflow",
        refetchType: "none",
      });
      void queryClient.invalidateQueries({ queryKey: queryKeys.months });
    } catch {
      /* Another identity is never completion evidence. */
    }
  }, [
    workflowQuery.data,
    workflowQuery.isFetching,
    workflowQuery.isError,
    monthId,
    expectedPeriod,
    queryClient,
  ]);

  async function refetchAuthoritativeWorkflow(): Promise<MonthCloseWorkflow> {
    if (monthId === null) throw new Error("Месяц для действия не выбран.");
    const result = await refetch();
    if (currentIdentity.current !== identityKey) {
      throw new Error("Выбранный месяц изменился. Действие отменено.");
    }
    if (result.error) throw result.error;
    if (!result.data) throw new Error("Актуальное состояние месяца не получено.");
    return assertLifecycleWorkflowIdentity(result.data, monthId, expectedPeriod);
  }

  function closeIsAllowed(current: MonthCloseWorkflow): boolean {
    return current.month.status === "draft" && current.readiness.can_close;
  }

  async function prepareClose() {
    if (!workflowQuery.data || preparingClose || lifecycleBusy || expectedReadback.current) return;
    setPreparingClose(true);
    setLifecycleError(null);
    try {
      const latest = await refetchAuthoritativeWorkflow();
      if (latest.month.status === "closed") {
        setLifecycleError("Месяц уже закрыт в другой вкладке. Состояние обновлено.");
      } else if (!closeIsAllowed(latest)) {
        setLifecycleError("Состояние месяца изменилось. Обнови данные и повтори действие.");
      } else {
        setPendingLifecycle("close");
      }
    } catch (error) {
      setLifecycleError(formatApiError(error));
    } finally {
      setPreparingClose(false);
    }
  }

  function requestReopen() {
    if (!workflowQuery.data || lifecycleBusy || expectedReadback.current) return;
    setLifecycleError(null);
    setPendingLifecycle("reopen");
  }

  async function confirmLifecycle() {
    if (
      !pendingLifecycle ||
      !workflowQuery.data ||
      lifecycleBusy ||
      expectedReadback.current ||
      monthId === null
    )
      return;
    setLifecycleBusy(true);
    setLifecycleError(null);
    protocolError.current = null;
    let acknowledged = false;
    try {
      // The full final review was read before the dialog. Rebuilding it here
      // repeats advisory calculations; the writer must recheck hard guards anyway.
      const latest = await getMonth(monthId);
      if (currentIdentity.current !== identityKey) {
        throw new Error("Выбранный месяц изменился. Действие отменено.");
      }
      assertLifecycleWorkflowIdentity(
        queryClient.getQueryData<MonthCloseWorkflow>(
          queryKeys.monthCloseWorkflowWithChecklist(monthId),
        ) ?? workflowQuery.data,
        monthId,
        expectedPeriod,
      );
      assertPersistedMonthIdentity(latest, monthId, latest.status, expectedPeriod);
      if (pendingLifecycle === "close" && latest.status !== "draft") {
        await refetchAuthoritativeWorkflow();
        await queryClient.invalidateQueries({ queryKey: ["month-editor", monthId] });
        setPendingLifecycle(null);
        setLifecycleError(
          latest.status === "closed"
            ? "Месяц уже закрыт в другой вкладке. Состояние обновлено."
            : "Состояние месяца изменилось. Обнови данные и повтори действие.",
        );
        return;
      }
      if (pendingLifecycle === "reopen" && latest.status !== "closed") {
        await refetchAuthoritativeWorkflow();
        await queryClient.invalidateQueries({ queryKey: ["month-editor", monthId] });
        setPendingLifecycle(null);
        setLifecycleError("Месяц уже открыт для редактирования. Состояние обновлено.");
        return;
      }

      expectedReadback.current = pendingLifecycle === "close" ? "closed" : "draft";
      setLifecycleRecovery(true);
      const persisted =
        pendingLifecycle === "close" ? await closeMonth(monthId) : await reopenMonth(monthId);
      acknowledged = true;
      const expectedStatus = pendingLifecycle === "close" ? "closed" : "draft";
      try {
        assertPersistedMonthIdentity(persisted, monthId, expectedStatus, expectedPeriod);
      } catch (error) {
        protocolError.current = formatApiError(error);
        throw error;
      }

      await queryClient.invalidateQueries({ refetchType: "none" });
      // Refresh the month list in parallel with authoritative readback.
      // Unrelated summaries must not hold up the Close result.
      void queryClient.invalidateQueries({ queryKey: queryKeys.months });
      const refreshed = await refetchAuthoritativeWorkflow().catch((error) => {
        // A valid later read can recover month state, but cannot retroactively
        // confirm a response that identified a different financial period.
        if (!(error instanceof ApiClientError)) protocolError.current = formatApiError(error);
        throw error;
      });
      if (refreshed.month.status !== expectedStatus) {
        throw new Error("Актуальное состояние месяца не совпало с полученными данными.");
      }
      await queryClient.invalidateQueries({
        predicate: (query) => query.queryKey[0] !== "month-close-workflow",
        refetchType: "none",
      });
      await queryClient.invalidateQueries({ queryKey: ["month-editor", monthId] });
      setPendingLifecycle(null);
    } catch (error) {
      if (
        !acknowledged &&
        error instanceof ApiClientError &&
        error.status >= 400 &&
        error.status < 500
      ) {
        expectedReadback.current = null;
        setLifecycleRecovery(false);
      }
      await queryClient.invalidateQueries({ queryKey: ["month-editor", monthId] });
      setPendingLifecycle(null);
      setLifecycleError(formatApiError(error));
      try {
        await refetchAuthoritativeWorkflow();
      } catch {
        // Query state retains the authoritative failure, including a possible 404.
      }
    } finally {
      setLifecycleBusy(false);
    }
  }

  return {
    cancelLifecycle: () => setPendingLifecycle(null),
    confirmLifecycle,
    lifecycleBusy,
    lifecycleError,
    lifecycleRecovery,
    recoverLifecycle: () => void refetch(),
    pendingLifecycle,
    prepareClose,
    preparingClose,
    requestReopen,
    workflowQuery,
  };
}
