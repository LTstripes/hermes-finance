import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";
import {
  type InvestmentAmount,
  type InvestmentAssetClass,
  type InvestmentBreakdown,
  type InvestmentTotals,
  type InvestmentWindow,
  investmentResultsQuery,
} from "../api/investmentResults";
import type { ReportingMonth } from "../api/types";
import { SidePanel } from "../components/ui/SidePanel";
import { formatDate, formatMonth, pluralRu } from "../lib/format";
import { fromKopecks, rub } from "../lib/money";
import { DataStatus } from "./DataStatus";
import { rememberInstrumentScroll } from "./instrumentScroll";
import { CreditRows, IncomeSources, sameSources } from "./portfolio/IncomeSources";
import {
  amountNote,
  classNames,
  resultHref,
  resultLabel,
} from "./portfolio/investmentPresentation";
import { filters, resultTableLink } from "./portfolio/resultTable";
import sheet from "./ReportSheet.module.css";
import { useReturnsInvalidated } from "./returns/useReturnsInvalidated";
import { Segmented } from "./SelectionIndicator";
import styles from "./UiV2Home.module.css";
import { isQueryReady, UiV2Skeleton, UiV2WidgetState } from "./UiV2StateBlocks";
import { useHomeSelection } from "./useHomeSelection";
import { useNearViewport } from "./useNearViewport";
import { moneyDeltaText, moneyTone, moneyWholeDeltaText } from "./valueFormat";

const measures = [
  ["result", "Итого"],
  ["payouts", "Выплаты"],
  ["price_change", "Изменение цены"],
] as const;
const classes = Object.keys(classNames) as InvestmentAssetClass[];
const signs = ["positive", "negative", "zero", "unknown"] as const;

type Measure = keyof InvestmentTotals;
type Detail = Measure | "others" | "instrument";

function Figure({
  kopecks,
  exact = false,
  marked,
}: {
  kopecks: string | null;
  exact?: boolean;
  marked?: InvestmentAmount;
}) {
  const value = kopecks === null ? null : rub(fromKopecks(BigInt(kopecks)));
  const note = marked && kopecks === null ? "нет данных" : amountNote(marked);
  return (
    <strong
      className="money"
      data-tone={moneyTone(value)}
      title={value ? [moneyDeltaText(value), note].filter(Boolean).join(" · ") : "Нет данных"}
    >
      {marked?.estimate && "≈ "}
      {(exact ? moneyDeltaText : moneyWholeDeltaText)(value, "—")}
      {marked?.coverage === "partial" && <sup aria-hidden="true">*</sup>}
      {note && <span className={sheet.visuallyHidden}> {note}</span>}
    </strong>
  );
}

function Remainder({ window, exact }: { window: InvestmentWindow; exact?: boolean }) {
  // Ranked rows are complete and exact. Any estimates are in the known remainder.
  return (
    <Figure
      kopecks={window.others.amount_kopecks}
      exact={exact}
      marked={window.others.unranked_count > 0 ? window.totals.result : undefined}
    />
  );
}

function Amount({
  amount,
  exact,
  marked,
}: {
  amount: InvestmentAmount;
  exact?: boolean;
  marked?: boolean;
}) {
  if (amount.coverage === "not_applicable") return <small>Не применимо</small>;
  if (marked) return <Figure kopecks={amount.known_kopecks} exact={exact} marked={amount} />;
  return (
    <>
      <Figure kopecks={amount.known_kopecks} exact={exact} />
      {amount.coverage === "partial" && <small>Частично</small>}
      {amount.estimate && <small>По оценке</small>}
      {amount.coverage === "unavailable" && <small>Нет данных</small>}
    </>
  );
}

function sameAmount(actual?: InvestmentAmount, expected?: InvestmentAmount) {
  return (
    actual?.known_kopecks === expected?.known_kopecks &&
    actual?.coverage === expected?.coverage &&
    actual?.estimate === expected?.estimate
  );
}

/** Use the same order across classes and within a multi-account disclosure. */
function orderDetails(rows: { totals: InvestmentTotals }[], measure: Measure) {
  if (measure === "result") return;
  rows.sort((a, b) => {
    const x = a.totals[measure].known_kopecks;
    const y = b.totals[measure].known_kopecks;
    if (x === null || y === null) return x === y ? 0 : x === null ? 1 : -1;
    const left = BigInt(x);
    const right = BigInt(y);
    if (measure === "payouts" && (left === 0n) !== (right === 0n)) return left === 0n ? 1 : -1;
    return left === right ? 0 : left > right ? -1 : 1;
  });
}

function AccountDetails({
  group,
  window,
  measure,
}: {
  group: InvestmentBreakdown;
  window: InvestmentWindow;
  measure: Measure;
}) {
  const positions = window.positions?.filter((p) => group.position_ids.includes(p.id)) ?? [];
  orderDetails(positions, measure);
  return (
    <>
      {positions.map((position) => (
        <div className={styles.account} key={position.id}>
          <b>
            {window.accounts?.find((a) => a.id === position.account)?.label ?? "Счёт без названия"}
          </b>
          {position.period &&
            (position.period.start !== window.period.start ||
              position.period.end !== window.period.end) && (
              <p>
                {formatDate(position.period.start)} → {formatDate(position.period.end)}
              </p>
            )}
          {position.valuation_date && (
            <p>
              Оценка на {formatDate(position.valuation_date)}
              {position.price_date &&
                position.price_date !== position.valuation_date &&
                ` · цена на ${formatDate(position.price_date)}`}
            </p>
          )}
          {position.excluded_result ? (
            <p>
              Оценка по снимку <Figure kopecks={position.excluded_result.amount_kopecks} exact />{" "}
              исключена из итога.
            </p>
          ) : (
            measures.map(([key, label]) => (
              <div className={styles.pair} key={key}>
                {key === "result" ? resultLabel(position.totals, label) : label}
                <span>
                  <Amount amount={position.totals[key]} exact />
                </span>
              </div>
            ))
          )}
          <CreditRows position={position} />
        </div>
      ))}
    </>
  );
}

function InvestmentDetails({
  report,
  summary,
  detail,
  id,
}: {
  report: number;
  summary: InvestmentWindow;
  detail: Detail;
  id: string | null;
}) {
  const options = investmentResultsQuery({ reportingMonthId: report });
  const query = useQuery(options);
  const invalid = useReturnsInvalidated(options.queryKey);
  const window =
    !invalid && isQueryReady(query)
      ? query.data?.windows.find((w) => w.months === summary.months)
      : undefined;
  if (query.isFetching) return <UiV2Skeleton label="Загружаем состав" />;
  if (!window?.instruments || !window.positions || !window.accounts)
    return <UiV2WidgetState retry={() => void query.refetch()} />;
  if (
    window.period.start !== summary.period.start ||
    window.period.end !== summary.period.end ||
    !sameSources(window, summary) ||
    window.others.amount_kopecks !== summary.others.amount_kopecks ||
    window.others.count !== summary.others.count ||
    window.others.unranked_count !== summary.others.unranked_count ||
    signs.some(
      (sign) =>
        window.sign_counts[sign] !== summary.sign_counts[sign] ||
        window.archived_counts?.[sign] !== summary.archived_counts?.[sign],
    ) ||
    classes.some((key) => !sameAmount(window.class_results[key], summary.class_results[key])) ||
    window.leaders.length !== summary.leaders.length ||
    window.leaders.some(
      (leader, index) =>
        leader.id !== summary.leaders[index].id ||
        leader.amount_kopecks !== summary.leaders[index].amount_kopecks,
    ) ||
    measures.some(([key]) => !sameAmount(window.totals[key], summary.totals[key]))
  )
    return <UiV2WidgetState title="Данные изменились. Обнови Обзор, чтобы сверить суммы." />;
  const measure = detail === "others" || detail === "instrument" ? "result" : detail;
  const rows = window.instruments.filter((group) => {
    if (detail === "instrument") return group.id === id;
    if (detail === "others")
      return (
        group.totals.result.known_kopecks !== null &&
        !window.leaders.some((row) => row.id === group.id)
      );
    return group.totals[measure].coverage !== "not_applicable";
  });
  orderDetails(rows, measure);
  const instrument = detail === "instrument" ? rows[0] : undefined;
  if (detail === "instrument" && !instrument)
    return <UiV2WidgetState title="Инструмент не найден за этот период" />;
  return (
    <>
      <span className={styles.note}>
        {formatDate(window.period.start)} → {formatDate(window.period.end)} · по закрытию дня
      </span>
      {instrument && <h3>{instrument.label}</h3>}
      {detail === "others" ? (
        <Remainder window={window} exact />
      ) : (
        <Amount exact amount={(instrument ?? window).totals[measure]} />
      )}
      {detail === "price_change" ? (
        <p>
          Переоценка остатка и прибыль или убыток от продаж. Выручка от продажи целиком в доход не
          входит.
        </p>
      ) : (detail === "payouts" || detail === "result") &&
        Object.keys(window.income_sources ?? {}).length ? (
        <IncomeSources window={window} />
      ) : detail === "payouts" ? (
        <p>
          Зачисленные купоны, дивиденды и проценты без возврата основной суммы. В результате могут
          учитываться выплаты из выписки без подтверждённого зачисления.
        </p>
      ) : (
        <p>Выплаты уже учтены в результате.</p>
      )}
      {window.missing_closed_months.length > 0 && (
        <p>Нет закрытых отчётов за {window.missing_closed_months.length} мес.</p>
      )}
      {rows.length === 0 && <p>Для разбора нет данных за этот период.</p>}
      {rows.map((group) =>
        instrument ? (
          <AccountDetails key={group.id} group={group} window={window} measure={measure} />
        ) : (
          <details key={group.id} className={styles.itemDetails}>
            <summary>
              {group.label}{" "}
              {window.positions
                ?.filter(
                  (p) =>
                    p.asset_class === "deposit" && p.period && group.position_ids.includes(p.id),
                )
                .map((p) => (
                  <small key={p.id}>Проценты на {formatDate(p.period?.end)}</small>
                ))}
              <span>
                <Amount exact amount={group.totals[measure]} />
              </span>
            </summary>
            <AccountDetails group={group} window={window} measure={measure} />
            <Link
              to={resultHref(report, window.months, { instrument: group.id })}
              onClick={rememberInstrumentScroll}
            >
              Вклад в портфеле →
            </Link>
          </details>
        ),
      )}
      <Link
        to={resultHref(report, window.months, instrument ? { instrument: instrument.id } : {})}
        onClick={rememberInstrumentScroll}
      >
        {instrument ? "Инструмент в портфеле" : "Все в портфеле"} →
      </Link>
    </>
  );
}

function ResultBreakdown({ window }: { window: InvestmentWindow }) {
  const { class_results, totals, missing_closed_months, leaders, others } = window;
  const amounts = [...Object.values(totals), ...Object.values(class_results)];
  const partial = amounts.some((a) => a.coverage === "partial");
  const unavailable = amounts.some((a) => a.coverage === "unavailable");
  const estimate = amounts.some((a) => a.estimate);
  const missing = missing_closed_months.length;
  const outsideRanking = leaders.length > 0 && others.unranked_count > 0;
  return (
    <div className={styles.resultDetails}>
      <details>
        <summary>Вклад по классам</summary>
        <p className={styles.note}>
          {formatDate(window.period.start)} → {formatDate(window.period.end)} · по закрытию дня
        </p>
        <dl>
          {classes.map((key) => {
            const amount = class_results[key];
            if (!amount) return null;
            return (
              <div key={key} className={styles.pair}>
                <dt>{key === "deposit" ? "Проценты по вкладам" : classNames[key]}</dt>
                <dd>
                  <Amount amount={amount} marked exact />
                </dd>
              </div>
            );
          })}
        </dl>
        <p className={styles.note}>Выплаты уже учтены в результате каждого класса.</p>
      </details>
      <DataStatus
        marked
        partial={partial}
        unavailable={unavailable}
        estimate={estimate}
        label={
          !partial && !unavailable && !estimate && (missing || outsideRanking)
            ? missing
              ? "Пропуски в отчётах"
              : "Почему часть строк вне рейтинга"
            : undefined
        }
      >
        {missing > 0 && (
          <p>Нет закрытых отчётов за {missing} мес. Выписки могут охватывать весь период.</p>
        )}
        {outsideRanking && (
          <p>В рейтинг входят только ненулевые суммы за весь период без пропусков и допущений.</p>
        )}
        {totals.result.coverage === "partial" && <p>Среди недостающих сумм могут быть убытки.</p>}
      </DataStatus>
    </div>
  );
}

function Contributions({
  window,
  report,
  show,
}: {
  window: InvestmentWindow;
  report: number;
  show: (detail: Detail, id?: string) => void;
}) {
  const { leaders, others, totals, sign_counts, archived_counts } = window;
  const archived = signs.reduce((sum, sign) => sum + (archived_counts?.[sign] ?? 0), 0);
  const counts = { ...sign_counts, unknown: sign_counts.unknown - (archived_counts?.unknown ?? 0) };
  const known = sign_counts.positive + sign_counts.negative + sign_counts.zero;
  const count = known + sign_counts.unknown;
  if (!count) return <p className={styles.note}>Нет данных о позициях за этот период.</p>;
  const showKnown = !leaders.length && known > 0;
  const max = leaders.reduce((maximum, row) => {
    const raw = BigInt(row.amount_kopecks);
    const value = raw < 0n ? -raw : raw;
    return value > maximum ? value : maximum;
  }, 1n);
  return (
    <>
      <div className={styles.split} aria-live="polite">
        {measures.map(([key, label]) => (
          <button
            key={key}
            id={`home-contribution-${key}`}
            type="button"
            onClick={() => show(key)}
            data-testid={key === "result" ? "v2-home-returns-total" : undefined}
          >
            <span>
              {key === "result" ? resultLabel(totals, label) : label}
              {key === "price_change" && <span aria-hidden="true"> ⓘ</span>}
            </span>
            <Amount amount={totals[key]} marked />
          </button>
        ))}
      </div>
      {totals.result.known_kopecks !== null && totals.price_change.coverage === "unavailable" && (
        <p className={styles.note}>
          Переоценка недоступна. Прибыль или убыток за период неизвестны.
        </p>
      )}
      <ResultBreakdown window={window} />
      <div className={styles.chartHead}>
        <h3>Вклад инструментов</h3>
        <Link
          id={showKnown ? "home-results-known" : "home-results-all"}
          className={styles.link}
          to={
            showKnown
              ? resultTableLink(report, window.months, "known")
              : resultHref(report, window.months)
          }
          onClick={rememberInstrumentScroll}
        >
          {showKnown ? "Показать известные суммы" : "Все в портфеле"} →
        </Link>
      </div>
      <nav className={styles.signs} aria-label="Строки по знаку результата">
        <span>
          {count} {pluralRu(count, ["строка", "строки", "строк"])}
        </span>
        {signs.map((sign) => (
          <Link
            key={sign}
            id={`home-results-${sign}`}
            className={styles.link}
            to={resultTableLink(report, window.months, sign)}
            onClick={rememberInstrumentScroll}
          >
            {filters[sign]} <b>{counts[sign]}</b>
          </Link>
        ))}
        {archived > 0 && (
          <Link
            id="home-results-archived"
            className={styles.link}
            to={resultTableLink(report, window.months, "archived")}
            onClick={rememberInstrumentScroll}
          >
            {filters.archived} <b>{archived}</b>
          </Link>
        )}
      </nav>
      {window.class_results.deposit && (
        <p className={styles.note}>Каждая запись вклада на дату отчёта — отдельная строка.</p>
      )}
      {leaders.length > 0 && (
        <ol className={styles.leaders} aria-label="Крупнейшие вклады за период">
          {leaders.map((row) => {
            const raw = BigInt(row.amount_kopecks);
            const width = Number(((raw < 0n ? -raw : raw) * 5000n) / max) / 100;
            return (
              <li key={row.id}>
                <button
                  id={`home-contribution-${encodeURIComponent(row.id)}`}
                  className={styles.leader}
                  type="button"
                  onClick={() => show("instrument", row.id)}
                >
                  <span>
                    {row.label}
                    {row.id.startsWith("deposit:") && <small> · запись вклада</small>}
                  </span>
                  <span className={styles.track} aria-hidden="true" data-loss={raw < 0n}>
                    <i style={{ width: `${width}%` }} />
                  </span>
                  <Figure kopecks={row.amount_kopecks} />
                  <span aria-hidden="true">›</span>
                </button>
              </li>
            );
          })}
        </ol>
      )}
      {leaders.length === 0 && (
        <p className={styles.noRanking}>
          {!known && totals.result.known_kopecks !== null
            ? "Известны отдельные суммы. Для оценки прибыли или убытка по бумагам не хватает данных."
            : !known
              ? "Пока нет оценок результата за этот период."
              : known === sign_counts.zero
                ? "Все известные результаты равны нулю."
                : "Для рейтинга нужны ненулевые суммы за весь период без пропусков и допущений."}
        </p>
      )}
      {leaders.length > 0 && others.count > 0 && (
        <button
          id="home-contribution-others"
          className={`${styles.leader} ${styles.others}`}
          type="button"
          onClick={() => show("others")}
        >
          <span>
            Ещё {others.count} {pluralRu(others.count, ["строка", "строки", "строк"])}
          </span>
          <Remainder window={window} />
          <span aria-hidden="true">›</span>
        </button>
      )}
    </>
  );
}

export function HomeInvestmentResults({
  month,
  mainSettled,
}: {
  month: ReportingMonth;
  mainSettled: boolean;
}) {
  const { params, update } = useHomeSelection();
  const months = params.get("homeResult") === "12" ? 12 : 1;
  const detail = params.get("homeDetail");
  const measure = measures.find(([key]) => key === detail);
  const selected = detail === "instrument" || detail === "others" ? detail : measure?.[0];
  const instrument = params.get("homeInstrument");
  const opener = selected === "instrument" ? instrument : selected;
  const { near, ref } = useNearViewport(mainSettled);
  const options = investmentResultsQuery({ reportingMonthId: month.id, view: "summary" });
  const query = useQuery({ ...options, enabled: mainSettled && (near || !!selected) });
  const invalid = useReturnsInvalidated(options.queryKey);
  const window =
    !invalid && isQueryReady(query)
      ? query.data?.windows.find((w) => w.months === months)
      : undefined;
  const name = formatMonth(month.year, month.month).split(/\s/)[0];
  const show = (kind: Detail | null, id?: string) =>
    update({ homeDetail: kind, homeInstrument: id ?? null });
  return (
    <section ref={ref} className={styles.block} aria-labelledby="home-results">
      <div className={styles.blockHead}>
        <h2 id="home-results">Результат инвестиций</h2>
        <Segmented aria-label="Период результата">
          <button
            type="button"
            aria-pressed={months === 1}
            onClick={() => update({ homeResult: null })}
          >
            {name}
          </button>
          <button
            type="button"
            aria-pressed={months === 12}
            onClick={() => update({ homeResult: 12 })}
          >
            12 мес.
          </button>
        </Segmented>
      </div>
      {query.isError || query.fetchStatus === "paused" || (invalid && !query.isFetching) ? (
        <UiV2WidgetState title="Результат временно недоступен" retry={() => void query.refetch()} />
      ) : !window ? (
        <UiV2Skeleton label="Загружаем результат инвестиций" />
      ) : (
        <Contributions key={window.months} window={window} report={month.id} show={show} />
      )}
      <SidePanel
        open={!!selected}
        fallbackFocusId={opener ? `home-contribution-${encodeURIComponent(opener)}` : undefined}
        title={
          selected === "result" && window
            ? resultLabel(window.totals, "Итого")
            : (measure?.[1] ??
              (selected === "instrument" ? "Вклад инструмента" : "Другие инструменты"))
        }
        onClose={() => show(null)}
      >
        {!selected ? null : window ? (
          <InvestmentDetails report={month.id} summary={window} detail={selected} id={instrument} />
        ) : query.isError ? (
          <UiV2WidgetState retry={() => void query.refetch()} />
        ) : (
          <UiV2Skeleton label="Загружаем состав" />
        )}
      </SidePanel>
    </section>
  );
}
