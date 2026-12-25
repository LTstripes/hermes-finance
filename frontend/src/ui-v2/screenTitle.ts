const TITLES: Record<string, string> = {
  "/": "Обзор",
  "/v2": "Обзор",
  "/v2/capital": "Портфель",
  "/v2/capital/allocation": "Распределение капитала",
  "/v2/returns": "Доходность",
  "/v2/returns/account": "Доходность по месяцам",
  "/v2/reports": "Отчётные месяцы",
  "/v2/close": "Месяц",
  "/v2/data": "Источники данных",
  "/v2/data/overview": "Настройки",
  "/v2/data/source-intake": "Разбор источника",
  "/v2/data/months": "Отчётные месяцы",
  "/v2/data/payouts": "Выплаты",
  "/v2/data/catalogs": "Счета и инструменты",
  "/v2/data/rules": "Категории и правила",
  "/v2/data/files": "Экспорт и копии",
  "/v2/data/app": "Приложение",
  "/v2/income": "Доходы",
  "/v2/income/goals": "Цели",
  "/v2/income/tax-iis": "Налоги и ИИС",
  "/v2/income/scenario-lab": "Сценарии",
  "/v2/spending": "Расходы",
  "/v2/spending/reserve": "Подушка безопасности",
  "/v2/spending/import": "Загрузка расходов",
  "/v2/spending/rules": "Категории и правила",
  "/v2/spending/analysis": "Разбор расходов",
};

export function screenTitle(pathname: string) {
  if (pathname.startsWith("/v2/returns/instrument/")) return "Инструмент";
  if (pathname.startsWith("/v2/reports/")) return "Отчёт месяца";
  if (pathname.startsWith("/v2/data/months/")) return "Редактор месяца";
  return TITLES[pathname] ?? "Обзор";
}
