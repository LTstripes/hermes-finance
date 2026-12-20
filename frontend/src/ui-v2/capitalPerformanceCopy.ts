import type { PerformanceReadinessCapability } from "../api/types";

export const goldGaps = new Map([
  [
    "capital_gold_endpoints_unproven",
    "Для переоценки золота нужны подтверждённые оценки на обе даты.",
  ],
  [
    "capital_gold_scope_unproven",
    "Золото нельзя сопоставить на две даты из-за типа инструмента или валюты оценки.",
  ],
  [
    "capital_gold_quantity_changed_history_unproven",
    "Количество золота изменилось. История операций не подтверждена.",
  ],
]);

/**
 * Exact-key owner copy for readiness diagnostics (accepted #529/#530).
 * Keys come from the backend `_RULES` table; unknown keys use a neutral fallback.
 * No substring matching on reason codes.
 */
export type DiagnosticCopy = {
  title: string;
  detail: string;
};

const DIAGNOSTIC_COPY: Record<string, DiagnosticCopy> = {
  excluded_source: {
    title: "Исторические данные исключены из расчёта",
    detail:
      "Источник сохранён; для затронутой исторической доходности требуется полное подтверждение.",
  },
  opening_valuation: {
    title: "Нет подтверждённой оценки на начальную дату",
    detail: "Выбери другую начальную дату либо открой отчёт из данных границы.",
  },
  closing_valuation: {
    title: "Нет подтверждённой оценки на конечную дату",
    detail: "Выбери другую конечную дату либо открой отчёт из данных границы.",
  },
  reporting_month: {
    title: "Отчёт ещё не закрыт",
    detail: "Проверь конкретный отчёт. Месяц не закрывается автоматически.",
  },
  snapshot_date: {
    title: "Дата снимка не подтверждена",
    detail: "Нужен фактический источник даты; текущий курс исправлением не является.",
  },
  position_valuation: {
    title: "Оценка позиции не подтверждена",
    detail: "Нужен фактический источник оценки позиции.",
  },
  membership_history: {
    title: "История состава счетов не подтверждена",
    detail:
      "Подтверди явные конечные интервалы в подготовке данных; текущий флажок счёта прошлое не лечит.",
  },
  membership_changed: {
    title: "Состав счетов менялся за интервал",
    detail: "Можно выбрать другой интервал вручную. История не переписывается ради расчёта.",
  },
  cash_binding: {
    title: "Не подтверждена принадлежность денег",
    detail: "Проверь привязку денег на уровне раздела; это не замена gate доходности.",
  },
  scope_coverage: {
    title: "Компоненты выбранного охвата неполны",
    detail: "Проверь охват на уровне раздела.",
  },
  external_flows: {
    title: "Полнота внешних потоков не подтверждена",
    detail: "Проверь ledger в режиме чтения; причина не локализована.",
  },
  no_recorded_external_flows: {
    title: "В ledger нет записанных внешних потоков",
    detail: "Пустая таблица не доказывает нулевую активность; нужно явное подтверждение полноты.",
  },
  cash_history: {
    title: "Не подтверждена полнота денежной истории",
    detail: "Известные операции проверяются владельцем, затем история подтверждается явно.",
  },
  legacy_flows: {
    title: "Есть legacy-операции без классификации",
    detail:
      "Показаны именно эти записи. Legacy evidence не удаляется и не конвертируется эвристикой.",
  },
  transfer_identity: {
    title: "Перевод не связан",
    detail: "Каноническая связка перевода пока не поддержана.",
  },
  transfer_reconciliation: {
    title: "Перевод не сверен",
    detail: "Каноническая сверка перевода пока не поддержана.",
  },
  transfer_in_transit: {
    title: "Нет принятой оценки денег в пути",
    detail: "Ограничение расчёта; связка перевода его не гарантирует.",
  },
  in_kind_history: {
    title: "Не проверена история неденежных перемещений",
    detail: "Проверяется отдельно через in-kind coverage; из cash coverage не выводится.",
  },
  in_kind_valuation: {
    title: "Неденежное перемещение без подтверждённой стоимости",
    detail: "Факт показан; complete coverage его оценённым не делает.",
  },
  valuation_boundary: {
    title: "Нет подтверждённого наблюдения до/после операции",
    detail:
      "Введи фактически наблюдённую стоимость PRE/POST из источника; значение не вычисляется из потока или месячного итога.",
  },
  valuation_order: {
    title: "Порядок наблюдения не подтверждён",
    detail: "Нужна явная принятая связь; сортировка по ID не используется.",
  },
  historical_fx: {
    title: "Нет принятого перевода в валюту расчёта",
    detail: "Исторический FX-пересчёт не поддержан; текущий курс не исправление.",
  },
  historical_endpoint: {
    title: "Историческая оценка на границе не подтверждена",
    detail:
      "Принятая оценка из источника больше не действует или не соответствует условиям расчёта. Нужна действующая подтверждённая оценка на обе даты.",
  },
  historical_account_flow: {
    title: "Исторический денежный поток счёта не подтверждён",
    detail:
      "Подтверждение операции из источника отсутствует или больше не действует. Нужны действующие подтверждения денежных потоков счёта за интервал.",
  },
  historical_portfolio_flow: {
    title: "Роль исторического потока в портфеле не подтверждена",
    detail:
      "Не подтверждено, является ли операция внешним потоком портфеля или находится вне его охвата. Подтверждения для отдельного счёта недостаточно.",
  },
  xirr_no_root: {
    title: "XIRR не получен: нет подходящего корня",
    detail: "Ограничение solver при пройденных проверках; TWRR при этом сохраняется.",
  },
  xirr_ambiguous: {
    title: "XIRR неоднозначен для этой истории",
    detail: "Однозначность корня не подтверждена; ноль не подставляется, TWRR сохраняется.",
  },
  xirr_convergence: {
    title: "XIRR не сошёлся надёжно",
    detail: "Ограничение solver; повторная запись не помогает.",
  },
  unknown_reason: {
    title: "Результат не получен",
    detail: "Приложение не умеет подробнее объяснить эту причину.",
  },
};

export function diagnosticCopy(key: string): DiagnosticCopy {
  return (
    DIAGNOSTIC_COPY[key] ?? {
      title: "Результат не получен",
      detail: "Приложение не умеет подробнее объяснить эту причину.",
    }
  );
}

export function capabilityCopy(capability: PerformanceReadinessCapability): string {
  switch (capability) {
    case "available":
      return "Доступно к проверке";
    case "requires_reopen":
      return "Доступно после reopen закрытого месяца. Reopen — отдельное действие в закрытии месяца.";
    case "not_implemented":
      return "Возможность пока не реализована.";
    case "source_required":
      return "Нужен фактический источник; приложение не может доказать его отсутствие.";
    case "unsupported":
      return "Ограничение расчёта: исправление вводом невозможно.";
  }
}

/** Only `available` renders an in-page action button; anything else is status text. */
export function hasWorkingAction(capability: PerformanceReadinessCapability): boolean {
  return capability === "available";
}
