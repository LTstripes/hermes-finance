import type { ClosedReportComparison } from "../api/types";
import { PortfolioCoverageNote } from "../components/PortfolioCoverageNote";
import { HelpTip } from "../components/ui";
import { formatMonth } from "../lib/format";
import { capitalUnavailable } from "../lib/portfolioCoverage";
import { classMeta } from "./assetClasses";
import styles from "./UiV2Home.module.css";
import { moneyDeltaText as delta, moneyText as money, moneyTone as tone } from "./valueFormat";

export function capitalClassLabel(key: string) {
  return key === "gold_other" ? "Золото и прочие активы" : classMeta(key).label;
}

/** This is an alternative grouping of the same balances. Only the server knows
 * which accounts have an explicit link on BOTH dates. */
export function CapitalReconciliation({ comparison }: { comparison: ClosedReportComparison }) {
  const { current, previous, explanation } = comparison;
  if (!current || !previous) return null;
  if (!explanation?.reconciles || capitalUnavailable(comparison.liquid_capital_net_delta_coverage))
    return <p>Разложение изменения недоступно</p>;
  const paired = explanation.pairs.length > 0;
  return (
    <details
      className={styles.growthDetails}
      open={
        paired ||
        !!explanation.noncomparable_account_ids.length ||
        comparison.liquid_capital_net_delta_coverage?.status === "partial"
      }
    >
      <summary>
        {paired
          ? "Сверка капитала с учётом связанных счетов и кредиток"
          : "Сверка по классам и счетам"}
      </summary>
      {paired && (
        <p>
          Здесь из денег и депозитов исключены счета из списка ниже. Каждый из них учтён один раз
          вместе с долгом по кредитке. Поэтому сумма и даже знак могут отличаться от изменения всех
          депозитов.
        </p>
      )}
      <dl>
        {explanation.residual_asset_class_deltas.map(({ asset_class: key, amount }) => (
          <div key={key} className={styles.pair}>
            <dt>
              {capitalClassLabel(key)}
              {paired && ["deposits", "cash"].includes(key) && " без связанных счетов"}
            </dt>
            <dd data-tone={tone(amount)}>{delta(amount, "—")}</dd>
          </div>
        ))}
        <div className={styles.pair}>
          <dt>{paired ? "Вклад остальных обязательств" : "Вклад обязательств"}</dt>
          <dd data-tone={tone(explanation.residual_debt_contribution_delta)}>
            {delta(explanation.residual_debt_contribution_delta)}
          </dd>
        </div>
      </dl>
      {paired && (
        <ul className={styles.pairs}>
          {explanation.pairs.map((pair) => (
            <li key={pair.account_id}>
              <details>
                <summary>
                  <span>{pair.account_name}</span> за вычетом долга по кредитке
                </summary>
                {([previous, current] as const).map((month) => {
                  const point = month === previous ? pair.previous : pair.current;
                  return (
                    <p key={month.reporting_month_id}>
                      {formatMonth(month.year, month.month)} · счёт {money(point.account_balance)}
                      {" − "}
                      {point.debt_name} {money(point.debt_balance)} ={" "}
                      {money(point.net_contribution)}
                    </p>
                  );
                })}
              </details>
              <strong className="money" data-tone={tone(pair.net_contribution_delta)}>
                {delta(pair.net_contribution_delta)}
              </strong>
            </li>
          ))}
        </ul>
      )}
      <div className={styles.changeTotal}>
        <span>Изменение ликвидного капитала</span>
        <strong className="money" data-tone={tone(comparison.liquid_capital_net_delta)}>
          {delta(comparison.liquid_capital_net_delta, "—")}
        </strong>
        <PortfolioCoverageNote
          coverage={comparison.liquid_capital_net_delta_coverage}
          relatedCoverages={[previous.portfolio_source_coverage, current.portfolio_source_coverage]}
        />
        {explanation.noncomparable_account_ids.length > 0 && (
          <HelpTip label="Почему часть счетов не объединена">
            Для части счетов нет явной связи на обоих отчётах: изменение пары недоступно, суммы
            сохранены в остальных строках.
          </HelpTip>
        )}
      </div>
    </details>
  );
}
