import { useEffect, useRef, useState } from "react";
import { brokerPackage, type PackageAccount, type PackageReview } from "../../api/brokerPackage";
import { ApiClientError } from "../../api/client";
import { formatDate, formatMoney } from "../../lib/format";
import { Button, Table, Td, Th } from "../ui";
import styles from "./SourceIntakeUpload.module.css";

function rubles(minor: string) {
  const digits = minor.replace(/^-/, "").padStart(3, "0");
  return formatMoney(
    `${minor.startsWith("-") ? "-" : ""}${digits.slice(0, -2)}.${digits.slice(-2)}`,
  );
}

const sections = {
  "4_Transfers": "пустой раздел переводов",
  "5_UFSR": "сообщение о подключении",
  source_bookkeeping: "служебные строки без движения денег",
};
const statuses = {
  not_saved: "сначала сохрани инвестиционный отчёт",
  stale: "сверь отчёт заново после изменения данных",
  unavailable: "недостаточно данных",
  partial: "данные неполные",
  provisional: "доступна предварительная оценка",
};
const states = { pending: "К учёту", accepted: "Учтено", declined: "Исключено ранее" };

function Account({ row }: { row: PackageAccount }) {
  const conflicts = row.position_checks?.filter((p) => p.mismatch).length ?? 0;
  return (
    <article className={styles.workflowResult}>
      <h4>
        {row.account_name} · {row.source_account}
      </h4>
      <p>
        XML сохранён. Позиций — {row.positions}, остаток денег — {rubles(row.closing_cash_kopecks)}.{" "}
        <strong>{row.base_accepted ? "Уже в черновике" : "К записи в черновик"}</strong>
      </p>
      {!!row.position_checks?.length && (
        <details open={conflicts > 0}>
          <summary>
            {conflicts
              ? "Проверь расхождения по позициям · " + conflicts
              : "Позиции в XML и PDF совпадают"}
          </summary>
          {conflicts > 0 && (
            <p role="alert">
              Для учёта используются позиции из XML. Сверь дату расчёта сделок и оценку на конец
              периода.
            </p>
          )}
          {row.position_checks.map((p) => (
            <p key={p.isin}>
              <b>{p.isin}</b> · XML {p.xml_quantity ?? "—"} шт. ·{" "}
              {p.xml_kopecks === null ? "—" : rubles(p.xml_kopecks)}
              {p.mismatch && (
                <>
                  {" "}
                  · PDF {p.pdf_quantity ?? "—"} шт. ·{" "}
                  {p.pdf_kopecks === null ? "—" : rubles(p.pdf_kopecks)}
                </>
              )}
            </p>
          ))}
        </details>
      )}
      <p>
        Сделок в выписке — {row.trades}.{" "}
        {row.prior_trades > 0 && (
          <>Из прошлого периода — {row.prior_trades}, сверяются с прежними сделками. </>
        )}
        {row.pending_trades > 0 && <>Ожидают расчёта — {row.pending_trades}. </>}
        Расчёты по сделкам — {row.settlement_count ? rubles(row.settlement_kopecks) : "нет строк"}.
        Комиссии — {row.fee_count ? rubles(row.fee_kopecks) : "нет строк"}.
        {row.statement === "pending"
          ? " Подтвердим расчёты по исходным строкам."
          : row.statement === "accepted"
            ? " Расчёты подтверждены."
            : ""}
      </p>
      {!!row.sections.length && (
        <p>
          Служебные разделы без финансового эффекта —{" "}
          {row.sections.map((section) => sections[section]).join(", ")}.
        </p>
      )}
      {row.payouts.length > 0 && (
        <div className={styles.tableScroll}>
          <Table className={styles.resultTable} aria-label={`Выплаты · ${row.account_name}`}>
            <thead>
              <tr>
                <Th scope="col">Бумага и выплата</Th>
                <Th scope="col">
                  План{row.forecast_as_of && <> на {formatDate(row.forecast_as_of)}</>}
                </Th>
                <Th scope="col">Зачислено</Th>
                <Th scope="col">На руки</Th>
                <Th scope="col">Статус</Th>
              </tr>
            </thead>
            <tbody>
              {row.payouts.map((p) => (
                <tr key={p.ordinal}>
                  <Td>
                    {p.instrument_name} · {p.kind === "coupon" ? "Купон" : "Дивиденд"}
                    <br />
                    <span className={styles.note}>
                      {p.isin} · {p.registration}
                    </span>
                  </Td>
                  <Td>{p.planned_dates.map((day) => formatDate(day)).join(", ") || "Нет даты"}</Td>
                  <Td>{formatDate(p.date)}</Td>
                  <Td>{rubles(p.net_kopecks)}</Td>
                  <Td>{states[p.status]}</Td>
                </tr>
              ))}
            </tbody>
          </Table>
        </div>
      )}
      <p className={styles.note}>
        Доходность счёта за период по методу модифицированного Дитца — {statuses[row.return_status]}
        .
      </p>
    </article>
  );
}

const reasons: Record<string, string> = {
  package_pdf_positions_invalid:
    "Проверь таблицу позиций и дату оценки в PDF. Нужен отчёт на последний день периода.",
  package_xml_not_saved: "Сначала загрузи XML в список выписок этого месяца.",
  package_account_unresolved: "Проверь привязку каждого номера из XML к своему счёту в Hermes.",
  package_pdf_replaced:
    "В месяце уже сохранён другой источник. Сверь версии XML и PDF в списке выписок.",
  package_review_stale: "Данные изменились. Проверь новый результат сверки перед подтверждением.",
  package_payout_selection_changed:
    "Выбранная выплата отличается от исходной строки. Открой решение по операции.",
  package_payout_ownership_conflict:
    "У выплаты уже есть другое подтверждение. Проверь его вручную.",
  package_source_changed: "Сохранённые записи больше не совпадают с XML. Сверь исходную выписку.",
  package_section_review_required:
    "Разделы отличаются от известных служебных строк. Открой разбор выписки.",
  package_fee_review_required: "Нужно отдельно проверить комиссии и расчёты по сделкам.",
  package_money_review_required:
    "Не все выплаты можно записать вместе. Проверь исключения в операциях.",
  payout_xml_account_scope_invalid: "Нужен один XML на каждый счёт с исходным номером и периодом.",
  payout_pdf_account_scope_invalid: "Проверь, что у каждого счёта из общего PDF есть свой XML.",
  payout_pdf_period_mismatch: "Периоды в XML и PDF должны совпадать с месяцем целиком.",
  broker_source_period_mismatch: "Даты источников не совпадают с открытым месяцем.",
  duplicate_original: "Одна выписка выбрана дважды. Оставь один XML на счёт.",
  payout_catalogue_identity_review_required: "Сверь ISIN, тип и валюту бумаги в справочнике.",
  payout_registration_mapping_conflict:
    "Регистрационный номер связан с другой бумагой. Проверь справочник, связь осталась прежней.",
  payout_pdf_xml_identity_review_required:
    "Не совпали счета, даты, бумаги или суммы выплат. Проверь инвестиционный PDF и XML.",
  payout_original_identity_unresolved: "Связь выплаты с бумагой неоднозначна. Проверь оригиналы.",
};
function explain(error: unknown) {
  if (error instanceof ApiClientError) {
    if (!error.status || error.status >= 500)
      return "Не удалось прочитать ответ. Повтори сверку для проверки сохранённых решений.";
    if (reasons[error.code]) return reasons[error.code];
  }
  return "Комплект требует отдельной проверки. Сверь выбранные файлы и открой замечания к выпискам.";
}

type Props = {
  monthId: number;
  xmlFiles: File[];
  pdf: File | null;
  disabled: boolean;
  onPendingChange: (pending: boolean) => void;
  onDirtyChange: (dirty: boolean) => void;
  onRefresh: (intakeIds: number[]) => Promise<void>;
};

export function BrokerPackageReview({
  monthId,
  xmlFiles,
  pdf,
  disabled,
  onPendingChange,
  onDirtyChange,
  onRefresh,
}: Props) {
  const [picked, setPicked] = useState<File[] | null>(null);
  const [review, setReview] = useState<PackageReview | null>(null);
  const [accepted, setAccepted] = useState(false);
  const [links, setLinks] = useState(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const active = useRef(false);
  const choose = useRef<HTMLInputElement>(null);
  const generation = useRef(0);
  const source = useRef({ monthId, xmlFiles, pdf });
  const files = picked ?? (pdf ? [...xmlFiles, pdf] : xmlFiles);
  const reports = files.filter((file) => /\.pdf$/i.test(file.name));
  const xml = files.filter((file) => /\.xml$/i.test(file.name));
  const complete = reports.length === 1 && xml.length > 0 && files.length === xml.length + 1;
  const needsLinks = review?.phase === "review" && !!review.mappings.length;
  const blocked = disabled || pending;

  useEffect(() => {
    const previous = source.current;
    if (
      previous.monthId === monthId &&
      previous.pdf === pdf &&
      previous.xmlFiles.length === xmlFiles.length &&
      xmlFiles.every((file, i) => previous.xmlFiles[i] === file)
    )
      return;
    source.current = { monthId, xmlFiles, pdf };
    generation.current++;
    setPicked(null);
    setReview(null);
    setAccepted(false);
    setLinks(false);
    setNotice("");
    setError("");
    setPending(false);
    active.current = false;
    onPendingChange(false);
  }, [monthId, xmlFiles, pdf, onPendingChange]);
  useEffect(
    () => () => {
      generation.current++;
      onPendingChange(false);
    },
    [onPendingChange],
  );
  useEffect(() => {
    onDirtyChange(accepted || links);
    return () => onDirtyChange(false);
  }, [accepted, links, onDirtyChange]);

  async function run(write: boolean) {
    if (blocked || active.current || !complete) return;
    if (write && (!review || review.phase === "done" || !accepted || (needsLinks && !links)))
      return;
    const stamp = generation.current;
    active.current = true;
    setPending(true);
    onPendingChange(true);
    setReview(null);
    setError("");
    setNotice("");
    setAccepted(false);
    setLinks(false);
    let failure: unknown;
    try {
      if (write && review) {
        try {
          await brokerPackage(monthId, xml, reports[0], review, needsLinks && links);
        } catch (reason) {
          failure = reason;
        }
        // After a timeout the first account may already be committed. Never
        // resend the write; read the surviving receipts and refresh the workspace.
        await onRefresh(review.accounts.map((account) => account.intake_id));
      }
      if (stamp !== generation.current) return;
      const observed = await brokerPackage(monthId, xml, reports[0]);
      if (stamp !== generation.current) return;
      if (observed.reporting_month_id !== monthId || observed.accounts.length !== xml.length)
        throw new Error();
      setReview(observed);
      if (failure) {
        if (
          observed.phase === "done" ||
          (review?.phase === "bases" && observed.phase === "review")
        ) {
          setNotice(
            "Перечитала сохранённые данные после прерывания. Подтверждённые шаги уже учтены.",
          );
        } else setError(explain(failure));
      }
    } catch (reason) {
      if (stamp === generation.current)
        setError(
          write
            ? "Запись не удалось проверить. Сверь документы ещё раз, чтобы продолжить с сохранённого шага."
            : explain(reason),
        );
    } finally {
      if (stamp === generation.current) {
        active.current = false;
        setPending(false);
        onPendingChange(false);
      }
    }
  }

  return (
    <section aria-label="Общая сверка брокерских выписок" className={styles.workflowResult}>
      <h4>Сделки и выплаты по XML и общему PDF</h4>
      {!complete && (
        <p>
          Чтобы продолжить, выбери исходные XML по каждому счёту и один инвестиционный PDF за месяц.
          Уже принятые операции останутся на месте.
        </p>
      )}
      <div className={styles.decisionActions}>
        {complete && (
          <Button
            type="button"
            size="sm"
            variant="secondary"
            disabled={blocked}
            onClick={() => void run(false)}
          >
            {review ? "Перечитать сверку" : "Сверить XML и PDF вместе"}
          </Button>
        )}
        <Button
          type="button"
          size="sm"
          variant="secondary"
          disabled={blocked}
          onClick={() => choose.current?.click()}
        >
          {complete ? "Выбрать другие оригиналы" : "Выбрать XML и PDF"}
        </Button>
        <input
          aria-label="Исходные документы для сверки"
          hidden
          ref={choose}
          type="file"
          multiple
          accept=".xml,.pdf"
          disabled={blocked}
          onChange={(event) => {
            const selected = Array.from(event.currentTarget.files ?? []);
            event.currentTarget.value = "";
            if (!selected.length) return;
            setPicked(selected);
            setReview(null);
            setAccepted(false);
            setLinks(false);
            setError("");
            setNotice("");
          }}
        />
      </div>
      {complete && (
        <p className={styles.note}>
          {xml.length} XML · {reports[0].name}
        </p>
      )}
      {pending && <p role="status">Сверяю документы с записями месяца…</p>}
      {error && (
        <p role="alert" className={styles.needsReview}>
          {error}
        </p>
      )}
      {notice && <p role="status">{notice}</p>}
      {review && (
        <>
          <p>
            {formatDate(review.start)} – {formatDate(review.end)} · В PDF строк выплат —{" "}
            {review.pdf_payout_count}. В XML уже учтено — {review.accepted_count}, к записи —{" "}
            {review.pending_count} на {rubles(review.pending_net_kopecks)}.
          </p>
          <div className={styles.fundingFacts}>
            {review.accounts.map((row) => (
              <Account key={row.intake_id} row={row} />
            ))}
          </div>
          {review.phase === "done" ? (
            <p role="status" className={styles.loaded}>
              {review.accounts.some((a) => a.position_checks?.some((p) => p.mismatch))
                ? "Операции учтены. Остались расхождения по позициям."
                : "Сверка завершена. Повторная запись не требуется."}{" "}
              {review.accounts.some((row) => row.exceptions.length > 0) &&
                "Остались замечания в списке выписок."}
            </p>
          ) : (
            <>
              <div className={styles.fundingAttestations}>
                {needsLinks && (
                  <>
                    <strong>Новые связи в справочнике</strong>
                    <ul>
                      {review.mappings.map((link) => (
                        <li key={link.reg_number}>
                          {link.reg_number} → {link.isin}
                        </li>
                      ))}
                    </ul>
                    <label>
                      <input
                        type="checkbox"
                        disabled={blocked}
                        checked={links}
                        onChange={(event) => setLinks(event.target.checked)}
                      />{" "}
                      Подтверждаю соответствие регистрационных номеров и ISIN. Добавить связи в
                      справочник.
                    </label>
                  </>
                )}
                <label>
                  <input
                    type="checkbox"
                    disabled={blocked}
                    checked={accepted}
                    onChange={(event) => setAccepted(event.target.checked)}
                  />
                  {review.phase === "bases"
                    ? "Проверил счета, позиции, сделки и остатки. Выплаты подтвержу на следующем шаге."
                    : "Подтверждаю расчёты и указанные служебные разделы."}
                  {review.phase === "review" &&
                    review.pending_count > 0 &&
                    " Каждая строка к учёту — отдельное зачисление по указанной бумаге. Налог по дивидендам уже учтён в сумме на руки."}
                </label>
              </div>
              <Button
                type="button"
                disabled={blocked || !accepted || (needsLinks && !links)}
                onClick={() => void run(true)}
              >
                {review.phase === "bases"
                  ? "Записать позиции и сделки"
                  : "Применить подтверждённые решения"}
              </Button>
            </>
          )}
        </>
      )}
    </section>
  );
}
