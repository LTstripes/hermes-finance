import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";
import {
  investmentResultsQuery,
  type InvestmentAmount,
  type InvestmentWindow,
  type InvestmentTotals,
  type InvestmentBreakdown,
} from "../api/investmentResults";
import type { ReportingMonth } from "../api/types";
import { SidePanel } from "../components/ui/SidePanel";
import { formatDate, formatMonth, pluralRu } from "../lib/format";
import { fromKopecks, rub } from "../lib/money";
import { rememberInstrumentScroll } from "./instrumentScroll";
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

type Measure = keyof InvestmentTotals;
type Detail = Measure | "others" | "instrument";

function Figure({ kopecks, exact = false }: { kopecks: string | null; exact?: boolean }) {
  const value = kopecks === null ? null : rub(fromKopecks(BigInt(kopecks)));
  return (
    <strong
      className="money"
      data-tone={moneyTone(value)}
      title={moneyDeltaText(value, "Нет данных")}
    >
      {(exact ? moneyDeltaText : moneyWholeDeltaText)(value, "—")}
    </strong>
  );
}

function Amount({ amount, exact }: { amount: InvestmentAmount; exact?: boolean }) {
  if (amount.coverage === "not_applicable") return <small>Не применимо</small>;
  return (
    <>
      <Figure kopecks={amount.known_kopecks} exact={exact} />
      {amount.coverage === "partial" && <small>Частично</small>}
      {amount.estimate && <small>По оценке</small>}
      {amount.coverage === "unavailable" && <small>Нет данных</small>}
    </>
  );
}

function portfolio(report: number, months: number, id?: string) {
  const params = new URLSearchParams({
    view: "results",
    month: String(report),
    months: String(months),
  });
  if (id) params.set("instrument", id);
  return `/v2/returns?${params}`;
}

function AccountDetails({
  group,
  window,
}: {
  group: InvestmentBreakdown;
  window: InvestmentWindow;
}) {
  const positions = window.positions?.filter((p) => group.position_ids.includes(p.id)) ?? [];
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
                {label}
                <span>
                  <Amount amount={position.totals[key]} exact />
                </span>
              </div>
            ))
          )}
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
    window.others.amount_kopecks !== summary.others.amount_kopecks ||
    window.others.count !== summary.others.count ||
    window.leaders.length !== summary.leaders.length ||
    window.leaders.some(
      (leader, index) =>
        leader.id !== summary.leaders[index].id ||
        leader.amount_kopecks !== summary.leaders[index].amount_kopecks,
    ) ||
    measures.some(([key]) => {
      const actual = window.totals[key];
      const expected = summary.totals[key];
      return (
        actual.known_kopecks !== expected.known_kopecks ||
        actual.coverage !== expected.coverage ||
        actual.estimate !== expected.estimate
      );
    })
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
        <Figure exact kopecks={window.others.amount_kopecks} />
      ) : (
        <Amount exact amount={(instrument ?? window).totals[measure]} />
      )}
      {detail === "price_change" ? (
        <p>
          Переоценка остатка и прибыль или убыток от продаж. Выручка от продажи целиком в доход не
          входит.
        </p>
      ) : detail === "payouts" ? (
        <p>
          Зачисленные купоны, дивиденды и проценты без возврата основной суммы. В результате могут
          учитываться выплаты из выписки без подтверждённого зачисления.
        </p>
      ) : (
        <p>Выплаты уже учтены в результате. Неполные данные могут скрывать и убытки.</p>
      )}
      {window.missing_closed_months.length > 0 && (
        <p>Нет закрытых отчётов за {window.missing_closed_months.length} мес.</p>
      )}
      {rows.length === 0 && <p>Для разбора нет данных за этот период.</p>}
      {rows.map((group) =>
        instrument ? (
          <AccountDetails key={group.id} group={group} window={window} />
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
            <AccountDetails group={group} window={window} />
            <Link
              to={portfolio(report, window.months, group.id)}
              onClick={rememberInstrumentScroll}
            >
              Вклад в портфеле →
            </Link>
          </details>
        ),
      )}
      <Link
        to={portfolio(report, window.months, instrument?.id)}
        onClick={rememberInstrumentScroll}
      >
        {instrument ? "Инструмент в портфеле" : "Все в портфеле"} →
      </Link>
    </>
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
  const { leaders, others, totals } = window;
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
              {label}
              {key === "price_change" && <span aria-hidden="true"> ⓘ</span>}
            </span>
            <Amount amount={totals[key]} />
          </button>
        ))}
      </div>
      <div className={styles.chartHead}>
        <h3>Вклад инструментов</h3>
        <Link
          className={styles.link}
          to={portfolio(report, window.months)}
          onClick={rememberInstrumentScroll}
        >
          Все в портфеле →
        </Link>
      </div>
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
        <p className={styles.note}>Нет сопоставимых ненулевых результатов за этот период.</p>
      )}
      {others.count > 0 && (
        <button
          id="home-contribution-others"
          className={`${styles.leader} ${styles.others}`}
          type="button"
          onClick={() => show("others")}
        >
          <span>
            {leaders.length ? "Ещё " : ""}
            {others.count} {pluralRu(others.count, ["позиция", "позиции", "позиций"])}
          </span>
          <Figure kopecks={others.amount_kopecks} />
          <span aria-hidden="true">›</span>
        </button>
      )}
      <div className={styles.limits}>
        {totals.result.known_kopecks !== null && (
          <button type="button" onClick={() => show("result")}>
            Известная часть ⓘ
          </button>
        )}
        <span>
          {others.unranked_count
            ? "Часть сумм вне рейтинга из-за разного охвата."
            : window.missing_closed_months.length
              ? `Нет закрытых отчётов за ${window.missing_closed_months.length} мес.`
              : totals.result.coverage === "partial"
                ? "Неполные данные могут скрывать убытки."
                : totals.result.known_kopecks !== null
                  ? "Выплаты уже входят в итог."
                  : "Для итога не хватает данных."}
        </span>
      </div>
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
        <Contributions window={window} report={month.id} show={show} />
      )}
      <SidePanel
        open={!!selected}
        fallbackFocusId={opener ? `home-contribution-${encodeURIComponent(opener)}` : undefined}
        title={
          measure?.[1] ?? (selected === "instrument" ? "Вклад инструмента" : "Другие инструменты")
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
