import { useQuery } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { Link } from "react-router";
import { getCapitalGrowth } from "../api/capitalGrowth";
import type { CapitalCompositionPoint, ClosedReportComparison, MoneyValue } from "../api/types";
import { SidePanel } from "../components/ui/SidePanel";
import { formatDate, formatMonth } from "../lib/format";
import { capitalUnavailable } from "../lib/portfolioCoverage";
import { queryKeys } from "../queryClient";
import { CapitalFlowCheck } from "./CapitalFlowCheck";
import { CapitalReconciliation } from "./CapitalReconciliation";
import { CapitalScope, SavingsInputs } from "./CapitalContributions";
import { assetPartial, reasons, reconciled } from "./CapitalGrowthHistory";
import { Segmented } from "./SelectionIndicator";
import styles from "./UiV2Home.module.css";
import { isQueryReady, UiV2WidgetState } from "./UiV2StateBlocks";
import {
  moneyText as money,
  moneyDeltaText as delta,
  moneyTone as tone,
  moneyWholeDeltaText as whole,
} from "./valueFormat";

export function HomeCapitalStrip({
  current,
  previous,
  comparison,
  total = comparison?.liquid_capital_net_delta,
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
  total?: MoneyValue | null;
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
  const change = residual && tone(residual) === "neutral" && total;
  const deposits = comparison?.asset_class_deltas?.find((row) => row.asset_class === "deposits");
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
            {deposits && comparison?.explanation?.pairs.length && !unavailable ? (
              <div className={styles.pair}>
                <span>Депозиты до вычета долгов</span>
                <strong data-tone={tone(deposits.amount)}>{delta(deposits.amount, "—")}</strong>
              </div>
            ) : null}
            {comparison && <CapitalReconciliation comparison={comparison} />}
            <Link to={`/v2/close?month=${current.reporting_month_id}&panel=close#diary-close`}>
              Сверить с расходами месяца →
            </Link>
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
      total={period.change}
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
      <div className={styles.growth}>
        <SavingsInputs amounts={a} />
      </div>
      {(
        [
          [partialExpenses ? "Накопления · частично" : "Накопления", a.personal_savings],
          [partial ? "От активов · частично" : "От активов", a.assets_known],
          ["Пассивный доход", a.passive_income],
          ["Брокерские счета без выплат", a.market],
          ["Золото за месяц", a.gold],
          ["Разница оценки", a.valuation_difference],
          ...(tone(a.unexplained) !== "neutral" ? [["Не объяснено", a.unexplained] as const] : []),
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
      {reconciled(growth) && <p>Суммы сходятся.</p>}
      {data.latest_reconciliation && <CapitalFlowCheck check={data.latest_reconciliation} />}
      <CapitalScope />
    </HomeCapitalStrip>
  );
}
