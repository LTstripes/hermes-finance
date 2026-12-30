import { useEffect, useRef, useState } from "react";
import {
  type AnnualDocument,
  type AnnualReport,
  type AnnualPreview,
  annualReport,
  confirmAnnual,
  previewAnnual,
} from "../api/annualTaxFacts";
import { ApiClientError } from "../api/client";
import styles from "./UiV2TaxIis.module.css";

export const labels = {
  match: "Совпадает",
  different: "Расходится",
  missing: "Нет подтверждения",
  incomparable: "Несравнимо",
};

function title(doc: AnnualDocument, report: AnnualReport) {
  if (doc.format === "alfa_archive")
    return `Архивная выписка${doc.id ? ` №${doc.id}` : ""} · ${doc.year} · для общей сверки Альфы`;
  if (doc.format === "alfa_xml" && doc.scope === "agent")
    return `Отчёт Альфы · ${doc.year} · по всем договорам вне ИИС`;
  return doc.format === "alfa_pdf"
    ? `Общая справка Альфы · ${doc.year} · по всем счетам`
    : `Отчёт Альфы · ${doc.year} · ${report.account_name} №${report.account_id}`;
}

function consent(doc: AnnualDocument, report: AnnualReport) {
  switch (doc.format) {
    case "alfa_xml":
      if (doc.scope === "agent")
        return `Подтверждаю сводный отчёт Альфы за ${doc.year} год по всем договорам вне ИИС`;
      return `Подтверждаю, что отчёт за ${doc.year} год относится к счёту «${report.account_name}» №${report.account_id}`;
    case "alfa_pdf":
      return `Подтверждаю справку Альфы за ${doc.year} год по налоговому агенту в целом, без отнесения суммы к отдельному счёту`;
    case "alfa_archive":
      return `Подтверждаю дивиденды и списания НДФЛ архивного счёта за ${doc.year} год только для сверки Альфы. Счёт остаётся вне портфеля.`;
  }
}

function Values({ doc }: { doc: Pick<AnnualDocument, "values"> }) {
  return (
    <dl className={styles.annualValues}>
      {doc.values.map(({ label, value }) => (
        <div key={label}>
          <dt>{label}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}

export function AnnualChecks({
  report,
  annual,
  withdraw,
}: {
  report: AnnualReport;
  annual: NonNullable<AnnualReport["annual"]>;
  withdraw: (doc: AnnualDocument) => void;
}) {
  const { checks, documents } = annual;
  const differences = checks.filter((check) => check.state === "different");
  const matches = checks.filter((check) => check.state === "match");
  const outstanding = checks.length - differences.length - matches.length;
  return (
    <>
      {checks.length > 0 && (
        <>
          <div className={styles.context}>
            <strong>Сверка за {report.tax_year} год</strong>
            <span>
              Совпало {matches.length} из {checks.length}
            </span>
            {differences.length > 0 && (
              <strong className={styles.annualDifference}>Расхождений {differences.length}</strong>
            )}
            {outstanding > 0 && <span>Не удалось сопоставить {outstanding}</span>}
          </div>
          <table aria-label="Сверка за год" className={styles.factsTable}>
            <thead>
              <tr>
                <th scope="col">Показатель</th>
                <th scope="col">Документ</th>
                <th scope="col">С чем сверяем</th>
                <th scope="col">Сверка</th>
              </tr>
            </thead>
            <tbody>
              {checks.map((row) => (
                <tr key={row.code}>
                  <th scope="row">
                    {row.label}
                    {row.scope === "agent" && <small>Сводно по Альфе</small>}
                    <details>
                      <summary>Источники</summary>
                      <p>{row.source}</p>
                      {row.scope !== "agent" && <p>{row.target}</p>}
                      {row.state === "match" && <p>{row.reason}</p>}
                    </details>
                  </th>
                  <td>{row.document ?? "—"}</td>
                  <td>
                    {row.record ?? "—"}
                    {row.scope === "agent" && <small>{row.target}</small>}
                  </td>
                  <td data-state={row.state}>
                    <strong>{labels[row.state]}</strong>
                    {row.state !== "match" && <small>{row.reason}</small>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
      {documents.map((doc) => (
        <details className={styles.annualMore} key={doc.id}>
          <summary>
            {title(doc, report)}
            {doc.versions > 1 && ` · версий ${doc.versions}`}
          </summary>
          {doc.notice && <p className={styles.nonAggregateNote}>{doc.notice}</p>}
          {doc.issued_on && <p>Дата справки · {doc.issued_on.split("-").reverse().join(".")}</p>}
          <Values doc={doc} />
          {!!doc.history?.length && (
            <details className={styles.annualMore}>
              <summary>Предыдущие версии</summary>
              {doc.history.map((version) => (
                <div key={version.id}>
                  <strong>
                    Версия №{version.id}
                    {version.withdrawn && " · отозвана"}
                  </strong>
                  {!!version.values.length && <Values doc={version} />}
                </div>
              ))}
            </details>
          )}
          <button
            type="button"
            className={styles.toolbarButton}
            onClick={() => {
              if (
                window.confirm(
                  `Отозвать документ «${title(doc, report)}»? Он перестанет участвовать в сверке. История версий сохранится.`,
                )
              )
                withdraw(doc);
            }}
          >
            Отозвать документ
          </button>
        </details>
      ))}
      <p className={styles.nonAggregateNote}>
        {report.account_type === "iis"
          ? "Загрузи годовой XML по ИИС. Для общей справки Альфы выбери брокерский счёт."
          : "Загрузи сводный XML Альфы по операциям вне ИИС и общую справку в PDF. Выписки архивных договоров можно добавить отдельно. Они не изменят портфель."}{" "}
        По одному файлу до 4 МБ.
      </p>
    </>
  );
}

function staleAccount(error: unknown) {
  return (
    error instanceof ApiClientError &&
    (error.code === "annual_tax_scope_changed" || error.status === 404)
  );
}

function message(error: unknown) {
  if (error instanceof ApiClientError) {
    if (error.status === 413) return "Выбери файл размером до 4 МБ.";
    switch (error.code) {
      case "annual_tax_wrong_year":
        return "Год в документе отличается от выбранного. Проверь год сверки.";
      case "annual_tax_xml_scope":
        return "Отчёт относится к другому виду счёта. Для сводного XML выбери брокерский счёт, для отчёта ИИС — свой ИИС.";
      case "annual_tax_pdf_brokerage":
        return "Для справки PDF выбери брокерский счёт.";
      case "annual_tax_archive_scope":
        return "Нужна выписка отдельного счёта вне портфеля.";
      case "annual_tax_other_account":
        return "Документ уже привязан к другому счёту. Проверь выбранный счёт.";
      case "annual_tax_invalid_file":
        return "Не удалось распознать документ Альфы. Проверь файл или добавь строку вручную.";
    }
    if (error.status === 409) return "Документ изменился. Перечитай сверку и выбери файл заново.";
  }
  return "Не удалось проверить документ. Проверь год, счёт и формат файла.";
}

type ImportProps = {
  report: AnnualReport;
  file: File;
  saving: boolean;
  setSaving: (saving: boolean) => void;
  guard: (active: boolean) => void;
  refresh: (reselect: boolean) => void;
  finish: (latest?: AnnualReport, status?: string) => void;
};

export function AnnualImport({
  report,
  file,
  saving,
  setSaving,
  refresh,
  finish,
  guard,
}: ImportProps) {
  const [preview, setPreview] = useState<AnnualPreview>();
  const [error, setError] = useState("");
  const [approved, setApproved] = useState(false);
  const [accepted, setAccepted] = useState<number>();
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    heading.current?.focus();
    if (file.size > 4 * 1024 * 1024 || !file.size) {
      guard(false);
      setError("Выбери непустой файл размером до 4 МБ.");
      return;
    }
    const controller = new AbortController();
    void previewAnnual(report, file, controller.signal)
      .then((result) => {
        if (controller.signal.aborted) return;
        if (
          result.document.year !== report.tax_year ||
          (result.document.format !== "alfa_xml" && report.account_type !== "brokerage")
        ) {
          guard(false);
          setError("Документ не подходит для выбранного счёта или года.");
          return;
        }
        if (result.duplicate) guard(false);
        setPreview(result);
      })
      .catch((e) => {
        if (controller.signal.aborted) return;
        guard(false);
        if (staleAccount(e)) refresh(true);
        else setError(message(e));
      });
    return () => controller.abort();
  }, [file, report, refresh, guard]);

  async function confirm() {
    if (!preview || !approved || preview.duplicate || saving) return;
    setSaving(true);
    setError("");
    let id = accepted;
    try {
      if (id === undefined) {
        id = (await confirmAnnual(report, file, preview.token)).id;
        setAccepted(id);
        guard(false);
      }
      const latest = await annualReport(report.account_id, report.tax_year);
      if (
        latest.scope !== report.scope ||
        latest.account_name !== report.account_name ||
        latest.account_type !== report.account_type
      ) {
        refresh(true);
        return;
      }
      const current = latest.annual?.documents.find(
        (doc) =>
          doc.format === preview.document.format &&
          doc.year === report.tax_year &&
          (doc.id === id || doc.history?.some((v) => v.id === id)),
      );
      if (!current) throw new Error();
      finish(
        latest,
        current.id === id
          ? "Документ сохранён. Сверка обновлена."
          : "После сохранения документ изменился. Показана актуальная версия.",
      );
    } catch (e) {
      if (staleAccount(e)) refresh(true);
      else if (id !== undefined)
        setError(
          "Документ сохранён. Не удалось обновить сверку. Повтори проверку без новой записи.",
        );
      else if (!(e instanceof ApiClientError) || !e.status || e.status >= 500)
        setError("Ответ не получен. Документ мог сохраниться. Перечитай сверку.");
      else setError(message(e));
    } finally {
      setSaving(false);
    }
  }

  return (
    <section className={styles.accountCard}>
      <h3 ref={heading} tabIndex={-1}>
        Проверка документа Альфы
      </h3>
      {error && <p role="alert">{error}</p>}
      {!preview && !error && <p role="status">Проверяю файл…</p>}
      {preview && (
        <>
          <p>{title(preview.document, report)}</p>
          <Values doc={preview.document} />
          <p className={styles.nonAggregateNote}>{preview.notice}</p>
          {preview.duplicate ? (
            <p role="status">Такой документ уже есть. Повторно сохранять его не нужно.</p>
          ) : (
            !error &&
            accepted === undefined && (
              <>
                {preview.previous_id !== null && (
                  <p>Новая версия заменит текущую. Предыдущая останется в истории.</p>
                )}
                <label className={styles.annualConsent}>
                  <input
                    type="checkbox"
                    disabled={saving}
                    checked={approved}
                    onChange={(e) => setApproved(e.target.checked)}
                  />
                  {consent(preview.document, report)}
                </label>
              </>
            )
          )}
        </>
      )}
      <div className={styles.factFields}>
        {preview && !preview.duplicate && (!error || accepted !== undefined) && (
          <button
            type="button"
            className={styles.toolbarButton}
            disabled={!approved || saving}
            onClick={() => void confirm()}
          >
            {saving
              ? "Обновляю сверку…"
              : accepted !== undefined
                ? "Повторить проверку"
                : preview.previous_id !== null
                  ? "Заменить документ"
                  : "Сохранить документ"}
          </button>
        )}
        {preview && (error || preview.duplicate) ? (
          <button
            type="button"
            className={styles.toolbarButton}
            disabled={saving}
            onClick={() => refresh(false)}
          >
            Перечитать
          </button>
        ) : (
          <button
            type="button"
            className={styles.toolbarButton}
            disabled={saving}
            onClick={() => finish()}
          >
            Отмена
          </button>
        )}
      </div>
    </section>
  );
}
