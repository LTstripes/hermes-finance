import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo } from "react";
import { Link } from "react-router";

import { listAccounts } from "../api/accounts";
import { listInstruments } from "../api/instruments";
import type { Account, Instrument, ReportingMonth } from "../api/types";
import { confirmStatementApply } from "../api/statementImportVerification";
import { StatementImportPanel } from "../components/StatementImportPanel";
import type { AlfaStatementTransientOutcome } from "../components/month-close/statementOutcome";
import { formatMonth } from "../lib/format";
import { queryKeys } from "../queryClient";
import styles from "./UiV2PayoutForecast.module.css";

export function UiV2StatementImportSection({
  closeStepActive,
  month,
  onApplyingChange,
  onOutcome,
  outcome,
  returnPath,
}: {
  closeStepActive: boolean;
  month: ReportingMonth;
  onApplyingChange: (applying: boolean) => void;
  onOutcome: (outcome: AlfaStatementTransientOutcome | null) => void;
  outcome: AlfaStatementTransientOutcome | null;
  returnPath: string | null;
}) {
  const client = useQueryClient();
  const accountsQuery = useQuery({
    queryKey: queryKeys.accounts,
    queryFn: ({ signal }) => listAccounts(signal),
  });
  const instrumentsQuery = useQuery({
    queryKey: queryKeys.activeInstruments,
    queryFn: ({ signal }) => listInstruments({ active: true }, signal),
  });

  const accounts: Account[] = accountsQuery.data ?? [];
  const instruments: Instrument[] = instrumentsQuery.data ?? [];
  const targetPeriod = useMemo(
    () => ({ year: month.year, month: month.month }),
    [month.year, month.month],
  );

  return (
    <div className={styles.statement}>
      <p className="muted">
        Строки PDF применяются в месяц, соответствующий дате события из отчёта. В этом рабочем окне
        доступны только строки за «{formatMonth(month.year, month.month)}»: строки других отчётных
        месяцев остаются видимыми, но не выбираются и не применяются. Перед показом успеха
        приложение повторно загружает этот месяц, его инвестиционные потоки и готовность к закрытию;
        запись без активной связи со строкой отчёта не считается применённой.
      </p>
      <p>
        Для загрузки брокерской выписки в выбранный месяц перейди к месячным выпискам:{" "}
        <Link to={`/v2/close?month=${month.id}&panel=brokers`}>Загрузить в месяце…</Link>
      </p>
      <StatementImportPanel
        accounts={accounts}
        instruments={instruments}
        readOnly={month.status === "closed"}
        onApplied={async () => {
          await client.invalidateQueries({ refetchType: "none" });
        }}
        onApplyingChange={onApplyingChange}
        onInstrumentsChange={(next) => client.setQueryData(queryKeys.activeInstruments, next)}
        onOutcome={onOutcome}
        targetPeriod={targetPeriod}
        verifyApplied={(verification) => confirmStatementApply(month.id, verification)}
      />
      {closeStepActive && returnPath && outcome ? (
        <div className="statement-import__wizard-outcome" role="status">
          <div>
            <strong>Результат проверки PDF Alfa</strong>
            <p>
              {outcome.kind === "applied"
                ? `Выбранные строки применены: ${outcome.selectedCount}. Сохранённые факты будут повторно показаны в закрытии после обновления.`
                : "Подходящих выплат не найдено. Этот результат не сохранён и не отмечает шаг выполненным."}
            </p>
          </div>
          <Link
            className="btn btn--secondary"
            state={{ alfaStatementOutcome: outcome }}
            to={returnPath}
          >
            Продолжить к закрытию
          </Link>
        </div>
      ) : null}
    </div>
  );
}

export { confirmStatementApply } from "../api/statementImportVerification";
export type {
  StatementApplyExpectation,
  StatementApplyVerification,
} from "../api/statementImportVerification";
