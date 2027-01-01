import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { formatApiError } from "../api/client";
import {
  type CapitalReconciliation,
  type CloseExpenses,
  closeExpenses,
  type ExpenseBasis,
} from "../api/diaryClose";
import { Button, Table, Td, Th } from "../components/ui";
import { formatDate, formatMoney, formatMoneyDelta } from "../lib/format";
import { PRICE_CARRY_LABELS } from "../lib/labels";
import { fromKopecks } from "../lib/money";
import { queryKeys } from "../queryClient";
import { importPath, monthPath, validMonth } from "./spending/common";
import styles from "./UiV2MonthWorkspace.module.css";

const amount = (value: number | null | undefined) =>
  value == null ? "—" : formatMoney(fromKopecks(BigInt(value)));
const delta = (value: number | null | undefined) =>
  value == null ? "—" : formatMoneyDelta(fromKopecks(BigInt(value)));
const classes = {
  cash: "Деньги",
  deposits: "Депозиты до вычета долгов",
  positions: "Позиции без золота",
  gold: "Золото",
  debts: "Вклад долгов",
};
const components = {
  flow: "Доходы минус расходы",
  market: "Брокерские и ИИС без выплат",
  valuation: "Разница оценки",
  gold: "Золото за месяц",
};

function CapitalCheck({ capital: c }: { capital: CapitalReconciliation }) {
  return (
    <details className={styles.closeDetails}>
      <summary>
        Изменение капитала {delta(c.change_kopecks)} ·{" "}
        {c.report_residual_kopecks !== 0
          ? `не объяснено ${delta(c.report_residual_kopecks)}`
          : c.partial || c.needs_review || c.steps.some((step) => step.partial)
            ? "сверка по известным суммам"
            : "суммы сходятся"}
      </summary>
      <p>
        С {formatDate(c.start_date)} по {formatDate(c.end_date)} капитал изменился с{" "}
        {amount(c.start_kopecks)} до {amount(c.end_kopecks)}.{" "}
        {c.partial && "Данные на границах неполны."}
      </p>
      <p>
        {(Object.keys(classes) as (keyof typeof classes)[])
          .filter((k) => c.classes[k] != null)
          .map((k) => `${classes[k]} ${delta(c.classes[k])}`)
          .join(" · ")}
      </p>
      <p>
        В доходах уже учтены проценты вкладов, купоны и дивиденды. Из изменения капитала по очереди
        вычитаем известные суммы. Внутренние переводы и распределение накоплений сохраняют капитал.
        Расход возникает при покупке по кредитке, погашение уменьшает деньги и долг одновременно.
      </p>
      <Table aria-label="Уточнение остатка капитала">
        <thead>
          <tr>
            <Th>Причина</Th>
            <Th numeric>По отчёту</Th>
            <Th numeric>Остаток</Th>
            <Th numeric>С дневником</Th>
            <Th numeric>Остаток</Th>
          </tr>
        </thead>
        <tbody>
          {c.steps.map((s) => (
            <tr key={s.code}>
              <Td>
                {components[s.code]}
                {s.partial ? " · известная часть" : ""}
              </Td>
              <Td numeric>{amount(s.report_kopecks)}</Td>
              <Td numeric>{amount(s.report_residual_kopecks)}</Td>
              <Td numeric>{amount(s.diary_kopecks)}</Td>
              <Td numeric>{amount(s.diary_residual_kopecks)}</Td>
            </tr>
          ))}
        </tbody>
      </Table>
      <p>
        Смена расходов меняет денежный поток и необъяснённый остаток на ту же сумму в
        противоположных направлениях. Изменение капитала остаётся прежним.
      </p>
      <h4>Счета и следующие проверки</h4>
      <p>
        Сначала проверь пропуски, затем крупные изменения. Суммы по счетам показывают движение
        остатков. Причину нужно подтвердить отдельно.
      </p>
      <Table aria-label="Сверка остатков по счетам">
        <thead>
          <tr>
            <Th>Счёт и подтверждения</Th>
            <Th numeric>Начало</Th>
            <Th numeric>Конец</Th>
            <Th numeric>Изменение</Th>
          </tr>
        </thead>
        <tbody>
          {c.accounts.map((a) => (
            <tr key={a.row_key}>
              <Td>
                <details>
                  <summary>
                    {a.name}
                    {a.hint ? " · проверить" : ""}
                  </summary>
                  {a.price_dates.length > 0 && (
                    <p>Даты цен {a.price_dates.map((d) => formatDate(d)).join(", ")}</p>
                  )}
                  {a.price_carries?.length ? (
                    <p>
                      {a.price_carries
                        .map(
                          (carry) =>
                            `${carry.instrument ?? "Позиция"} · ${PRICE_CARRY_LABELS[carry.reason]} · цена от ${formatDate(carry.price_date)} для снимка ${formatDate(carry.snapshot_date)}`,
                        )
                        .join(". ")}
                    </p>
                  ) : null}
                  {a.market_kopecks != null && (
                    <p>
                      Вклад счёта без выплат {amount(a.market_kopecks)} · разница оценки{" "}
                      {amount(a.valuation_kopecks)}
                    </p>
                  )}
                  <p>{a.hint ?? "Сверены доступные остатки за период."}</p>
                </details>
              </Td>
              <Td numeric>{amount(a.start_kopecks)}</Td>
              <Td numeric>{amount(a.end_kopecks)}</Td>
              <Td numeric>{amount(a.delta_kopecks)}</Td>
            </tr>
          ))}
        </tbody>
      </Table>
    </details>
  );
}

function Details({ data: d }: { data: CloseExpenses }) {
  return (
    <>
      <p>
        Доходы {amount(d.income_kopecks)} · распределено накоплений {amount(d.savings_kopecks)}.
        Накопления уменьшают свободный остаток и учитываются отдельно от расходов.
      </p>
      <Table aria-label="Основы расчёта расходов">
        <thead>
          <tr>
            <Th>Основа</Th>
            <Th numeric>Расходы</Th>
            <Th numeric>Остаток после накоплений</Th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <Td>По отчёту · {d.basis === "diary" ? "принятый дневник" : "ручной ввод"}</Td>
            <Td numeric>{amount(d.report_kopecks)}</Td>
            <Td numeric>{amount(d.balance_kopecks)}</Td>
          </tr>
          <tr>
            <Td>
              С дневником{d.partial ? " · неполная выписка" : ""}
              {d.status !== "available" ? " · предварительно" : ""}
            </Td>
            <Td numeric>{amount(d.diary_kopecks)}</Td>
            <Td numeric>{amount(d.diary_balance_kopecks)}</Td>
          </tr>
          {d.basis === "diary" && d.lifecycle === "draft" && (
            <tr>
              <Td>Вернуть ручной расчёт</Td>
              <Td numeric>{amount(d.manual_kopecks)}</Td>
              <Td numeric>{amount(d.manual_balance_kopecks)}</Td>
            </tr>
          )}
        </tbody>
      </Table>
      <p>
        Только выписка <strong>{amount(d.unlinked_bank_kopecks)}</strong> · только ручной ввод{" "}
        <strong>{amount(d.unlinked_manual_kopecks)}</strong> · совпадения{" "}
        <strong>{amount(d.linked_payments_kopecks)}</strong> ({d.linked_count}).
      </p>
      {d.linked_count > 0 && (
        <p>
          В связанных записях отчёта {amount(d.linked_report_kopecks)}, оплачено{" "}
          {amount(d.linked_payments_kopecks)}. Разница с округлёнными суммами{" "}
          {amount(d.rounding_delta_kopecks)}. Каждый платёж учтён один раз.
        </p>
      )}
      {d.template_kopecks !== 0 && (
        <p>В дневник не вошли неподтверждённые шаблоны на {amount(d.template_kopecks)}.</p>
      )}
      <p>
        {d.statement_account_count
          ? `Счетов с выпиской — ${d.statement_account_count}`
          : "Выписки нет"}
        {d.partial ? " · возможны пропуски в датах" : ""} · возвраты {amount(d.returns_kopecks)} ·
        исключено операций {d.excluded_count} · возможных повторов {d.duplicate_count} · на проверке{" "}
        {d.exception_count} · в обработке {d.pending_count} на {amount(d.pending_kopecks)}.
        {Boolean(d.accepted_pending_count) && (
          <> Включено по твоему решению · {d.accepted_pending_count}.</>
        )}
      </p>
      {d.statement_coverage?.map((item) => (
        <p key={`${item.label}-${JSON.stringify(item.periods)}`}>
          {item.label} ·{" "}
          {item.periods.length
            ? item.periods
                .map((period) => `${formatDate(period.from)} – ${formatDate(period.to)}`)
                .join(", ")
            : "даты не подтверждены"}
          {item.full
            ? " · полный месяц"
            : item.closing_unverified
              ? " · частично, расхождение с шапкой"
              : " · неполная выписка"}
        </p>
      ))}
      {d.status === "needs_review" && (
        <p>
          Известная часть {amount(d.known_subtotal_kopecks)}. Разбери спорные операции перед выбором
          дневника.
        </p>
      )}
      {d.status === "pending" && (
        <p>
          Сумма предварительная. Проверь платежи в обработке или обнови выписку после проведения.
        </p>
      )}
      {d.expense_delta_kopecks !== null && (
        <p>
          Изменение расходов с дневником <strong>{amount(d.expense_delta_kopecks)}</strong>.
          Уникальные ручные расходы уже входят в итог.
        </p>
      )}
    </>
  );
}

export function DiaryClose({
  id,
  period,
  closed,
  disabled,
  onPending,
}: {
  id: number;
  period: string;
  closed: boolean;
  disabled: boolean;
  onPending: (busy: boolean) => void;
}) {
  const cache = useQueryClient();
  const key = ["spending", "close", id, period, closed];
  const read = async (signal?: AbortSignal) => {
    const result = await closeExpenses.read(id, signal);
    if (
      result.reporting_month_id !== id ||
      result.month !== period ||
      result.lifecycle !== (closed ? "closed" : "draft")
    )
      throw new Error("Обнови состояние выбранного месяца.");
    return result;
  };
  const query = useQuery({
    queryKey: key,
    queryFn: ({ signal }) => read(signal),
    refetchOnMount: "always",
    gcTime: 0,
  });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState("");
  const d = query.data;
  async function choose(basis: ExpenseBasis) {
    if (!d || closed || disabled || busy || query.isFetching || error) return;
    setBusy(true);
    onPending(true);
    setNotice("");
    let sent = false;
    try {
      const ack = await closeExpenses.choose(id, basis, d.token);
      sent = true;
      const fresh = await read();
      const expected = basis === "diary" ? d.diary_kopecks : d.manual_kopecks;
      if (
        ack.reporting_month_id !== id ||
        ack.basis !== basis ||
        fresh.basis !== basis ||
        fresh.report_kopecks !== expected ||
        ack.report_kopecks !== expected
      )
        throw new Error("Итог не совпал с предпросмотром.");
      cache.setQueryData(key, fresh);
      setNotice(
        basis === "diary"
          ? "Дневник принят. Закрытие месяца остаётся отдельным действием."
          : "Восстановлен ручной расчёт.",
      );
    } catch (cause) {
      setError(
        (sent ? "Не удалось подтвердить сохранение. " : "Результат выбора не подтверждён. ") +
          formatApiError(cause),
      );
    } finally {
      await Promise.all(
        [
          queryKeys.monthCloseWorkflow(id),
          ["month-editor", id],
          queryKeys.monthWorkingStatus,
          queryKeys.planVsActual(id),
          queryKeys.dashboard(id),
          queryKeys.goalSummary(id),
        ].map((queryKey) => cache.invalidateQueries({ queryKey })),
      );
      setBusy(false);
      onPending(false);
    }
  }
  if (query.isError || error)
    return (
      <p role={error ? "alert" : "status"}>
        {error ?? "Сверка расходов недоступна."}{" "}
        <Button
          onClick={async () => {
            const result = await query.refetch();
            if (result.isSuccess) setError(null);
          }}
          disabled={query.isFetching}
        >
          Перечитать сверку
        </Button>
      </p>
    );
  if (!d) return <p role="status">Сверяем расходы…</p>;
  const ready = d.status === "available";
  const journal = validMonth(period);
  return (
    <section id="diary-close" className={styles.expenseCheck} aria-label="Сверка расходов">
      <h3>Расходы по отчёту {amount(d.report_kopecks)}</h3>
      {d.changed && (
        <p role="status">
          Дневник изменился после подтверждения. В отчёте сохранён прежний состав расходов
          {d.report_partial ? " по неполной выписке" : ""}.
        </p>
      )}
      {d.status === "missing" ? (
        <p>Файлы дневника не загружены. В отчёте остаются ручные записи.</p>
      ) : (
        <Details data={d} />
      )}
      {d.capital && <CapitalCheck capital={d.capital} />}
      <div className={styles.sourceNav}>
        {!closed && ready && (d.basis !== "diary" || d.changed) && (
          <Button
            type="button"
            variant="primary"
            disabled={busy || disabled || query.isFetching}
            onClick={() => void choose("diary")}
          >
            {busy
              ? "Сохраняем…"
              : d.partial
                ? "Принять доступную часть дневника"
                : "Принять расходы из дневника"}
          </Button>
        )}
        {!closed && d.basis === "diary" && (
          <Button
            type="button"
            disabled={busy || disabled || query.isFetching}
            onClick={() => void choose("manual")}
          >
            Вернуть ручной расчёт
          </Button>
        )}
        {journal && (
          <Link to={importPath(period, d.exception_count > 0)}>
            {d.exception_count ? "Разобрать исключения" : "Загрузить выписку"}
          </Link>
        )}
        {journal && d.status !== "missing" && (
          <Link to={`${monthPath(period)}#spending-operations`}>Платежи и связи</Link>
        )}
        {journal && d.pending_count > 0 && (
          <Link to={importPath(period, true)}>Проверить платежи в обработке</Link>
        )}
      </div>
      {notice && <p role="status">{notice}</p>}
    </section>
  );
}
