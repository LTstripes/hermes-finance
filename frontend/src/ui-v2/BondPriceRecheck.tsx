import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import type { SourceReportPreview } from "../api/sourceReportPreview";
import type { ReportingMonth } from "../api/types";
import { SourceReportPreviewPanel } from "../components/SourceReportPreviewPanel";
import { formatMonth } from "../lib/format";
import { lastDayOfMonth } from "../lib/period";
import styles from "./OwnerReference.module.css";
import layout from "./BondReference.module.css";

function savingRestriction(month: ReportingMonth, files: number, preview: SourceReportPreview) {
  const { pdf_period, intervals, persistence, pdf_bond_price_rows: prices } = preview;
  const first = `${month.year}-${String(month.month).padStart(2, "0")}-01`;
  const end = month.snapshot_date;
  // XML opening balances are dated the day before the reporting period.
  const opening = lastDayOfMonth(month.year, month.month - 1);
  const accounts = new Set(intervals.map((i) => i.source_account));
  if (
    pdf_period.covered_from !== first ||
    pdf_period.covered_to !== end ||
    intervals.length !== files ||
    intervals.some((i) => i.opening_date !== opening || i.closing_date !== end)
  )
    return "Периоды не совпадают. Нужны XML и PDF с первого числа по дату снимка.";
  if (
    accounts.size !== files ||
    preview.source_accounts.length !== files ||
    preview.source_accounts.some((account) => !accounts.has(account))
  )
    return "Выбери по одной оригинальной выписке XML для каждого счёта.";
  if (
    persistence?.replacements.some(
      (p) => !accounts.has(p.source_account) || p.covered_from !== first || p.covered_to !== end,
    )
  )
    return "Замена затронет другой счёт или период. Проверь оригиналы.";
  if (persistence?.reason_codes.includes("investment_proof_joint_xml_required"))
    return "Для общей сверки нужны XML всех счетов из прежней сверки за месяц.";
  if (
    persistence?.replacements.some((p) => p.same_source_evidence === false) ||
    persistence?.reason_codes.includes("investment_proof_price_evidence_changed")
  )
    return "Исходные документы или условия расчёта отличаются от прежней сверки. Проверь оригиналы.";
  if (prices == null || !Number.isSafeInteger(prices) || prices < 1)
    return "В PDF не нашлось подтверждённых цен облигаций. Сверка не сохранена.";
  if (persistence?.reason_codes.includes("investment_proof_already_saved"))
    return "Эта сверка уже сохранена.";
  if (!persistence?.available || !persistence.form_token || !persistence.preview_digest)
    return "Сохранение недоступно. Проверь, что выбраны исходные XML уже загруженных выписок.";
  return null;
}

export function BondPriceRecheck({
  month,
  disabled,
  pending,
  onPendingChange,
}: {
  month: ReportingMonth;
  disabled: boolean;
  pending: boolean;
  onPendingChange: (pending: boolean) => void;
}) {
  const [xml, setXml] = useState<File[]>([]);
  const [pdf, setPdf] = useState<File | null>(null);
  const client = useQueryClient();
  useEffect(() => () => onPendingChange(false), [onPendingChange]);
  return (
    <details>
      <summary>Сверить цены из PDF Альфы{pending && " · проверка сохранения"}</summary>
      <fieldset className={`${styles.content} ${layout.recheck}`} disabled={disabled}>
        <p>
          {formatMonth(month.year, month.month)} · Повторная сверка выплат и цен. Прежнюю связь с
          PDF можно заменить только с подтверждением. Финансовые итоги закрытого месяца не
          изменятся.
        </p>
        <div className={styles.fields}>
          <label>
            Исходные XML загруженных выписок
            <input
              type="file"
              accept=".xml"
              multiple
              disabled={pending}
              onChange={(e) => setXml(Array.from(e.target.files ?? []))}
            />
          </label>
          <label>
            Инвестиционный PDF Альфы
            <input
              type="file"
              accept=".pdf,application/pdf"
              disabled={pending}
              onChange={(e) => setPdf(e.target.files?.[0] ?? null)}
            />
          </label>
        </div>
        {xml.length > 8 && <p role="alert">За одну сверку можно выбрать до восьми XML.</p>}
        <SourceReportPreviewPanel
          xmlFiles={xml}
          monthPdf={pdf}
          bondReview={{
            scope: `${month.id}:${month.snapshot_date}`,
            restriction: (preview) => savingRestriction(month, xml.length, preview),
          }}
          onPendingChange={onPendingChange}
          onSaved={() => {
            for (const key of ["bond-reference", "source-returns", "returns", "broker-sources"])
              void client.invalidateQueries({ queryKey: [key] });
          }}
        />
      </fieldset>
    </details>
  );
}
