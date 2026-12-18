import { getCloseReadiness, getMonth } from "./months";
import { listInvestmentFlows } from "./investmentFlows";
import type { StatementApplyItem } from "./statementImport";

/** Exact submitted identity and target for one native statement row. */
export type StatementApplyExpectation = {
  natural_identity: string | null;
  material_fingerprint: string | null;
  expected_hermes_account_id: number | null;
  expected_hermes_instrument_id: number | null;
};

export type StatementApplyVerification = {
  submittedCount: number;
  selectedCount: number;
  items: StatementApplyItem[];
  expectations: StatementApplyExpectation[];
};

/**
 * Authoritative post-apply readback for one native statement import (#567).
 * Success requires an exact one-to-one result and an active source link.
 */
export async function confirmStatementApply(
  monthId: number,
  verification: StatementApplyVerification,
): Promise<void> {
  const { submittedCount, selectedCount, items, expectations } = verification;
  if (items.length !== selectedCount || selectedCount !== submittedCount) {
    throw new Error("сервер подтвердил не весь отправленный набор строк");
  }
  if (expectations.length !== submittedCount) {
    throw new Error("ожидания отправленных строк не совпали с набором");
  }

  const expectationByIdentity = new Map(
    expectations.map((expectation) => [expectation.natural_identity ?? "", expectation]),
  );
  const seenIdentities = new Set<string>();
  for (const item of items) {
    const identity = item.natural_identity ?? "";
    if (seenIdentities.has(identity)) {
      throw new Error("результат содержит повторную natural_identity");
    }
    seenIdentities.add(identity);
    const expectation = expectationByIdentity.get(identity);
    if (!expectation) {
      throw new Error("результат импорта не сопоставляется с отправленными строками");
    }
    if (
      expectation.material_fingerprint == null ||
      item.material_fingerprint !== expectation.material_fingerprint
    ) {
      throw new Error("material_fingerprint результата не совпал с отправленной строкой");
    }
  }
  if (seenIdentities.size !== expectationByIdentity.size) {
    throw new Error("результат не содержит всех отправленных строк");
  }

  const [rereadMonth, flows, readiness] = await Promise.all([
    getMonth(monthId),
    listInvestmentFlows(monthId),
    getCloseReadiness(monthId),
  ]);

  if (rereadMonth.id !== monthId) {
    throw new Error("получен другой отчётный месяц");
  }
  if (flows.some((flow) => flow.reporting_month_id !== monthId)) {
    throw new Error("повторная загрузка месяца вернула запись другого месяца");
  }

  const flowById = new Map(flows.map((flow) => [flow.id, flow]));

  for (const item of items) {
    const flow = flowById.get(item.investment_cash_flow_id);
    if (!flow) {
      throw new Error(
        `применённая запись #${item.investment_cash_flow_id} не найдена в повторно загруженном месяце`,
      );
    }
    const expectation = expectationByIdentity.get(item.natural_identity ?? "");
    if (!expectation) {
      throw new Error("результат импорта не сопоставляется с отправленными строками");
    }
    if (
      flow.account_id !== expectation.expected_hermes_account_id ||
      flow.instrument_id !== expectation.expected_hermes_instrument_id
    ) {
      throw new Error("сохранённая запись не совпала с ожидаемыми счётом и инструментом");
    }
    const link = flow.statement_link;
    if (!link) {
      throw new Error(`у записи #${item.investment_cash_flow_id} нет связи со строкой отчёта`);
    }
    if (link.status !== "active") {
      throw new Error("связь записи со строкой отчёта не активна");
    }
    if (link.applied_statement_event_id !== item.applied_statement_event_id) {
      throw new Error("связь записи указывает на другое событие отчёта");
    }
  }

  if (
    readiness.year !== rereadMonth.year ||
    readiness.month !== rereadMonth.month ||
    readiness.snapshot_date !== rereadMonth.snapshot_date ||
    readiness.status !== rereadMonth.status
  ) {
    throw new Error("готовность к закрытию не совпала с повторно загруженным месяцем");
  }
}
