import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { getReserve, type ReserveView } from "../../api/spendingReserve";
import { SidePanel } from "../../components/ui/SidePanel";
import { formatMoney, formatPercent } from "../../lib/format";
import { fromKopecks, moneySharePercent, toKopecks } from "../../lib/money";
import sheet from "../ReportSheet.module.css";
import { UiV2WidgetState } from "../UiV2StateBlocks";
import { Money, shortDate, spendingPath } from "./common";
import { useDiaryContext } from "./ExpenseTabs";
import reserve from "./Reserve.module.css";
import styles from "./Spending.module.css";

function QuickReserve({ data }: { data: ReserveView }) {
  const [months, setMonths] = useState("6");
  const monthly = data.monthly ? toKopecks(data.monthly.amount) : null;
  const target = monthly === null ? null : monthly * BigInt(months);
  const difference =
    target !== null && data.reserve ? toKopecks(data.reserve.amount) - target : null;
  return (
    <>
      <div className={styles.between}>
        В резерве <strong>{formatMoney(data.reserve?.amount)}</strong>
      </div>
      <div className={styles.between}>
        Обязательные в месяц <strong>{formatMoney(data.monthly?.amount)}</strong>
      </div>
      {monthly !== null && monthly > 0n && target !== null ? (
        <>
          <p className={sheet.muted}>
            Срок покрытия считаем по средним обязательным расходам. Цель на выбранный период
            учитывает даты платежей.
          </p>
          <label className={styles.trial}>
            Пробная цель · {months} мес.
            <input
              type="range"
              min="1"
              max="12"
              step="1"
              aria-label="Пробная цель в месяцах"
              value={months}
              onChange={(e) => setMonths(e.target.value)}
            />
          </label>
          <div aria-live="polite">
            <div className={styles.between}>
              Нужно <strong>{formatMoney(fromKopecks(target))}</strong>
            </div>
            {difference !== null && (
              <div className={styles.between}>
                {difference < 0n ? "Осталось накопить" : "Запас"}
                <strong>
                  {formatMoney(fromKopecks(difference < 0n ? -difference : difference))}
                </strong>
              </div>
            )}
          </div>
          <p className={sheet.muted}>
            Пробная цель не меняет сохранённый план и календарь платежей.
          </p>
        </>
      ) : (
        <p>
          {monthly === 0n
            ? "При нулевом бюджете срок покрытия не рассчитывается."
            : "Для расчёта укажи обязательные расходы в плане подушки."}
        </p>
      )}
      {!!data.sources.length && (
        <details>
          <summary>
            Доступные средства{data.snapshot_date && ` · ${shortDate(data.snapshot_date, true)}`}
          </summary>
          {data.sources.map((row) => {
            const selected = data.plan.sources.find((item) => item.key === row.key);
            return (
              <div className={styles.between} key={row.key}>
                <span>
                  {row.label}
                  <small>
                    {selected
                      ? selected.portion !== null
                        ? `В резерве ${formatMoney(selected.portion)}`
                        : "Весь остаток в резерве"
                      : "Вне резерва"}
                  </small>
                </span>
                <Money value={row.balance} />
              </div>
            );
          })}
        </details>
      )}
      {(data.basis.length > 0 || data.rules.length > 0) && (
        <details>
          <summary>Состав обязательных расходов</summary>
          {data.basis.map((item) => (
            <div className={styles.between} key={item.id}>
              <span>
                {item.name}
                <small>{item.method === "history" ? "Среднее по истории" : "Своя оценка"}</small>
              </span>
              <Money value={item.amount} />
            </div>
          ))}
          {data.rules.map((item) => (
            <div className={styles.between} key={item.id}>
              {item.title}
              <Money value={item.monthly} />
            </div>
          ))}
        </details>
      )}
    </>
  );
}

export function ReserveCard({ month }: { month: string }) {
  const query = useQuery({
    queryKey: ["spending", "reserve"],
    queryFn: ({ signal }) => getReserve(signal),
  });
  const data = query.isError ? null : query.data;
  const [open, setOpen] = useState(false);
  const state = useDiaryContext(month);
  const href = `${spendingPath}/reserve?month=${month}`;
  // The first read can contain a calendar projection before the owner saves a goal.
  const target = data?.revision ? data.target : null;
  const configured = !!data?.plan.sources.length && !!target;
  const share =
    target && data?.reserve && toKopecks(target.amount) > 0n && toKopecks(data.reserve.amount) >= 0n
      ? moneySharePercent(data.reserve.amount, target.amount)
      : null;
  return (
    <section className={`${sheet.section} ${styles.reserveCard}`}>
      <div className={styles.between}>
        <h2>Подушка</h2>
        {data && (
          <button type="button" className={styles.actionLink} onClick={() => setOpen(true)}>
            {data.coverage_months !== null && data.reserve
              ? `По среднему · ${data.coverage_months.replace(".", ",")} мес.`
              : "Быстрый расчёт"}{" "}
            →
          </button>
        )}
      </div>
      {query.isError ? (
        <UiV2WidgetState retry={() => void query.refetch()} />
      ) : !data ? (
        <p>Проверяем план…</p>
      ) : (
        <>
          {data.reserve ? (
            <div className={styles.between}>
              <strong className={sheet.figureValue}>
                <Money value={data.reserve} />
              </strong>
              {data.snapshot_date && (
                <span className={sheet.figureLabel}>на {shortDate(data.snapshot_date, true)}</span>
              )}
            </div>
          ) : (
            data.plan.sources.length > 0 && (
              <span className={sheet.muted}>Остаток не подтверждён</span>
            )
          )}
          {target && (
            <div className={reserve.goal}>
              <div className={styles.between}>
                Цель до {shortDate(data.plan.end, true)} <Money value={target} />
              </div>
              {share && (
                <div className={styles.actions}>
                  <progress
                    className={reserve.goalBar}
                    max="100"
                    value={share}
                    aria-label="Выполнение цели подушки"
                  />
                  {formatPercent(share, { share: true })}
                </div>
              )}
            </div>
          )}
          <Link to={configured ? href : `${href}#reserve-settings`} state={state}>
            {configured ? "План и календарь платежей" : "Настроить подушку"} →
          </Link>
          <SidePanel open={open} title="Подушка" onClose={() => setOpen(false)}>
            {open && <QuickReserve data={data} />}
            <Link to={`${href}#reserve-settings`} state={state}>
              Изменить состав и цель →
            </Link>
          </SidePanel>
        </>
      )}
    </section>
  );
}
