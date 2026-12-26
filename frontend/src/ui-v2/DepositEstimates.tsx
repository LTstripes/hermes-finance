import type { UpcomingEventsWindow } from "../api/types";
import { HelpTip } from "../components/ui";
import { formatDate } from "../lib/format";
import { lastDay } from "./payoutPeriod";
import { moneyText as money } from "./valueFormat";
import { wholeMoneyText as whole } from "./wholeMoney";
import sheet from "./ReportSheet.module.css";
import incomeStyles from "./UiV2Income.module.css";

export function DepositEstimates({ upcoming }: { upcoming: UpcomingEventsWindow }) {
  const rows =
    upcoming.deposit_estimates?.filter((row) => !/^-?0(?:\.0+)?$/.test(row.amount.amount)) ?? [];
  if (!rows.length) return null;
  return (
    <details aria-label="Ожидаемые проценты по вкладам" className={incomeStyles.depositForecast}>
      <summary>
        Проценты по вкладам · {upcoming.days} дней
        <HelpTip label="Как рассчитаны проценты по вкладам">
          Остаток × годовая ставка × дни / число дней в году, при неизменных остатке и ставке, без
          капитализации и вычета налога. Для счетов с датированными процентами за этот период
          учитываются только эти выплаты.
        </HelpTip>
      </summary>
      <p className={sheet.muted}>
        Расчёт за {formatDate(upcoming.from_date)}–{formatDate(lastDay(upcoming.to_date))}{" "}
        включительно. Точная дата выплаты неизвестна. Включённые оценки уже учтены в общем прогнозе.
      </p>
      <table aria-label="Оценка процентов по вкладам">
        <thead>
          <tr>
            <th scope="col">Вклад</th>
            <th scope="col">Оценка процентов</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.deposit_id}>
              <td>
                {row.name}
                {row.account_name !== row.name ? ` · ${row.account_name}` : ""}
                {!row.included_in_forecast && (
                  <small>
                    {" "}
                    · В общий прогноз не добавлено: на счёте есть датированные проценты
                  </small>
                )}
              </td>
              <td className={sheet.amount} title={money(row.amount)}>
                {whole(row.amount)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </details>
  );
}
