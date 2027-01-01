import { useState } from "react";
import type { FileProblem, PendingDecision, SpendingPreview } from "../../api/spending";
import { Button, Table, Td, Th } from "../../components/ui";
import { pluralRu } from "../../lib/format";
import sheet from "../ReportSheet.module.css";
import { UiV2Notice } from "../UiV2StateBlocks";
import { spendingMonthForm } from "../uiV2Copy";
import { BankCoverage, Money, rangeText } from "./common";
import { previewProblem, unreadableReason } from "./previewCopy";
import { PendingPayments } from "./PendingPayments";
import styles from "./Spending.module.css";
import { PreviewRowText } from "./SpendingExceptions";

const incomeLabels: Record<string, string> = {
  salary: "Зарплата",
  advance: "Аванс",
  vacation: "Отпускные",
  annual_bonus: "Годовая премия",
  bonus: "Премия",
  travel_reimbursement: "Возмещение командировочных",
};

export function TotalChange({ preview }: { preview: SpendingPreview }) {
  return (
    <>
      Расходы за {spendingMonthForm(preview.month, "accusative")}:{" "}
      <Money exact value={preview.total_before} empty="не загружено" /> →{" "}
      <Money exact value={preview.total_after} empty="Недоступно" />
      {preview.delta && (
        <>
          {" "}
          · изменение <Money exact value={preview.delta} />
        </>
      )}
    </>
  );
}

export function FormatErrors({ preview }: { preview: SpendingPreview }) {
  const statementRows = preview.file_errors.filter(
    (error) => error.file === "statement" && error.line !== undefined,
  );
  const fileErrors = preview.file_errors.filter((error) => error.line === undefined);
  if (statementRows.length) fileErrors.push(statementRows[0]);
  return fileErrors.map((error) => {
    const problem = previewProblem(error, preview.month, statementRows.length);
    return (
      <div key={`${error.file}:${error.code}`}>
        <UiV2Notice title={problem.title} alert>
          {problem.text}
        </UiV2Notice>
        {error.line !== undefined && (
          <ul>
            {statementRows.map((row) => (
              <li key={row.line}>Строка {row.line}</li>
            ))}
          </ul>
        )}
      </div>
    );
  });
}
export function UnreadableRows({
  rows,
  skipped,
  disabled,
  onSkip,
}: {
  rows: FileProblem[];
  skipped: boolean;
  disabled: boolean;
  onSkip: (next: boolean) => void;
}) {
  if (!rows.length) return null;
  return (
    <div className={styles.group}>
      <h3>Строки, которые не удалось прочитать</h3>
      <ul>
        {rows.map((row) => (
          <li key={row.line}>
            Строка {row.line}: {unreadableReason(row.code)}
          </li>
        ))}
      </ul>
      <label>
        <input
          type="checkbox"
          checked={skipped}
          disabled={disabled}
          onChange={(event) => onSkip(event.target.checked)}
        />{" "}
        Пропустить эти строки и применить остальное
      </label>
    </div>
  );
}

function SetDetails({ set }: { set: SpendingPreview["sets"][number] }) {
  const [expanded, setExpanded] = useState(false);
  if (!set.added_items?.length && !set.changed_items?.length) return null;
  const changes: SpendingPreview["sets"][number]["changed_items"] = [
    ...(set.changed_items ?? []),
    ...(set.added_items ?? []),
  ];
  return (
    <details className={styles.group} onToggle={(e) => setExpanded(e.currentTarget.open)}>
      <summary>{set.label} · новые и изменённые операции</summary>
      {expanded && (
        <ul>
          {changes.map((row) => {
            const previous = row.previous;
            return (
              <li key={`${row.fingerprint}:${row.ordinal}`}>
                <strong>{previous ? "Изменится" : "Добавится"} · </strong>
                <PreviewRowText row={row} />
                {previous && previous.status !== row.status ? (
                  <strong>
                    {" "}
                    · {previous.status || "Без статуса"} → {row.status || "Без статуса"}
                  </strong>
                ) : (
                  row.status && ` · ${row.status}`
                )}
                {previous && previous.category !== row.category && (
                  <> · раньше {previous.category}</>
                )}
                {previous && previous.description !== row.description && (
                  <> · было «{previous.description}»</>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </details>
  );
}

export function PreviewDetails({
  preview,
  confirmed,
  setConfirmed,
  partial,
  setPartial,
  onPending,
  disabled,
  onSeparate,
}: {
  preview: SpendingPreview;
  confirmed: boolean;
  setConfirmed: (confirmed: boolean) => void;
  partial: boolean;
  setPartial: (value: boolean) => void;
  onPending: (choices: PendingDecision[]) => void;
  disabled: boolean;
  onSeparate: (entryId: number) => void;
}) {
  const removed = preview.sets.flatMap((set) => set.removed_items);
  const range = rangeText(preview.coverage);
  const outside = rangeText(preview.out_of_month);
  const automatic = preview.entry_links.filter((link) => link.automatic);
  return (
    <>
      <strong>
        <TotalChange preview={preview} />
      </strong>
      <Table className={styles.dataTable}>
        <thead>
          <tr>
            {["Набор", "Добавится", "Изменится", "Исчезнет", "Расходы набора"].map(
              (label, index) => (
                <Th key={label} numeric={index > 0}>
                  {label}
                </Th>
              ),
            )}
          </tr>
        </thead>
        <tbody>
          {preview.sets.map((set, index) => (
            // biome-ignore lint/suspicious/noArrayIndexKey: The API returns sets in stable account order, with masked labels that may coincide.
            <tr key={`${set.label}:${index}`}>
              <Td>{set.label}</Td>
              <Td numeric>{set.added || "—"}</Td>
              <Td numeric>{set.changed || "—"}</Td>
              <Td numeric>{set.removed || "—"}</Td>
              <Td numeric>
                {set.total_before && (
                  <>
                    <Money exact value={set.total_before} /> →{" "}
                  </>
                )}
                <Money exact value={set.total_after} />
              </Td>
            </tr>
          ))}
        </tbody>
      </Table>
      <BankCoverage accounts={preview.statement_coverage} />
      {preview.sets.map((set, index) => (
        // biome-ignore lint/suspicious/noArrayIndexKey: The source order is stable. Masked account names may coincide.
        <SetDetails key={`${preview.preview_id}:${index}`} set={set} />
      ))}
      {preview.sets.map(
        (set) =>
          set.control && (
            <div key={set.label} className={styles.group}>
              <h3>Сверка выписки · {set.label}</h3>
              {set.closing_mismatch && (
                <div className={styles.warning}>
                  <strong>Конечный остаток в шапке расходится с операциями</strong>
                  <p>
                    По строкам всего документа <Money exact value={set.closing_mismatch.ledger} />,
                    в шапке <Money exact value={set.closing_mismatch.bank} />. Разница{" "}
                    <Money exact value={set.closing_mismatch.difference} />. Первая проверенная
                    операция · страница {set.closing_mismatch.page}, строка{" "}
                    {set.closing_mismatch.operation}.
                  </p>
                  <p>
                    Начальный остаток, обороты и остатки после каждой операции сошлись. Разница в
                    расходы не попадёт. Счёт останется отмечен как частичный до исправленной
                    выписки.
                  </p>
                  <label>
                    <input
                      type="checkbox"
                      checked={partial}
                      disabled={disabled}
                      onChange={(event) => setPartial(event.target.checked)}
                    />{" "}
                    Принимаю проверенные операции Сбера за выбранный месяц и сохранение исходного
                    PDF на этом компьютере
                  </label>
                </div>
              )}
              <p>
                На начало <Money exact value={set.control.opening} /> · Поступило{" "}
                <Money exact value={set.control.credits} /> · Списано{" "}
                <Money exact value={set.control.debits} /> · На конец{" "}
                <Money exact value={set.control.closing} />
              </p>
              {Object.entries(set.income_by_kind ?? {}).map(([kind, amount]) => (
                <p key={kind}>
                  {incomeLabels[kind]} <Money exact value={amount} />
                </p>
              ))}
              <p className={sheet.muted}>
                Суммы показаны для сверки. Доходы в отчёте за месяц не изменятся.
              </p>
            </div>
          ),
      )}
      {preview.out_of_month.count > 0 && (
        <details className={sheet.muted}>
          <summary>
            Вне {spendingMonthForm(preview.month, "genitive")}: {preview.out_of_month.count}{" "}
            {pluralRu(preview.out_of_month.count, ["строка", "строки", "строк"])} — не записываются
          </summary>
          {outside}
        </details>
      )}
      {preview.technical.count > 0 && (
        <details className={sheet.muted}>
          <summary>
            Технические операции: {preview.technical.count} — не траты (переводы между своими
            счетами, погашение кредита, проценты на остаток)
          </summary>
          <ul>
            {preview.technical.items.map((row) => (
              <li key={row.id}>
                <PreviewRowText row={row} /> ·{" "}
                {row.kind === "interest"
                  ? "Проценты на остаток"
                  : row.kind === "repayment"
                    ? "Погашение кредита"
                    : "Перевод между своими счетами"}
              </li>
            ))}
          </ul>
        </details>
      )}
      {preview.pending_items?.length ? (
        <PendingPayments
          key={preview.revision}
          items={preview.pending_items}
          disabled={disabled}
          onChoose={onPending}
        />
      ) : (
        preview.processing.count > 0 && (
          <p className={sheet.muted}>
            В обработке: {preview.processing.count}{" "}
            {pluralRu(preview.processing.count, ["операция", "операции", "операций"])} на{" "}
            <Money exact value={preview.processing.amount} />. Решения можно проверить в расходах
            месяца.
          </p>
        )
      )}
      {!preview.coverage.full && preview.statement_coverage?.length ? (
        <p className={styles.coverageWarning}>
          По одному или нескольким счетам нет подтверждения за весь месяц. Учтены известные
          операции.
        </p>
      ) : (
        !preview.coverage.full &&
        range && (
          <p className={styles.coverageWarning}>
            Файл покрывает {range}: месяц будет помечен „частично“
          </p>
        )
      )}
      {automatic.length > 0 && (
        <details className={sheet.muted}>
          <summary>Связано автоматически: {automatic.length}</summary>
          {automatic.map((link) => (
            <div className={styles.actions} key={link.expense_entry_id}>
              {link.entry_category} · <Money exact value={link.month_amount} /> ·{" "}
              <Money exact value={link.diary_amount} />
              <Button
                variant="ghost"
                disabled={disabled}
                onClick={() => onSeparate(link.expense_entry_id)}
              >
                Отменить связь
              </Button>
            </div>
          ))}
        </details>
      )}
      {preview.blocking.needs_removal_confirmation && (
        <div className={styles.warning}>
          <strong>
            <span className={styles.warningIcon} aria-hidden="true">
              ⚠{" "}
            </span>
            {preview.removed === 1
              ? "Исчезнет 1 ранее загруженная операция"
              : `Исчезнут ${preview.removed} ранее загруженные операции`}
            {preview.removed === 1 ? " — её нет в новом файле." : " — их нет в новом файле."}
          </strong>
          <ul>
            {removed.map((row) => (
              <li key={`${row.fingerprint}:${row.ordinal}`}>
                <PreviewRowText row={row} />
              </li>
            ))}
          </ul>
          <label>
            <input
              type="checkbox"
              checked={confirmed}
              disabled={disabled}
              onChange={(event) => setConfirmed(event.target.checked)}
            />{" "}
            Понимаю, эти операции будут удалены из трат
          </label>
        </div>
      )}
    </>
  );
}
