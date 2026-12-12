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

export function BrokerSourcesResult({
  files,
  fileCount,
}: {
  files: BrokerWorkflowFileResult[];
  fileCount: number;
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
  const fileStatuses = {
    processed: { label: "Принят", tone: "ok" },
    saved: { label: "Нужна проверка", tone: "unknown" },
    partial: { label: "Нужна проверка", tone: "unknown" },
    failed: { label: "Ошибка", tone: "missing" },
    unconfirmed: { label: "Нужна проверка", tone: "unknown" },
  } as const;

  return (
    <section aria-label="Результат">
      <h3>Результат</h3>
      <p>{pluralFiles(fileCount)} в месяце</p>
      {files.length ? (
        <ul aria-label="Файлы результата">
          {files.map((file) => {
            const status = fileStatuses[file.status];
            return (
              <li
                key={JSON.stringify([
                  file.name,
                  file.status,
                  file.intakeId ?? null,
                  file.accountId ?? null,
                  file.summary,
                ])}
              >
                <span>{file.name}</span> · <Badge tone={status.tone}>{status.label}</Badge>
              </li>
            );
          })}
        </ul>
      ) : null}
      {accounts.length ? (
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
                  <Td key={account.accountId}>{account.positions ?? 0}</Td>
                ))}
              </tr>
              <tr>
                <Th scope="row">Сделок</Th>
                {accounts.map((account) => (
                  <Td key={account.accountId}>{account.trades ?? 0}</Td>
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
                      (account.payouts ?? "0")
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
      ) : (
        <p>После обработки здесь появятся позиции, сделки, остатки, выплаты и пополнения.</p>
      )}
    </section>
  );
}
