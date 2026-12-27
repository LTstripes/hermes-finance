import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { apiRequest } from "../../api/client";
import type { InvestmentAssetClass, InvestmentWindow } from "../../api/investmentResults";
import { SidePanel } from "../../components/ui/SidePanel";
import { MetricStrip } from "../MetricStrip";
import sheet from "../ReportSheet.module.css";
import { displayCompactRate, periodLabel, samePeriod, unavailable } from "../returns/model";
import { accountHref } from "../returns/overall";
import {
  estimatedTwrr,
  PortfolioRates,
  type SelectedRates,
  selectedRateReason,
} from "../returns/PortfolioRates";
import { type StatementMonth, StatementReturns } from "../returns/StatementReturns";
import { useReturnsInvalidated } from "../returns/useReturnsInvalidated";
import { UiV2WidgetState } from "../UiV2StateBlocks";
import { CoverageDetails, CoverageLabel } from "./CapitalCoverage";
import { IncomeSources } from "./IncomeSources";
import { amountNote, amountText, resultLabel } from "./investmentPresentation";
import styles from "./Portfolio.module.css";

export function priceExplanation() {
  return "Изменение цены учитывает переоценку остатка и прибыль или убыток от продаж. Оборот и возврат вложенных денег не считаются доходом.";
}

export const shortPeriodWarning = "Приведено к году по короткому периоду. Это не прогноз.";

export function ResultValue({
  amount,
  signed = true,
  compact = false,
}: {
  amount: InvestmentWindow["totals"]["result"];
  signed?: boolean;
  compact?: boolean;
}) {
  const value = amount.known_kopecks;
  if (amount.coverage === "not_applicable") return <span>Не применимо</span>;
  if (value == null)
    return compact ? (
      <span>
        —<span className={sheet.visuallyHidden}> нет данных</span>
      </span>
    ) : (
      <span>Нет данных</span>
    );
  const note = amountNote(amount);
  return (
    <span
      className={styles.numeric}
      data-tone={
        signed && value !== "0" ? (value.startsWith("-") ? "negative" : "positive") : undefined
      }
      title={[amountText(amount, signed, true), note].filter(Boolean).join(" · ")}
    >
      {amountText(amount, signed, !compact)}
      {amount.estimate && <span className={sheet.visuallyHidden}> оценка</span>}
      {amount.coverage === "partial" &&
        (compact ? (
          <>
            <sup aria-hidden="true">*</sup>
            <span className={sheet.visuallyHidden}> известная часть</span>
          </>
        ) : (
          <small className={styles.badge}>частично</small>
        ))}
    </span>
  );
}

type RateResponse = {
  performance?: SelectedRates;
  period: SelectedRates["period"];
  scopes: { id: string; label?: string; account_id: number | null }[];
  classes: {
    id: InvestmentAssetClass;
    items: {
      id?: string;
      scope: string;
      isin: string | null;
      period?: SelectedRates["period"];
    }[];
  }[];
};

function compositionGap(window: InvestmentWindow) {
  // The same ISIN and account can still describe different quantities.
  // Partial income alone says nothing about which holdings were valued.
  const reasons = new Set(window.totals.result.reason_codes);
  for (const position of window.positions ?? []) {
    for (const code of position.totals.result.reason_codes) reasons.add(code);
  }
  if (reasons.has("snapshot_return_quantity_conflict") || reasons.has("accepted_quantity_mismatch"))
    return "Нужно сверить количество бумаг";
  if (reasons.has("gold_quantity_mismatch") || reasons.has("gold_negative_running_quantity"))
    return "Нужно сверить количество золота";
  const coverage = window.capital_coverage;
  if (
    reasons.has("instrument_currency_or_type_conflict") ||
    reasons.has("source_account_identity_mapping_conflict") ||
    coverage?.reason === "conflict" ||
    coverage?.parts.some((part) => part.status === "conflict")
  )
    return "Нужно сверить состав позиций";
  return null;
}

/** The catalogue also includes unselected accounts. Match the calculation's
 * actual participants and the items in the requested classes and sources. */
export function matchingRates(
  data: RateResponse | undefined,
  window: InvestmentWindow,
  account: string,
  asset?: InvestmentAssetClass,
) {
  const positions = window.positions ?? [];
  const rates = data?.performance;
  if (
    !data?.period ||
    !rates?.period ||
    !samePeriod(data.period, window.period) ||
    !samePeriod(rates.period, window.period) ||
    !positions.length ||
    compositionGap(window)
  )
    return null;
  if (asset && (data.classes.length !== 1 || data.classes[0].id !== asset)) return null;
  // The historical selection can include an account with no instrument lines.
  // Legacy responses lack this field. They still undergo all item checks below.
  const members = new Set(positions.map((position) => position.account_id));
  const daily = estimatedTwrr(rates);
  if (
    daily &&
    (members.has(null) ||
      !daily.account_ids ||
      daily.account_count !== members.size ||
      daily.account_ids.length !== members.size ||
      new Set(daily.account_ids).size !== members.size ||
      daily.account_ids.some((id) => !members.has(id)))
  )
    return null;
  if (rates.twrr.value != null && rates.account_ids === null) return null;
  if (
    rates.account_ids &&
    (members.has(null) ||
      members.size !== rates.account_ids.length ||
      new Set(rates.account_ids).size !== members.size ||
      rates.account_ids.some((id) => !members.has(id)))
  )
    return null;
  const items = data.classes.flatMap((group) =>
    group.items.map((item) => ({ ...item, asset: group.id })),
  );
  if (!items.length || items.length !== positions.length) return null;
  for (const position of positions) {
    if (
      (account && position.account !== account) ||
      (asset && position.asset_class !== asset) ||
      ((rates.twrr.value != null || daily) &&
        position.asset_class !== "deposit" &&
        (!position.period || !samePeriod(position.period, window.period))) ||
      !data.scopes.some(
        (option) => option.id === position.scope && option.account_id === position.account_id,
      )
    )
      return null;
    const index = items.findIndex(
      (item) =>
        item.scope === position.scope &&
        item.asset === position.asset_class &&
        item.isin === position.isin &&
        (item.id === undefined ? item.isin !== null : item.id === position.id) &&
        (item.period === undefined ||
          (item.period && position.period && samePeriod(item.period, position.period))),
    );
    if (index < 0) return null;
    items.splice(index, 1);
  }
  if (rates.twrr.value != null && rates.account_ids === undefined)
    return { ...rates, twrr: { value: null, reason: "membership" } };
  return rates;
}

export function ResultFigures({
  window,
  account,
  asset,
  children,
}: {
  window: InvestmentWindow;
  account: string;
  asset?: InvestmentAssetClass;
  children: React.ReactNode;
}) {
  const [panel, setPanel] = useState<"result" | "payouts" | "rates" | "coverage" | null>(null);
  const { totals, period } = window;
  const coverage =
    window.capital_coverage?.valuation_date === period.end ? window.capital_coverage : null;
  const scopes = [...new Set(window.positions?.map((p) => p.scope))].sort();
  // The existing rate reader accepts native source scopes for securities.
  const search = new URLSearchParams();
  if (asset) search.set("asset_class", asset);
  if (account) for (const scope of scopes) search.append("scope", scope);
  search.set("start", period.start);
  search.set("end", period.end);
  const key = ["returns", "asset-result", search.toString()];
  const rates = useQuery({
    queryKey: key,
    queryFn: ({ signal }) =>
      apiRequest<RateResponse>(`/api/returns/asset-result?${search}`, {
        signal,
      }),
    enabled: Boolean(scopes.length),
    retry: false,
  });
  const invalidated = useReturnsInvalidated(key);
  const matched =
    !invalidated && !rates.isError ? matchingRates(rates.data, window, account, asset) : null;
  const annual = matched?.xirr.value;
  const daily = estimatedTwrr(matched);
  const twrr = matched?.twrr.value ?? daily?.value;
  const valuationNote =
    coverage?.parts.some((part) => part.status === "valuation_mismatch") &&
    (twrr != null || annual != null)
      ? daily
        ? annual && matched?.security_basis === "snapshot"
          ? "Дневная TWRR по выпискам, XIRR по закрытым отчётам"
          : "Дневная TWRR по выпискам"
        : matched?.security_basis === "statement"
          ? "Оценка бумаг для ставок взята из выписок"
          : matched?.security_basis === "snapshot"
            ? "Оценка бумаг для ставок взята из закрытых отчётов"
            : "Оценки бумаг в отчёте и выписке различаются"
      : null;
  const annualText =
    annual == null
      ? null
      : (matched?.estimate ? "≈ " : "") +
        displayCompactRate({ ...unavailable, value: annual, unit: "fraction" }, false);
  const rateGap = rates.isError
    ? "Не удалось загрузить ставки"
    : matched
      ? selectedRateReason(matched.twrr)
      : scopes.length
        ? (compositionGap(window) ?? "Не совпадают состав или даты расчёта")
        : "Нет позиций за период";
  const shortPeriod =
    annual != null && Date.parse(period.end) - Date.parse(period.start) < 365 * 86400000;
  const monthStart = new Date(`${period.end}T00:00:00Z`);
  monthStart.setUTCDate(0);
  const statementSearch = new URLSearchParams({
    mode: "broker",
    start: monthStart.toISOString().slice(0, 10),
    end: period.end,
  });
  const statementKey = ["returns", "asset-result", statementSearch.toString()];
  const statement = useQuery({
    queryKey: statementKey,
    queryFn: ({ signal }) =>
      apiRequest<{ statement_month?: StatementMonth | null }>(
        `/api/returns/asset-result?${statementSearch}`,
        { signal },
      ),
    enabled: panel === "rates",
    retry: false,
  });
  const statementInvalidated = useReturnsInvalidated(statementKey);
  const dietz =
    !statementInvalidated && !statement.isError ? statement.data?.statement_month : null;
  const note = amountNote(totals.result);
  return (
    <>
      <MetricStrip
        label="Главные показатели доходности"
        items={[
          {
            label: resultLabel(totals),
            icon: <span aria-hidden="true">›</span>,
            value: (
              <span
                className={styles.numeric}
                data-tone={
                  totals.result.known_kopecks?.startsWith("-")
                    ? "negative"
                    : totals.result.known_kopecks && totals.result.known_kopecks !== "0"
                      ? "positive"
                      : undefined
                }
                title={amountText(totals.result, true, true)}
              >
                {amountText(totals.result)}
              </span>
            ),
            note: (
              <>
                {note && (
                  <>
                    <span className={styles.badge}>{note}</span>{" "}
                  </>
                )}
                {totals.price_change.coverage !== "not_applicable" &&
                  (totals.price_change.known_kopecks == null ? (
                    "Нет оценки изменения цены"
                  ) : (
                    <>
                      Изменение цены {amountText(totals.price_change)}
                      {totals.price_change.coverage === "partial" &&
                      totals.result.coverage !== "partial"
                        ? " (частично)"
                        : ""}
                    </>
                  ))}
              </>
            ),
            onSelect: () => setPanel("result"),
          },
          {
            label: "Получено выплат",
            icon: <span aria-hidden="true">›</span>,
            value: (
              <span title={amountText(totals.payouts, false, true)}>
                {amountText(totals.payouts, false)}
              </span>
            ),
            note:
              amountNote(totals.payouts) ||
              (totals.payouts.known_kopecks === null
                ? "Нет подтверждённых выплат"
                : "Уже входят в результат"),
            onSelect: () => setPanel("payouts"),
          },
          {
            label: daily
              ? "Дневная TWRR за период"
              : twrr == null && annualText
                ? "Доходность · XIRR годовых"
                : "Доходность за период · TWRR",
            icon: <span aria-hidden="true">›</span>,
            value:
              twrr != null
                ? (daily ? "≈ " : "") +
                  displayCompactRate({ ...unavailable, value: twrr, unit: "fraction" })
                : (annualText ?? (rates.isFetching ? "…" : "—")),
            note: (
              <>
                <span>{periodLabel(period)}</span>
                {twrr != null && annualText && <span>· XIRR годовых {annualText}</span>}
                {valuationNote && <span>{valuationNote}</span>}
                {twrr == null && !rates.isFetching && (
                  <span>{annualText ? "TWRR за период недоступна" : rateGap}</span>
                )}
                {shortPeriod && <span>{shortPeriodWarning}</span>}
              </>
            ),
            onSelect: () => setPanel("rates"),
          },
        ]}
      >
        <div className={styles.summaryActions}>
          {coverage && (
            <button type="button" className={styles.action} onClick={() => setPanel("coverage")}>
              <CoverageLabel coverage={coverage} />
            </button>
          )}
          <button type="button" className={styles.action} onClick={() => setPanel("rates")}>
            Подробнее о расчёте →
          </button>
        </div>
        {children}
      </MetricStrip>
      <SidePanel
        open={panel !== null}
        title={
          panel === "result"
            ? resultLabel(totals)
            : panel === "payouts"
              ? "Получено выплат"
              : panel === "coverage"
                ? "Доля вложений с полным результатом"
                : "Подробнее о расчёте"
        }
        onClose={() => setPanel(null)}
      >
        <div className={styles.lines}>
          {(panel !== "rates" || !matched) && (
            <strong>Границы оценок · {periodLabel(period)}</strong>
          )}
          {panel === "coverage" && coverage ? (
            <CoverageDetails window={window} coverage={coverage} />
          ) : panel === "rates" ? (
            <>
              {matched ? (
                <>
                  <PortfolioRates data={matched} scopes={rates.data?.scopes} />
                  {valuationNote && <p>{valuationNote}.</p>}
                  {shortPeriod && <p>{shortPeriodWarning}</p>}
                </>
              ) : rates.isFetching ? (
                <p>Проверяем данные…</p>
              ) : (
                <UiV2WidgetState
                  title={
                    rates.isError
                      ? "Не удалось загрузить ставки"
                      : (compositionGap(window) ??
                        "Для XIRR и TWRR нужны подтверждённые оценки и движения выбранных счетов на эти даты.")
                  }
                  retry={rates.isError ? () => void rates.refetch() : undefined}
                />
              )}
              {dietz &&
              dietz.opening_date === statementSearch.get("start") &&
              dietz.closing_date === period.end ? (
                <>
                  <p>Отдельная оценка всех брокерских счетов за отчётный месяц.</p>
                  <StatementReturns month={dietz} />
                </>
              ) : (
                <UiV2WidgetState
                  title={
                    statement.isFetching
                      ? "Проверяем выписки…"
                      : statement.isError
                        ? "Не удалось загрузить выписки"
                        : "Для Дитца нужны сверенные выписки за полный месяц."
                  }
                  retry={statement.isError ? () => void statement.refetch() : undefined}
                />
              )}
              <Link to={`/v2/returns?view=portfolio&${search}`}>Состав и даты расчёта →</Link>
            </>
          ) : (
            <>
              {totals.price_change.coverage !== "not_applicable" && (
                <p>
                  {totals.price_change.known_kopecks === null
                    ? "Переоценка недоступна. Прибыль или убыток за период неизвестны."
                    : priceExplanation()}
                </p>
              )}
              {(totals.result.estimate ||
                totals.payouts.estimate ||
                totals.price_change.estimate) && <p>≈ — оценка с допущениями.</p>}
              <IncomeSources window={window} />
              <dl className={styles.facts}>
                <div>
                  <dt>Получено выплат</dt>
                  <dd>
                    <ResultValue amount={totals.payouts} signed={false} />
                  </dd>
                </div>
                {totals.price_change.coverage !== "not_applicable" && (
                  <div>
                    <dt>Изменение цены</dt>
                    <dd>
                      <ResultValue amount={totals.price_change} />
                    </dd>
                  </div>
                )}
                <div>
                  <dt>{resultLabel(totals, "Результат")}</dt>
                  <dd>
                    <ResultValue amount={totals.result} />
                  </dd>
                </div>
              </dl>
            </>
          )}
          {!!window.missing_closed_months.length && (
            <p>
              Нет закрытых отчётов за {window.missing_closed_months.join(", ")}. Учитываются
              подтверждённые данные за период.
            </p>
          )}
          {panel !== "coverage" && !!window.accounts?.length && <h3>По счетам</h3>}
          {panel !== "coverage" &&
            window.accounts?.map((group) => {
              const amount = panel === "payouts" ? group.totals.payouts : group.totals.result;
              const positions = window.positions?.filter((p) => p.account === group.id) ?? [];
              const members = [...new Set(positions.map((p) => p.scope))];
              return (
                <div key={group.id}>
                  <div className={styles.footer}>
                    <strong>{group.label}</strong>
                    <ResultValue amount={amount} signed={panel !== "payouts"} />
                  </div>
                  {members.map((scope) => (
                    <Link key={scope} to={accountHref(scope, period)}>
                      {scope.startsWith("source:") ? "Выписки и ставки" : "Расчёт по счёту"} →{" "}
                    </Link>
                  ))}
                </div>
              );
            })}
        </div>
      </SidePanel>
    </>
  );
}
