import { formatSourceReturnRate } from "../../lib/sourceReturnFormat";
import { dateLabel, displayMetric, periodLabel } from "./model";
import styles from "./AssetResult.module.css";
import sheet from "../ReportSheet.module.css";

export type StatementMonth = {
  scope: "statement_accounts";
  currency: "RUB";
  opening_date: string;
  closing_date: string;
  account_count: number;
  flow_dates: string[];
  status: "estimated" | "partial" | "unavailable";
  reason_codes: string[];
  opening_kopecks: string | null;
  closing_kopecks: string | null;
  analytical_closing_adjustment_kopecks: string | null;
  net_flow_kopecks: string | null;
  pnl_kopecks: string | null;
  modified_dietz_return: string | null;
  xirr_period_return: string | null;
  xirr_annualized_return: string | null;
  xirr_reason_codes: string[];
};

function money(value: string | null, signed = false) {
  return displayMetric(
    { value, unit: "kopecks", method: "", estimate: false, reason_codes: [] },
    signed,
  );
}

function explanation(month: StatementMonth) {
  const codes = month.reason_codes;
  if (codes.includes("investment_proof_stale"))
    return "Данные изменились. Повтори сверку выписок этого месяца.";
  if (
    codes.includes("statement_scope_ambiguous") ||
    codes.includes("statement_accounts_incomplete")
  )
    return "Проверь, что в общей сверке есть все нужные счета за один месяц.";
  if (codes.includes("missing_endpoint")) return "Нужна стоимость каждого счёта на обе даты.";
  if (
    codes.some((code) =>
      ["unresolved_movement", "overall_internal_transfer_unproven", "unknown_flow"].includes(code),
    )
  )
    return "Уточни пополнения, выводы и обе стороны переводов между счетами.";
  if (month.status === "unavailable")
    return "Нужна совместная сверка XML и PDF брокера за полный месяц.";
  if (month.modified_dietz_return === null)
    return "По Дитцу нет надёжной базы для расчёта за месяц.";
  if (codes.includes("source_control_mismatch"))
    return "Итоги XML и PDF различаются. Суммы и ставки предварительные.";
  if (month.status === "partial") return "Часть движений или оценок требует проверки по выпискам.";
  return null;
}

export function StatementReturns({ month }: { month: StatementMonth }) {
  const period = periodLabel({ start: month.opening_date, end: month.closing_date });
  const note = explanation(month);
  return (
    <section aria-label="Оценка за месяц по брокерским выпискам" className={styles.statement}>
      <div className={styles.line}>
        <strong>По выпискам за месяц</strong>
        <span className={styles.meta}>
          {period}
          {month.account_count > 0 && ` · счетов в сверке ${month.account_count}`}
        </span>
      </div>
      {month.status !== "unavailable" && (
        <>
          <div className={styles.rates}>
            <div>
              <span className={sheet.figureLabel}>Результат по выпискам</span>
              <strong>{money(month.pnl_kopecks, true)}</strong>
            </div>
            <div>
              <span className={sheet.figureLabel}>Метод Дитца · оценка</span>
              <strong>{formatSourceReturnRate(month.modified_dietz_return)}</strong>
            </div>
            <div>
              <span className={sheet.figureLabel}>XIRR за месяц</span>
              <strong>{formatSourceReturnRate(month.xirr_period_return)}</strong>
            </div>
          </div>
          <details>
            <summary>Как посчитано</summary>
            <p>
              Начало {money(month.opening_kopecks)} · конец {money(month.closing_kopecks)} · чистый
              ввод {money(month.net_flow_kopecks, true)}
            </p>
            {month.analytical_closing_adjustment_kopecks != null &&
              month.analytical_closing_adjustment_kopecks !== "0" && (
                <p>
                  Поправка к конечной оценке{" "}
                  {money(month.analytical_closing_adjustment_kopecks, true)}
                </p>
              )}
            <p>
              Взяты все счета общей сверки за этот месяц. Отдельные комиссии и подарки брокера могут
              учитываться иначе, чем в расчёте с начала инвестирования. Доходы и переоценка уже
              входят в результат. Не складывай его с суммами по бумагам.
            </p>
            <p>
              Метод Дитца взвешивает вводы и выводы по времени до конца месяца. Движение учитывается
              в конце дня. XIRR учитывает даты и суммы вложений.
            </p>
            {month.flow_dates.length > 0 && (
              <p>
                Даты движения денег по выпискам — {month.flow_dates.map(dateLabel).join(", ")}. Для
                точной TWRR проверь состав, полноту движений и стоимость всего портфеля до и после
                каждого внешнего потока.
              </p>
            )}
            {month.xirr_annualized_return !== null && (
              <p>
                XIRR этого месяца в пересчёте на год составляет{" "}
                {formatSourceReturnRate(month.xirr_annualized_return)}. Это условная ставка при
                сохранении темпа месяца.
              </p>
            )}
          </details>
        </>
      )}
      {note && <p className={styles.meta}>{note}</p>}
    </section>
  );
}
