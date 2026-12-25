import { reasonCopy } from "../lib/reasonCopy";
import { type ReactNode, useEffect, useRef, useState } from "react";
import { ApiClientError, formatApiError } from "../api/client";
import {
  confirmInvestmentReport,
  getInvestmentProofRequest,
  getInvestmentReports,
  type InvestmentProofAck,
  previewSourceReports,
  type SourceReportPreview,
} from "../api/sourceReportPreview";
import { SourceReportResults } from "./SourceReportResults";
import { Button, Field } from "./ui";

const pendingBase = "hermes-investment-proof-pending-v1";
export function SourceReportPreviewPanel({
  xmlFiles,
  onPendingChange,
  onSaved,
  monthPdf,
  bondReview,
}: {
  xmlFiles: File[];
  onPendingChange?: (pending: boolean) => void;
  onSaved?: () => void;
  monthPdf?: File | null;
  bondReview?: {
    scope: string;
    restriction: (preview: SourceReportPreview) => string | null;
  };
}) {
  // Recovery belongs to the original snapshot, independently of the open month uploader.
  const pendingKey = bondReview ? `${pendingBase}:bond:${bondReview.scope}` : pendingBase;
  const xml = xmlFiles;
  const [selectedPdf, setPdf] = useState<File | null>(null);
  const monthly = monthPdf !== undefined;
  const pdf = monthly ? monthPdf : selectedPdf;
  const [fromZero, setFromZero] = useState(false);
  const [result, setResult] = useState<SourceReportPreview | null>(null);
  const restriction = result && bondReview?.restriction(result);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [pending, setPending] = useState<{ request_id: string; preview_digest: string } | null>(
    () => {
      try {
        return JSON.parse(sessionStorage.getItem(pendingKey) ?? "null");
      } catch {
        return null;
      }
    },
  );
  const [replaceExisting, setReplaceExisting] = useState(false);
  const [saved, setSaved] = useState(false);
  const saving = useRef(false);
  useEffect(() => {
    onPendingChange?.(pending !== null);
  }, [pending, onPendingChange]);
  function release(intent: NonNullable<typeof pending>) {
    // A late response from a previous mount must not clear a newer request.
    if (sessionStorage.getItem(pendingKey) === JSON.stringify(intent))
      sessionStorage.removeItem(pendingKey);
    setPending(null);
  }
  async function acknowledged(ack: InvestmentProofAck, intent: NonNullable<typeof pending>) {
    if (
      ack.request_id !== intent.request_id ||
      ack.preview_digest !== intent.preview_digest ||
      ack.financial_authority !== "none" ||
      !ack.proof_ids.length
    )
      throw new Error(
        "Сохранение требует проверки квитанции и актуальности. Повтори чтение статуса.",
      );
    const readback = await getInvestmentReports();
    if (!ack.current) {
      release(intent);
      setResult(null);
      setError(
        bondReview
          ? "Сверка сохранена, но уже устарела или заменена. Проверь оригиналы заново."
          : "Сохранение подтверждено, но свидетельство уже устарело или заменено. Числа скрыты; повтори Preview оригиналов.",
      );
      onSaved?.();
      return;
    }
    if (
      !ack.proof_ids.every((id) =>
        readback.reports.some(
          (p) => p.proof_id === id && p.status === "current" && p.interval !== null,
        ),
      )
    )
      throw new Error(
        "Сохранено, но повторное чтение не подтвердило результат. Повтори чтение статуса.",
      );
    release(intent);
    setSaved(true);
    setResult(null);
    onSaved?.();
  }
  async function recover(intent = pending) {
    if (!intent || saving.current) return;
    saving.current = true;
    setError(null);
    try {
      await acknowledged(await getInvestmentProofRequest(intent.request_id), intent);
    } catch (cause) {
      if (
        cause instanceof ApiClientError &&
        cause.status === 404 &&
        cause.code === "investment_proof_request_not_found"
      ) {
        release(intent);
        setResult(null);
        setReplaceExisting(false);
        setError(
          bondReview
            ? "Запрос пока не найден. Проверь оригиналы заново. Прежний запрос не отменён."
            : "При чтении сохранённой записи запроса не найдено. Старый Preview сброшен; выполни новую явную проверку оригиналов. Это не отмена ранее отправленного запроса.",
        );
      } else setError(bondReview ? "Не удалось проверить статус сверки." : formatApiError(cause));
    } finally {
      saving.current = false;
    }
  }
  const initialRecovery = useRef(false);
  useEffect(() => {
    if (pending && !initialRecovery.current) {
      initialRecovery.current = true;
      void recover(pending);
    }
  });
  async function save() {
    const p = result?.persistence;
    if (
      !p?.available ||
      !p.form_token ||
      !p.preview_digest ||
      restriction ||
      pending ||
      saving.current ||
      (p.replacements.length > 0 && !replaceExisting)
    )
      return;
    const intent = {
      request_id: crypto.randomUUID().replaceAll("-", ""),
      preview_digest: p.preview_digest,
    };
    try {
      sessionStorage.setItem(pendingKey, JSON.stringify(intent));
      setPending(intent);
    } catch {
      setError("Не удалось запомнить запрос в браузере. Сверка не отправлена.");
      return;
    }
    saving.current = true;
    setError(null);
    try {
      await acknowledged(
        await confirmInvestmentReport({
          ...intent,
          form_token: p.form_token,
          replace_existing: replaceExisting,
          ...(monthPdf?.name ? { display_filename: monthPdf.name } : {}),
        }),
        intent,
      );
    } catch (cause) {
      setError(bondReview ? "Не удалось подтвердить сохранение сверки." : formatApiError(cause));
      if (
        cause instanceof ApiClientError &&
        cause.status === 409 &&
        /(?:form_expired|preview_changed|dependencies_changed|replacement_not_confirmed|classification_conflict)$/.test(
          cause.message,
        )
      ) {
        release(intent);
        setResult(null);
        if (bondReview) setError("Данные изменились. Повтори сверку оригиналов.");
      }
    } finally {
      saving.current = false;
    }
  }
  const generation = useRef(0);
  const request = useRef<AbortController | null>(null);
  useEffect(
    () => () => {
      generation.current++;
      request.current?.abort();
    },
    [],
  );
  useEffect(() => {
    // The shared XML input may select A -> B -> A while an earlier request resolves.
    void xmlFiles;
    void pdf;
    generation.current++;
    request.current?.abort();
    setBusy(false);
    setResult(null);
    setError(null);
    setReplaceExisting(false);
    setSaved(false);
  }, [xmlFiles, pdf]);

  function invalidate() {
    generation.current++;
    request.current?.abort();
    setBusy(false);
    setResult(null);
    setError(null);
    setReplaceExisting(false);
    setSaved(false);
  }
  async function inspect() {
    if (!pdf || !xml.length || busy || pending) return;
    invalidate();
    const current = generation.current;
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);
    try {
      const next = await previewSourceReports(xml, pdf, fromZero, controller.signal, !!bondReview);
      if (current === generation.current) setResult(next);
    } catch (cause) {
      if (current === generation.current)
        setError(
          bondReview
            ? "Не удалось сверить файлы. Проверь, что в инвестиционном PDF Альфы есть счета из XML и совпадает период."
            : monthly
              ? "Не удалось сверить выплаты. Проверь, что в инвестиционном отчёте Альфы есть счета из выписок и совпадает дата окончания. Исправленный файл можно добавить в разделе «Брокерские выписки» этого месяца."
              : formatApiError(cause),
        );
    } finally {
      if (current === generation.current) setBusy(false);
    }
  }
  const reportDetails = (content: ReactNode) => (
    <details>
      <summary>Подробности сверки</summary>
      {content}
    </details>
  );
  const content = (
    <>
      {bondReview ? null : monthly ? (
        pdf ? (
          <p>
            {pdf.name}
            {!xml.length &&
              " · Добавь выписки этих счетов в разделе «Брокерские выписки» этого месяца."}
          </p>
        ) : !pending ? (
          <p>
            Добавь инвестиционный отчёт Альфы в разделе «Брокерские выписки» этого месяца, чтобы
            сверить купоны и дивиденды.
          </p>
        ) : null
      ) : (
        <>
          <p>
            Выбери XML нужных счетов и один общий инвестиционный PDF. Для всей истории нужны длинные
            XML; для месяца — XML месяца и PDF с той же датой окончания. Остальные счета PDF
            пропускаются.
          </p>
          <p>
            Используются последние выбранные XML:{" "}
            {xml.map((file) => file.name).join(", ") || "выбери их выше"}.
          </p>
          <Field htmlFor="source-return-pdf" label="Загрузить PDF Альфы">
            <input
              id="source-return-pdf"
              type="file"
              accept=".pdf,application/pdf"
              disabled={pending !== null}
              onChange={(e) => {
                invalidate();
                setPdf(e.target.files?.[0] ?? null);
              }}
            />
          </Field>
          <label style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <input
              type="checkbox"
              style={{ width: "auto", margin: 0 }}
              checked={fromZero}
              disabled={pending !== null}
              onChange={(e) => {
                invalidate();
                setFromZero(e.target.checked);
              }}
            />{" "}
            XML содержит всю историю счёта с нулевых остатков до первых операций
          </label>
          <p>
            Preview сравнит историю с сохранёнными источниками. Выплаты повторно не создаются,
            CLOSED не меняются; закрывать старые месяцы для проверки истории не требуется. Результат
            этой проверки пока не сохраняется в финансовые данные.
          </p>
        </>
      )}
      {(!monthly || pdf || bondReview) && !saved && (
        <Button
          disabled={!pdf || !xml.length || xml.length > 8 || busy || pending !== null}
          onClick={() => void inspect()}
        >
          {busy
            ? "Проверяем…"
            : bondReview
              ? "Сверить выплаты и цены"
              : monthly
                ? "Сверить выплаты"
                : "Проверить XML и PDF"}
        </Button>
      )}
      {error && <p role="alert">{error}</p>}
      {pending && bondReview && !error ? (
        <p role="status">Проверяем сохранение сверки…</p>
      ) : (
        pending && (
          <p role="status">
            Сохранение ещё не подтверждено. Повторять отправку нельзя.{" "}
            <Button onClick={() => void recover()}>Проверить статус сохранения</Button>
          </p>
        )
      )}
      {saved && (
        <p role="status">
          {monthly
            ? "Сверка сохранена."
            : "PDF-связи сохранены и перечитаны. Доходность доступна после Reload, без повторных выплат и изменения CLOSED."}
        </p>
      )}
      {result && bondReview && (
        <p role="status">
          Строк выплат в PDF · {result.pdf_payout_rows}. Строк с ценами облигаций ·{" "}
          {result.pdf_bond_price_rows ?? "нет данных"}.
        </p>
      )}
      {result &&
        (monthly ? (
          reportDetails(<SourceReportResults result={result} />)
        ) : (
          <SourceReportResults result={result} />
        ))}
      {restriction && <p role="status">{restriction}</p>}
      {!restriction && result?.persistence && (
        <>
          {result.persistence.replacements.length > 0 && (
            <label>
              <input
                type="checkbox"
                checked={replaceExisting}
                disabled={pending !== null}
                onChange={(e) => setReplaceExisting(e.target.checked)}
              />
              Заменить сохранённую сверку для следующих счетов и периодов.{" "}
              {result.persistence.replacements
                .map((p) => `${p.source_account} · ${p.covered_from} — ${p.covered_to}`)
                .join("; ")}
              . Предыдущая запись останется в истории.
            </label>
          )}
          {!!result.persistence.reason_codes.length && (
            <details>
              <summary>Подробности сохранения</summary>
              <code>{result.persistence.reason_codes.join(", ")}</code>
            </details>
          )}
          {result.persistence.available ? (
            <Button
              disabled={
                pending !== null || (result.persistence.replacements.length > 0 && !replaceExisting)
              }
              onClick={() => void save()}
            >
              {monthly ? "Сохранить сверку" : "Сохранить PDF-связи"}
            </Button>
          ) : (
            <p>
              Сохранение:{" "}
              {result.persistence.reason_codes.map((code) => reasonCopy(code).message).join("; ")}.
              Если XML ещё не сохранён, используйте существующую загрузку выше и повтори Preview.
            </p>
          )}
        </>
      )}
    </>
  );
  return monthly ? (
    content
  ) : (
    <details>
      <summary>Расшифровка купонов и дивидендов — PDF Альфы</summary>
      {content}
    </details>
  );
}
