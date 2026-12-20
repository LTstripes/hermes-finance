import type { BrokerSource } from "../../api/brokerSources";
import { Badge, Button, Table, Td, Th } from "../ui";
import styles from "./SourceIntakeUpload.module.css";

export type BrokerSourceDisplayStatus = "accepted" | "needs_review" | "error" | "stale";

export type BrokerSourceFileRow = {
  key: string;
  source: BrokerSource;
  fileType: "XML" | "PDF";
  kindLabel: string;
  filename: string | null;
  status: BrokerSourceDisplayStatus;
  summary?: string;
  accountMapping: boolean;
  accountMappingDisabled: boolean;
  deletionReason?: string;
  deleteDisabled: boolean;
};

export type BrokerSourceAttentionRow = {
  key: string;
  name: string;
  status: "error" | "needs_review";
  summary: string;
};

const STATUS_COPY: Record<BrokerSourceDisplayStatus, string> = {
  accepted: "Принят",
  needs_review: "Нужна проверка",
  error: "Ошибка",
  stale: "Устарел",
};

const STATUS_TONE = {
  accepted: "ok",
  needs_review: "unknown",
  error: "missing",
  stale: "stale",
} as const;

export function BrokerSourcesFileTable({
  rows,
  attentionRows,
  pending,
  error,
  refreshUnconfirmed = false,
  closed,
  onRetry,
  onMapAccount,
  onDelete,
}: {
  rows: BrokerSourceFileRow[];
  attentionRows: BrokerSourceAttentionRow[];
  pending: boolean;
  error: boolean;
  refreshUnconfirmed?: boolean;
  closed: boolean;
  onRetry: () => void;
  onMapAccount: (source: BrokerSource) => void;
  onDelete: (source: BrokerSource) => void;
}) {
  const hasFileList = pending || error || refreshUnconfirmed || rows.length > 0;
  return (
    <>
      {hasFileList ? (
        <section aria-label="Файлы месяца">
          <h3>
            Загруженные файлы{pending || error || refreshUnconfirmed ? "" : ` · ${rows.length}`}
          </h3>
          <div className={styles.tableScroll}>
            <Table
              className={
                closed ? `${styles.fileTable} ${styles.fileTableClosed}` : styles.fileTable
              }
            >
              <thead>
                <tr>
                  <Th scope="col">Файл</Th>
                  <Th scope="col">Статус и итог</Th>
                  {!closed ? <Th scope="col">Действия</Th> : null}
                </tr>
              </thead>
              <tbody>
                {pending ? (
                  <tr>
                    <Td colSpan={closed ? 2 : 3}>Загружаем файлы…</Td>
                  </tr>
                ) : error ? (
                  <tr>
                    <Td colSpan={closed ? 2 : 3}>
                      <div role="alert" className={styles.fileError}>
                        <span>Не удалось прочитать файлы месяца.</span>
                        <Button type="button" variant="secondary" size="sm" onClick={onRetry}>
                          Повторить
                        </Button>
                      </div>
                    </Td>
                  </tr>
                ) : (
                  <>
                    {refreshUnconfirmed ? (
                      <tr>
                        <Td colSpan={closed ? 2 : 3}>
                          <div role="alert" className={styles.fileError}>
                            <span>Данные не обновлены. Не удалось прочитать файлы месяца.</span>
                            <Button type="button" variant="secondary" size="sm" onClick={onRetry}>
                              Повторить
                            </Button>
                          </div>
                        </Td>
                      </tr>
                    ) : null}
                    {rows.map((row) => (
                      <tr key={row.key}>
                        <Td className={styles.filenameCell}>
                          <strong>{row.kindLabel}</strong>
                          <small>{row.fileType}</small>
                          {row.filename ? <small>{row.filename}</small> : null}
                        </Td>
                        <Td>
                          <Badge className={styles.statusBadge} tone={STATUS_TONE[row.status]}>
                            {STATUS_COPY[row.status]}
                          </Badge>
                          {row.summary ? (
                            <small className={styles.fileSummary}>{row.summary}</small>
                          ) : null}
                          {row.accountMapping && !closed ? (
                            <Button
                              type="button"
                              variant="secondary"
                              size="sm"
                              disabled={row.accountMappingDisabled}
                              onClick={() => onMapAccount(row.source)}
                            >
                              Сопоставить счёт
                            </Button>
                          ) : null}
                          {row.deletionReason ? (
                            <small className={styles.deleteReason}>{row.deletionReason}</small>
                          ) : null}
                        </Td>
                        {!closed ? (
                          <Td className={styles.actionCell}>
                            <Button
                              type="button"
                              variant="ghost"
                              size="sm"
                              className={styles.deleteButton}
                              aria-label={`Удалить файл ${row.filename ?? row.kindLabel}`}
                              disabled={row.deleteDisabled}
                              onClick={() => onDelete(row.source)}
                            >
                              <svg aria-hidden="true" viewBox="0 0 20 20" width="16" height="16">
                                <path
                                  d="M4 6h12m-10 0 .6 10h6.8L14 6M8 6V4h4v2m-3 3v4m2-4v4"
                                  fill="none"
                                  stroke="currentColor"
                                  strokeLinecap="round"
                                  strokeLinejoin="round"
                                  strokeWidth="1.5"
                                />
                              </svg>
                            </Button>
                          </Td>
                        ) : null}
                      </tr>
                    ))}
                  </>
                )}
              </tbody>
            </Table>
          </div>
        </section>
      ) : null}
      {attentionRows.length ? (
        <section aria-label="Последняя загрузка">
          <h3>Последняя загрузка</h3>
          <ul>
            {attentionRows.map((row) => (
              <li key={row.key}>
                {row.name} · <Badge tone={STATUS_TONE[row.status]}>{STATUS_COPY[row.status]}</Badge>
                <p>{row.summary}</p>
              </li>
            ))}
          </ul>
        </section>
      ) : null}
    </>
  );
}
