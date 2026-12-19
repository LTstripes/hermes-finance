import type { ReactNode } from "react";
import type { BrokerWorkflowFileResult } from "../../api/brokerMonthlyWorkflow";
import { Badge, Table, Td, Th } from "../ui";
import { moneyText } from "../../ui-v2/valueFormat";

import styles from "./SourceIntakeUpload.module.css";

function countLabel(rows: BrokerWorkflowFileResult[], key: "positions" | "trades") {
  if (rows.some((row) => row[key] == null || !Number.isSafeInteger(row[key])))
    return "не подтверждено";
  const total = rows.reduce((sum, row) => sum + (row[key] ?? 0), 0);
  return Number.isSafeInteger(total) ? total.toLocaleString("ru-RU") : "не подтверждено";
}

function payoutSummary(rows: BrokerWorkflowFileResult[]) {
  if (rows.some((row) => row.payoutsStatus === "needs_review")) return "нужна проверка";
  if (rows.every((row) => row.payoutsStatus === "unavailable")) return "нет данных";
  const counts = rows.map((row) => {
    if (row.payoutsStatus !== "ready" || row.payouts == null) return null;
    const match = /^(\d+)(?:\s+записано)?$/.exec(row.payouts.trim());
    if (!match) return null;
    const count = Number(match[1]);
    return Number.isSafeInteger(count) ? count : null;
  });
  if (counts.some((count) => count === null)) return "не подтверждено";
  const total = counts.reduce<number>((sum, count) => sum + (count ?? 0), 0);
  return Number.isSafeInteger(total) ? total.toLocaleString("ru-RU") : "не подтверждено";
}

export function BrokerSourcesResult({
  files,
  readError = false,
  children,
}: {
  files: BrokerWorkflowFileResult[];
  readError?: boolean;
  children?: ReactNode;
}) {
  const grouped = new Map<number, BrokerWorkflowFileResult[]>();
  for (const row of files) {
    if (row.accountId === undefined) continue;
    const accountRows = grouped.get(row.accountId) ?? [];
    accountRows.push(row);
    grouped.set(row.accountId, accountRows);
  }
  const accounts = [...grouped.entries()]
    .map(([accountId, rows]) => {
      const latest =
        [...rows].reverse().find((row) => row.positions != null && row.trades != null) ??
        rows.at(-1);
      if (!latest) return null;
      return {
        ...latest,
        accountId,
        payoutsStatus: rows.some((row) => row.payoutsStatus === "needs_review")
          ? ("needs_review" as const)
          : rows.some((row) => row.payoutsStatus === "ready")
            ? ("ready" as const)
            : ("unavailable" as const),
        fundingTransferStatus: rows.some((row) => row.fundingTransferStatus === "needs_review")
          ? ("needs_review" as const)
          : ("none" as const),
        payouts: rows.find((row) => row.payoutsStatus === "ready")?.payouts ?? latest.payouts,
      };
    })
    .filter((account): account is NonNullable<typeof account> => account !== null)
    .sort((a, b) => (a.accountName ?? "").localeCompare(b.accountName ?? "", "ru"));

  if (accounts.length === 0 && !children) return null;

  const accountSummary = accounts.length
    ? `Счета: ${accounts.length} · позиций: ${countLabel(accounts, "positions")} · сделок: ${countLabel(accounts, "trades")} · выплат: ${payoutSummary(accounts)}`
    : children
      ? "Подробная сверка PDF"
      : "Подробная сводка по счетам";
  const summary =
    accounts.length > 0 ? `Подробная сводка по счетам · ${accountSummary}` : accountSummary;
  const labelledSummary = readError ? `Данные не обновлены · ${summary}` : summary;

  return (
    <details data-testid="broker-sources-result-details">
      <summary className={styles.resultSummary}>{labelledSummary}</summary>
      <div className={styles.resultDetails}>
        {readError ? (
          <p role="status">
            Показан последний доступный результат. Обнови список файлов, чтобы проверить его
            актуальность.
          </p>
        ) : null}
        {accounts.length ? (
          <section aria-label="Результат">
            <h3>Сводка по счетам</h3>
            <div className={styles.tableScroll}>
              <Table className={styles.resultTable}>
                <thead>
                  <tr>
                    <Th scope="col">Данные</Th>
                    {accounts.map((account) => (
                      <Th scope="col" key={account.accountId}>
                        {account.accountName}
                      </Th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  <tr>
                    <Th scope="row">Позиций</Th>
                    {accounts.map((account) => (
                      <Td key={account.accountId}>
                        {account.positions == null ? "Не подтверждено" : account.positions}
                      </Td>
                    ))}
                  </tr>
                  <tr>
                    <Th scope="row">Сделок</Th>
                    {accounts.map((account) => (
                      <Td key={account.accountId}>
                        {account.trades == null ? "Не подтверждено" : account.trades}
                      </Td>
                    ))}
                  </tr>
                  <tr>
                    <Th scope="row">Остаток</Th>
                    {accounts.map((account) => (
                      <Td key={account.accountId}>
                        {account.endingCash == null
                          ? "Не подтверждён"
                          : moneyText({ amount: account.endingCash, currency: "RUB" })}
                      </Td>
                    ))}
                  </tr>
                  <tr>
                    <Th scope="row">Выплаты</Th>
                    {accounts.map((account) => (
                      <Td key={account.accountId}>
                        {account.payoutsStatus === "needs_review" ? (
                          <Badge className={styles.statusBadge} tone="unknown">
                            Нужна проверка
                          </Badge>
                        ) : account.payoutsStatus === "unavailable" ? (
                          "Нет данных"
                        ) : (
                          (account.payouts ?? "Не подтверждено")
                        )}
                      </Td>
                    ))}
                  </tr>
                  <tr>
                    <Th scope="row">Пополнения и переводы</Th>
                    {accounts.map((account) => (
                      <Td key={account.accountId}>
                        {account.fundingTransferStatus === "needs_review" ? (
                          <Badge className={styles.statusBadge} tone="unknown">
                            Нужна проверка
                          </Badge>
                        ) : (
                          "Нет к подтверждению"
                        )}
                      </Td>
                    ))}
                  </tr>
                </tbody>
              </Table>
            </div>
          </section>
        ) : null}
        {children}
      </div>
    </details>
  );
}
