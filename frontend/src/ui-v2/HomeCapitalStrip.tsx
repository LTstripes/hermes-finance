import { useQuery } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { Link } from "react-router";
import { getCapitalGrowth } from "../api/capitalGrowth";
import type { CapitalCompositionPoint, ClosedReportComparison, MoneyValue } from "../api/types";
import { PortfolioCoverageNote } from "../components/PortfolioCoverageNote";
import { HelpTip } from "../components/ui";
import { SidePanel } from "../components/ui/SidePanel";
import { formatDate, formatMonth } from "../lib/format";
import { capitalUnavailable } from "../lib/portfolioCoverage";
import { queryKeys } from "../queryClient";
import { classMeta } from "./assetClasses";
import { assetPartial, reasons } from "./CapitalGrowthHistory";
import { Segmented } from "./SelectionIndicator";
import styles from "./UiV2Home.module.css";
import { isQueryReady, UiV2WidgetState } from "./UiV2StateBlocks";
import {
  moneyText as money,
  moneyDeltaText as delta,
  moneyTone as tone,
  moneyWholeDeltaText as whole,
} from "./valueFormat";

function Reconciliation({ comparison }: { comparison: ClosedReportComparison }) {
  const { current, previous, explanation } = comparison;
  if (!current || !previous) return null;
  if (!explanation?.reconciles) return <p>Разложение изменения недоступно</p>;
  return (
    <section aria-labelledby="change-title">
      <h3 id="change-title">Сверка по классам и счетам</h3>
      <dl>
        {explanation.residual_asset_class_deltas.map((item) => (
          <div key={item.asset_class} className={styles.pair}>
            <dt>{classMeta(item.asset_class).label}</dt>
            <dd data-tone={tone(item.amount)}>{delta(item.amount)}</dd>
          </div>
        ))}
        <div className={styles.pair}>
          <dt>Вклад обязательств</dt>
          <dd data-tone={tone(explanation.residual_debt_contribution_delta)}>
            {delta(explanation.residual_debt_contribution_delta)}
          </dd>
        </div>
      </dl>
      {explanation.pairs.length > 0 ? (
        <ul className={styles.pairs}>
          {explanation.pairs.map((pair) => (
            <li key={pair.account_id}>
              <details>
                <summary>{pair.account_name}</summary>
                <p>Связанный счёт и кредитка — изменение чистого вклада.</p>
                <p>
                  {formatMonth(previous.year, previous.month)}: счёт{" "}
                  {money(pair.previous.account_balance)}, {pair.previous.debt_name}{" "}
                  {money(pair.previous.debt_balance)}, чистый вклад{" "}
                  {money(pair.previous.net_contribution)}
                </p>
                <p>
                  {formatMonth(current.year, current.month)}: счёт{" "}
                  {money(pair.current.account_balance)}, {pair.current.debt_name}{" "}
                  {money(pair.current.debt_balance)}, чистый вклад{" "}
                  {money(pair.current.net_contribution)}
                </p>
              </details>
              <strong className="money" data-tone={tone(pair.net_contribution_delta)}>
                {delta(pair.net_contribution_delta)}
              </strong>
            </li>
          ))}
        </ul>
      ) : null}
      <div className={styles.changeTotal}>
        <span>Изменение ликвидного капитала</span>
        <strong className="money" data-tone={tone(comparison.liquid_capital_net_delta)}>
          {capitalUnavailable(comparison.liquid_capital_net_delta_coverage)
            ? "—"
            : delta(comparison.liquid_capital_net_delta)}
        </strong>
        <PortfolioCoverageNote
          coverage={comparison.liquid_capital_net_delta_coverage}
          relatedCoverages={[previous.portfolio_source_coverage, current.portfolio_source_coverage]}
        />
        {explanation.noncomparable_account_ids.length > 0 ? (
          <HelpTip label="Почему часть счетов не объединена">
            Для части счетов нет явной связи на обоих отчётах: изменение пары недоступно, суммы
            сохранены в остальных строках.
          </HelpTip>
        ) : null}
      </div>
    </section>
  );
}

export function HomeCapitalStrip({
  current,
  previous,
  comparison,
  savings,
  assets,
  residual,
  partial,
  partialExpenses,
  estimate,
  diary,
  message,
  children,
}: {
  current: CapitalCompositionPoint;
  previous?: CapitalCompositionPoint | null;
  comparison?: ClosedReportComparison;
  savings?: MoneyValue | null;
  assets?: MoneyValue | null;
  residual?: MoneyValue | null;
  partial?: boolean;
  partialExpenses?: boolean;
  estimate?: boolean;
  diary?: boolean;
  message?: ReactNode;
  children?: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const label = formatMonth(current.year, current.month);
  const unavailable = capitalUnavailable(current.portfolio_source_coverage);
  const debts = current.included_debts;
  const change =
    residual && tone(residual) === "neutral" && !partial && comparison?.liquid_capital_net_delta;
  return (
    <>
      <div className={styles.strip}>
        <b>
          {label.split(/\s/)[0]}
          {diary && <small> · с дневником</small>}
        </b>
        {message ?? (
          <>
            <span>
              Накопления{partialExpenses && " · частично"}{" "}
              <b className="money" title={delta(savings)} data-tone={tone(savings)}>
                {whole(savings, "—")}
              </b>
            </span>
            <span>
              От активов{partial ? " · частично" : ""}
              {estimate ? " · оценка" : ""}{" "}
              <b className="money" title={delta(assets)} data-tone={tone(assets)}>
                {whole(assets, "—")}
              </b>
            </span>
            <span>
              {change ? "Изменение" : "Не объяснено"}{" "}
              <b
                className="money"
                title={delta(change || residual)}
                data-tone={change ? tone(change) : "warning"}
              >
                {whole(change || residual, "—")}
              </b>
            </span>
          </>
        )}
        <button
          type="button"
          onClick={() => setOpen(true)}
          aria-label={`Разбор изменения капитала · ${label}`}
        >
          Разбор ›
        </button>
      </div>
      <SidePanel open={open} title={`Изменение капитала · ${label}`} onClose={() => setOpen(false)}>
        {open && (
          <>
            {previous && (
              <div className={styles.pair}>
                На {formatDate(previous.snapshot_date)}
                <b>
                  {capitalUnavailable(previous.portfolio_source_coverage)
                    ? "—"
                    : money(previous.liquid_capital_net, "—")}
                </b>
              </div>
            )}
            <div className={styles.pair}>
              На {formatDate(current.snapshot_date)}
              <b>{unavailable ? "—" : money(current.liquid_capital_net, "—")}</b>
            </div>
            {unavailable || tone(debts) !== "neutral" ? (
              <dl>
                <div className={styles.pair}>
                  <dt>Активы</dt>
                  <dd>{unavailable ? "—" : money(current.liquid_assets_total, "—")}</dd>
                </div>
                <div className={styles.pair}>
                  <dt>Обязательства</dt>
                  <dd>{unavailable ? "—" : money(debts, "—")}</dd>
                </div>
              </dl>
            ) : null}
            {children}
            {comparison && <Reconciliation comparison={comparison} />}
            <Link to={`/v2/capital?month=${current.reporting_month_id}#capital-change-title`}>
              Подробности изменения в Портфеле →
            </Link>
            <Link to={`/v2/capital?month=${current.reporting_month_id}`}>Счета и позиции →</Link>
            <Link to={`/v2/capital/allocation?month=${current.reporting_month_id}`}>
              Распределение активов за месяц →
            </Link>
          </>
        )}
      </SidePanel>
    </>
  );
}

export function HistoricalCapitalStrip({
  current,
  previous,
}: {
  current: CapitalCompositionPoint;
  previous: CapitalCompositionPoint | undefined;
}) {
  const id = current.reporting_month_id;
  const [diary, setDiary] = useState(false);
  const query = useQuery({
    queryKey: [...queryKeys.closedReportComparison, "growth-history", id],
    queryFn: ({ signal }) => getCapitalGrowth(id, signal),
    enabled: !!previous,
  });
  const data = isQueryReady(query) ? query.data : null;
  const period = data?.points.at(-1);
  if (
    !previous ||
    !period ||
    data?.reporting_month_id !== id ||
    period.end_date !== current.snapshot_date ||
    period.start_date !== previous.snapshot_date ||
    period.end.amount !== current.liquid_capital_net?.amount ||
    period.start.amount !== previous.liquid_capital_net?.amount
  )
    return (
      <HomeCapitalStrip
        current={current}
        previous={previous}
        message={
          !previous ? (
            "Нет предыдущего снимка для сравнения."
          ) : query.isFetching ? (
            "Уточняем причины изменения…"
          ) : !data ? (
            <UiV2WidgetState retry={() => void query.refetch()} />
          ) : period ? (
            "Отчёт изменился. Обнови Обзор."
          ) : (
            "Для разбивки нужны снимки на конец двух соседних месяцев."
          )
        }
      />
    );
  const diaryGrowth = diary ? period.diary : null;
  const growth = diaryGrowth ?? period.report;
  const a = growth.amounts;
  const partial = assetPartial(growth);
  const partialExpenses = growth.limitations.includes("expenses");
  const partialCapital = growth.limitations.includes("partial_capital");
  const note = growth.limitations
    .map((key) => reasons[key])
    .filter(Boolean)
    .join(", ");
  return (
    <HomeCapitalStrip
      current={current}
      previous={previous}
      diary={!!diaryGrowth}
      partial={partial}
      partialExpenses={partialExpenses}
      estimate={growth.limitations.includes("market_estimate")}
      savings={a.personal_savings}
      assets={a.assets_known}
      residual={a.unexplained}
    >
      {period.diary && (
        <Segmented aria-label="Расходы для объяснения капитала">
          <button type="button" aria-pressed={!diary} onClick={() => setDiary(false)}>
            По отчёту
          </button>
          <button type="button" aria-pressed={diary} onClick={() => setDiary(true)}>
            С дневником
          </button>
        </Segmented>
      )}
      {(
        [
          [partialExpenses ? "Накопления · частично" : "Накопления", a.personal_savings],
          [partial ? "От активов · частично" : "От активов", a.assets_known],
          ["Пассивный доход", a.passive_income],
          ["Брокерские счета без выплат", a.market],
          ["Переоценка золота", a.gold],
          ["Разница оценки", a.valuation_difference],
          ["Не объяснено", a.unexplained],
          [
            partialCapital ? "Изменение капитала · известная часть" : "Изменение капитала",
            period.change,
          ],
        ] as const
      ).map(([label, value]) => (
        <div className={styles.pair} key={label}>
          {label}
          <strong>{delta(value, "—")}</strong>
        </div>
      ))}
      {note && <p role="status">Ограничения расчёта — {note}.</p>}
    </HomeCapitalStrip>
  );
}
