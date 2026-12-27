import { useQuery } from "@tanstack/react-query";
import { Fragment, useState, type ReactNode } from "react";
import { Link } from "react-router";
import { getCapitalGrowth, type Contributions, type GrowthPeriod } from "../api/capitalGrowth";
import { CapitalFlowCheck } from "./CapitalFlowCheck";
import type { CapitalCheck, CapitalCompositionPoint, MoneyValue } from "../api/types";
import { queryKeys } from "../queryClient";
import { HistoryDetail, reconciled } from "./CapitalGrowthHistory";
import styles from "./UiV2Home.module.css";
import { isQueryReady, UiV2WidgetState } from "./UiV2StateBlocks";
import { moneyText, moneyTone } from "./valueFormat";

export function CapitalScope() {
  return (
    <details className={styles.growthDetails}>
      <summary>Почему суммы по активам и инвестициям различаются</summary>
      <p>
        «От активов» включает пассивный доход, в том числе проценты вкладов, изменение брокерских
        счетов и ИИС без повторного учёта выплат и результат физического золота. Для золота
        учитываем изменение стоимости плюс продажи минус покупки, до отдельных комиссий.
      </p>
      <p>
        «Результат инвестиций» собирается по инструментам — бумаги, проценты вкладов и золото с
        подтверждённой историей. «Результат бумаг за месяц» охватывает только бумаги по выпискам. В
        «Годе по выпискам» учтены только инвестиционные счета. В их итог входят выплаты, результат
        сделок, изменение цены и списанные комиссии. Проценты по вкладам туда не входят. Охват может
        различаться. Эти суммы пересекаются, складывать их нельзя.
      </p>
      <p>
        Остатки могут меняться из-за покупок и переводов. Изменение стоимости видно даже там, где
        данных для оценки результата пока мало.
      </p>
    </details>
  );
}

export function SavingsInputs({ amounts: a }: { amounts: Contributions }) {
  return (
    <dl>
      {(
        [
          ["Заработок", a.earned],
          ["Кэшбэк", a.cashback, true],
          ["Прочие поступления", a.other_income, true],
          ["Минус расходы", a.expenses],
        ] as const
      ).map(([label, value, optional]) =>
        optional && moneyTone(value) === "neutral" ? null : (
          <Fragment key={label}>
            <dt>{label}</dt>
            <dd>{moneyText(value, "—")}</dd>
          </Fragment>
        ),
      )}
    </dl>
  );
}

/** Mounted only inside an open detail. Reuse the selected month's history read,
 * and never join an old point to a refreshed balance or diary basis. */
function MonthPoint({
  id,
  date,
  end,
  change,
  children,
}: {
  id: number;
  date: string;
  end: MoneyValue;
  change: MoneyValue;
  children: (period: GrowthPeriod, check?: CapitalCheck | null) => ReactNode;
}) {
  const query = useQuery({
    queryKey: [...queryKeys.closedReportComparison, "growth-history", id],
    queryFn: ({ signal }) => getCapitalGrowth(id, signal),
  });
  if (query.isFetching) return <p role="status">Уточняем доходы и расходы…</p>;
  const data = isQueryReady(query) ? query.data : null;
  const period = data?.points.at(-1);
  if (data?.reporting_month_id === id && !period)
    return <p>Для разбивки нужны снимки на конец двух соседних месяцев.</p>;
  const content =
    period &&
    data?.reporting_month_id === id &&
    period.months === 1 &&
    period.end_date === date &&
    period.end.amount === end.amount &&
    period.change.amount === change.amount &&
    children(period, data.latest_reconciliation);
  return (
    content || (
      <UiV2WidgetState
        title={
          data ? "Данные месяца изменились. Обнови отчёт." : "Не удалось уточнить состав накоплений"
        }
        retry={() => void query.refetch()}
      />
    )
  );
}

export function HomeSavingsInputs({
  current,
  previous,
  change,
  savings,
  assets,
  residual,
  diary,
}: {
  current: CapitalCompositionPoint;
  previous: CapitalCompositionPoint;
  change: MoneyValue;
  savings: MoneyValue;
  assets: MoneyValue;
  residual: MoneyValue;
  diary: boolean;
}) {
  if (!current.liquid_capital_net) return null;
  return (
    <MonthPoint
      id={current.reporting_month_id}
      date={current.snapshot_date}
      end={current.liquid_capital_net}
      change={change}
    >
      {(period) => {
        const growth = diary ? period.diary : period.report;
        return (
          period.start_date === previous.snapshot_date &&
          period.start.amount === previous.liquid_capital_net?.amount &&
          growth?.amounts.personal_savings.amount === savings.amount &&
          growth.amounts.assets_known.amount === assets.amount &&
          growth.amounts.unexplained.amount === residual.amount && (
            <>
              {reconciled(growth) && <p className={styles.note}>Суммы сходятся.</p>}
              <SavingsInputs amounts={growth.amounts} />
            </>
          )
        );
      }}
    </MonthPoint>
  );
}

export function ClosedMonthContributions({
  id,
  date,
  end,
  change,
}: {
  id: number;
  date: string;
  end: MoneyValue;
  change: MoneyValue;
}) {
  const [open, setOpen] = useState(false);
  return (
    <details
      className={styles.growthDetails}
      onToggle={(event) => setOpen(event.currentTarget.open)}
    >
      <summary>Изменение капитала за месяц</summary>
      {open && (
        <>
          <MonthPoint id={id} date={date} end={end} change={change}>
            {(period, check) => (
              <>
                <HistoryDetail period={period} growth={period.report} />
                {check && <CapitalFlowCheck check={check} />}
              </>
            )}
          </MonthPoint>
          <CapitalScope />
          <p>
            <Link to={`/v2/capital?month=${id}#capital-change-title`}>Изменение в Портфеле →</Link>
            {" · "}
            <Link to={`/v2/close?month=${id}&panel=close#diary-close`}>Сверить с расходами →</Link>
          </p>
        </>
      )}
    </details>
  );
}
