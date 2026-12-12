import type { ReactNode } from "react";
import type { BrokerWorkflowFileResult } from "../../api/brokerMonthlyWorkflow";
import { Badge, Table, Td, Th } from "../ui";
import { moneyText } from "../../ui-v2/valueFormat";

import styles from "./SourceIntakeUpload.module.css";

function pluralFiles(count: number) {
  const mod100 = count % 100;
  const mod10 = count % 10;
  const noun =
    mod100 >= 11 && mod100 <= 14
      ? "файлов"
      : mod10 === 1
        ? "файл"
        : mod10 >= 2 && mod10 <= 4
          ? "файла"
          : "файлов";
  return `${count} ${noun}`;
}

function countLabel(rows: BrokerWorkflowFileResult[], key: "positions" | "trades") {
  if (rows.some((row) => row[key] == null || !Number.isSafeInteger(row[key])))
    return "не подтверждено";
  return rows.reduce((sum, row) => sum + (row[key] ?? 0), 0).toLocaleString("ru-RU");
}

function payoutSummary(rows: BrokerWorkflowFileResult[]) {
  if (rows.some((row) => row.payoutsStatus === "needs_review")) return "нужна проверка";
  if (rows.every((row) => row.payoutsStatus === "unavailable")) return "нет данных";
  const values = rows
    .filter((row) => row.payoutsStatus === "ready")
    .map((row) => row.payouts?.trim())
    .filter((value): value is string => !!value);
  return values.length === rows.length ? values.join(", ") : "не подтверждено";
}

export function BrokerSourcesResult({
  files,
  fileCount,
  pdfSummary,
  children,
}: {
  files: BrokerWorkflowFileResult[];
  fileCount: number;
  pdfSummary?: string;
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
      const latest = rows.at(-1);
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
    ? `Счета: ${accounts.length} · позиций: ${countLabel(accounts, "positions")} · выплат: ${payoutSummary(accounts)}`
    : null;
  const summary = [accountSummary, pdfSummary, pluralFiles(fileCount)].filter(Boolean).join(" · ");

  return (
    <details data-testid="broker-sources-result-details">
      <summary>{`Подробная сводка по счетам · ${summary}`}</summary>
      <div className={styles.resultDetails}>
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
