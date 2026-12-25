import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useRef, useState } from "react";
import { Link, useLocation } from "react-router";

import { listAccounts } from "../api/accounts";
import { createBackup, listBackups } from "../api/backups";
import { formatApiError } from "../api/client";
import { getHealth } from "../api/health";
import { listInstruments } from "../api/instruments";
import type { BackupMetadata } from "../api/types";
import { spendingApi } from "../api/spending";
import { formatDate, formatMonthKey, pluralRu } from "../lib/format";
import { queryKeys } from "../queryClient";
import { dataAppPath } from "./monthSelection";
import styles from "./UiV2DataOverview.module.css";
import { UiV2Shell } from "./UiV2Shell";
import sheet from "./ReportSheet.module.css";
import { importPath, validMonth } from "./spending/common";
import { isQueryReady } from "./UiV2StateBlocks";

const icons = {
  catalogs: "M4 7V5a2 2 0 0 1 2-2h12v4M4 7h16v13H4zM20 11h-6v5h6M16 13.5h.5",
  rules: "M3 6h5m4 0h9M3 12h10m4 0h4M3 18h3m4 0h11M8 4h4v4H8ZM13 10h4v4h-4ZM6 16h4v4H6Z",
  sources: "M12 15V3m-5 5 5-5 5 5M4 14v6h16v-6",
  backup: "M12 2 3 6v5q0 6 9 11 9-5 9-11V6zM8 12l3 3 5-6",
  ai: "M5 2h10l4 4v16H5zM14 2v5h5M9 12h6M9 16h5",
  app: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18M12 11v5m0-9v1",
};

function Card({
  id,
  title,
  to,
  status,
  children,
}: {
  id: keyof typeof icons;
  title: string;
  to: string;
  status: ReactNode;
  children: ReactNode;
}) {
  return (
    <section className={sheet.section} aria-labelledby={`settings-${id}`}>
      <svg
        aria-hidden="true"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.7"
        strokeLinecap="round"
        strokeLinejoin="round"
      >
        <path d={icons[id]} />
      </svg>
      <div>
        <h2 id={`settings-${id}`}>
          <Link to={to}>{title}</Link>
        </h2>
        <p>{status}</p>
      </div>
      <div className={styles.actions}>{children}</div>
    </section>
  );
}

export default function UiV2DataOverviewPage() {
  const location = useLocation();
  const queryClient = useQueryClient();
  const backups = useQuery({
    queryKey: queryKeys.backups,
    queryFn: ({ signal }) => listBackups(signal),
  });
  const accounts = useQuery({
    queryKey: queryKeys.accounts,
    queryFn: ({ signal }) => listAccounts(signal),
  });
  const instruments = useQuery({
    queryKey: queryKeys.instruments,
    queryFn: ({ signal }) => listInstruments({}, signal),
  });
  const health = useQuery({ queryKey: ["health"], queryFn: ({ signal }) => getHealth(signal) });
  const categories = useQuery({
    queryKey: ["spending", "categories"],
    queryFn: ({ signal }) => spendingApi.categories(signal),
  });
  const rules = useQuery({
    queryKey: ["spending", "rules"],
    queryFn: ({ signal }) => spendingApi.rules(signal),
  });
  const history = useQuery({
    queryKey: ["spending", "latest"],
    queryFn: ({ signal }) => spendingApi.history(undefined, 12, undefined, signal),
  });
  const latest = isQueryReady(history) ? history.data?.items.at(-1) : undefined;
  const creating = useRef(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState(false);
  const latestBackup = isQueryReady(backups)
    ? [...(backups.data ?? [])].sort(
        (a, b) => Date.parse(b.created_at) - Date.parse(a.created_at),
      )[0]
    : undefined;
  const path = (section: Parameters<typeof dataAppPath>[0]) =>
    dataAppPath(section, undefined, location.search);

  async function makeBackup() {
    if (creating.current) return;
    creating.current = true;
    setSaving(true);
    setError(null);
    setSuccess(false);
    try {
      const backup = await createBackup();
      // The same operation and confirmed metadata as on Export and copies.
      queryClient.setQueryData<BackupMetadata[]>(queryKeys.backups, (current) => [
        backup,
        ...(current ?? []).filter((item) => item.id !== backup.id),
      ]);
      await backups.refetch();
      setSuccess(true);
    } catch (cause) {
      setError(formatApiError(cause));
    } finally {
      creating.current = false;
      setSaving(false);
    }
  }

  const rulesPath = `/v2/data/rules${location.search}`;
  const backupPath = `${path("files")}#files-backups-title`;
  const aiPath = `${path("files")}#files-exports-title`;
  const ruleCount = rules.data?.filter((rule) => rule.scope === "merchant").length;
  return (
    <UiV2Shell active="data" header={<h1>Настройки</h1>}>
      <div className={sheet.sheet}>
        <nav className={styles.cards} aria-label="Разделы настроек">
          <Card
            id="catalogs"
            title="Счета и инструменты"
            to={path("catalogs")}
            status={
              isQueryReady(accounts) && isQueryReady(instruments)
                ? `Счетов: ${accounts.data?.length} · инструментов: ${instruments.data?.length}`
                : accounts.isError || instruments.isError
                  ? "Справочники недоступны"
                  : "Загружаем справочники…"
            }
          >
            <Link to={path("catalogs")}>Справочники →</Link>
          </Card>
          <Card
            id="rules"
            title="Категории и правила"
            to={rulesPath}
            status={
              isQueryReady(categories) &&
              categories.data &&
              isQueryReady(rules) &&
              ruleCount !== undefined
                ? `${categories.data.length} ${pluralRu(categories.data.length, ["категория", "категории", "категорий"])} · ${ruleCount} ${pluralRu(ruleCount, ["правило", "правила", "правил"])}`
                : categories.isError || rules.isError
                  ? "Сведения о правилах недоступны"
                  : "Проверяем правила…"
            }
          >
            <Link to={rulesPath}>Управлять →</Link>
          </Card>
          <Card
            id="sources"
            title="Источники данных"
            to={path("sources")}
            status={
              latest
                ? latest.loaded
                  ? `${formatMonthKey(latest.month)} · ${latest.has_statement ? `счетов в выписках ${latest.statement_account_count}${latest.partial ? " · частично" : ""}` : "только ручной файл"}`
                  : "Выписок расходов пока нет"
                : history.isError
                  ? "Сведения о выписках недоступны"
                  : "Проверяем выписки…"
            }
          >
            <Link
              to={
                latest && validMonth(latest.month)
                  ? importPath(latest.month)
                  : "/v2/spending/import"
              }
            >
              Загрузить выписки →
            </Link>
            <Link to={path("sources")}>Актуальность →</Link>
          </Card>
          <Card
            id="backup"
            title="Резервная копия"
            to={backupPath}
            status={
              !isQueryReady(backups) ? (
                backups.isError ? (
                  "Сведения о копиях недоступны"
                ) : (
                  "Проверяем копии…"
                )
              ) : latestBackup ? (
                <>
                  Последняя копия{" "}
                  <time dateTime={latestBackup.created_at}>
                    {formatDate(latestBackup.created_at)}
                  </time>
                </>
              ) : (
                "Резервных копий пока нет"
              )
            }
          >
            <button disabled={saving} onClick={() => void makeBackup()} type="button">
              {saving ? "Создаём копию…" : "Создать копию"}
            </button>
            <Link to={backupPath}>Все копии →</Link>
            {error ? <p role="alert">{error}</p> : null}
            {success ? <p role="status">Резервная копия создана.</p> : null}
          </Card>
          <Card id="ai" title="Отчёт для AI" to={aiPath} status="Краткая и полная выгрузки">
            <Link to={aiPath}>Подготовить отчёт →</Link>
          </Card>
          <Card
            id="app"
            title="Приложение"
            to={path("app")}
            status={
              isQueryReady(health)
                ? `Версия ${health.data?.version}`
                : health.isError
                  ? "Версия недоступна"
                  : "Проверяем версию…"
            }
          >
            <Link to={path("app")}>Параметры →</Link>
            <Link to={`${path("app")}#diagnostics`}>Диагностика →</Link>
          </Card>
        </nav>
        <section className={sheet.section}>
          <h2>Планирование</h2>
          <nav className={styles.plan} aria-label="Планирование">
            <Link to="/v2/income/goals">
              Цели <span aria-hidden="true">›</span>
            </Link>
            <Link to="/v2/income/tax-iis">
              Налоги и ИИС <span aria-hidden="true">›</span>
            </Link>
            <Link to="/v2/returns?view=overview#benchmark">
              Сравнение с индексом <span>По счёту ›</span>
            </Link>
          </nav>
        </section>
      </div>
    </UiV2Shell>
  );
}
