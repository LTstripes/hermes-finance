/** Presentation only. API availability, severity and calculation gates remain authoritative. */
export const UNAVAILABLE_REASON = "Значение сейчас недоступно";
export type ReasonSurface =
  | "returns"
  | "instrument"
  | "import"
  | "brokerSource"
  | "goal"
  | "risk"
  | "scenario"
  | "draftPayouts"
  | "payoutApply"
  | "brokerReturn"
  | "class"
  | "xirr"
  | "outlook"
  | "gold"
  | "reconciliation"
  | "quote"
  | "bond"
  | "readiness"
  | "readinessTitle"
  | "twrr"
  | "finalReview"
  | "performance"
  | "attribution"
  | "observation"
  | "capture";
export type ReasonActionKind = "instrumentMapping" | "payouts" | "month";
export type ReasonContext = {
  surface?: ReasonSurface;
  month?: string;
  account?: string;
  instrument?: string;
  closed?: boolean;
  actions?: Partial<Record<ReasonActionKind, { available: boolean; href: string }>>;
};
export type ReasonCopy = { message: string; action: { label: "Исправить"; href: string } | null };

// Existing wording is retained where the same code has different screen context.
const COPY: Record<
  string,
  string | ({ default: string } & Partial<Record<ReasonSurface, string>>)
> = {
  instrument_accounts_incomplete:
    "По одному из счетов бумаги не хватает данных для полного расчёта.",
  purchase_allocation_unproven:
    "Недостаточно данных, чтобы распределить стоимость покупок между проданными и открытыми лотами.",
  closing_quantity_unknown: "Количество бумаги на дату оценки не подтверждено.",
  broker_gift_external_flow:
    "Подарок учтён как внешнее поступление для доходности, отдельно от личных пополнений.",
  known_instrument_accounts_only:
    "Сумма известных значений по показанным счетам; пробелы отмечены отдельно.",
  combined_rate_periods_and_flows_not_proven:
    "Общий процент по счетам не подтверждён: периоды и денежные потоки проверяются отдельно.",
  source_sections_not_financially_accepted:
    "Это аналитические данные выписки; они не заменяют данные финансового закрытия месяца.",
  known_source_history_dividends_only:
    "Учтены только известные полученные дивиденды из сохранённой истории выписок каждого включённого счёта.",
  known_source_history_coupons_only:
    "Учтены только известные полученные купоны из сохранённой истории выписок каждого включённого счёта.",
  current_coupon_history_unavailable:
    "Актуальная проверенная история купонов этого счёта недоступна; старые значения не подставляются.",
  coupon_income_unavailable: "Сумма полученных купонов по этому счёту не подтверждена.",
  coupon_history_accounts_missing_or_excluded:
    "По части счетов история отсутствует либо счёт исключён; доступные купоны остальных счетов сохранены.",
  coupon_account_history_periods_differ:
    "Границы доступной истории купонов различаются по счетам и приведены отдельно.",
  source_account_identity_mapping_conflict:
    "Соответствие источника каноническому счёту конфликтует; компонент не включён в известный итог.",
  source_proof_stale: "Проверка выписок устарела; требуется актуальное подтверждение.",
  known_components_only:
    "В известный результат входят только включённые компоненты с подтверждённой основой и отсутствием пересечений.",
  source_only_not_financial_close:
    "Основа — сохранённые выписки; данные не означают принятие финансового месяца.",
  all_history_source_proof_absent: "Проверенный расчёт за всю историю отсутствует.",
  all_history_source_proof_unavailable: "Проверенный расчёт за всю историю недоступен.",
  instrument_name_unavailable: "Название бумаги не подтверждено; используется точный ISIN.",
  instrument_name_conflict:
    "В источниках различаются названия; навигация связана только по точному ISIN.",
  known_received_interest_only: "Включены только известные фактически полученные проценты.",
  deposit_full_history_not_proven: "Полнота истории депозитов не подтверждена.",
  draft_deposit_interest_excluded: "Проценты из черновиков не включены в известный итог.",
  gold_period_return_unproven: "Результат золота за период не подтверждён.",
  snapshot_result_not_period_return:
    "Результат сохранённого снимка не является доходностью периода.",
  saved_snapshot_unrealized_only: "Доступен только сохранённый нереализованный результат.",
  current_catalogue_gold_classification: "Классификация золота основана на текущем справочнике.",
  historical_gold_classification_unproven: "Историческая классификация золота не подтверждена.",
  gold_snapshot_cost_result_missing_or_conflicting:
    "Стоимость, затраты или результат снимка отсутствуют либо противоречат друг другу.",
  gold_cost_return_denominator_unavailable:
    "Нет подтверждённых положительных затрат для процентного результата.",
  gold_dated_trade_history_unavailable: "Подтверждённая история сделок с золотом недоступна.",
  overall_aggregation_pending_review:
    "Общий результат по категориям и общая процентная доходность пока не подтверждены. Доступные компоненты показаны отдельно.",
  historical_brokerage_iis_type_unproven:
    "Исторический тип счёта не подтверждён. Для известной части по всем выпискам включите и брокерские счета, и ИИС.",
  basket_native_identity_unproven:
    "Идентичность счёта или его aliases не подтверждена однозначно; сумма исключена.",
  basket_account_identity_overlap:
    "Представления счетов пересекаются или противоречат друг другу. Сумма исключена во избежание двойного учёта.",
  basket_crossing_reconciliation_unavailable:
    "Есть движения через границу счёта или сведения о переводе. Их общий эффект и расходы для выбранной корзины не подтверждены; месяц исключён.",
  accepted_basket_pnl_and_category_unproven:
    "Подтверждённый денежный мост счёта не является P&L этой корзины; историческая категория также не подтверждена.",
  source_inventory_unproven: "Состав счетов по выпискам не подтверждён.",
  deposit_inventory_unproven: "Нет наблюдений, доказывающих состав депозитов за период.",
  booked_income_incomplete: "Подтверждены не все выплаты.",
  instrument_result_date_mismatch: "Даты расчёта по инструменту расходятся с границами периода.",
  position_result_date_mismatch: "Оценка позиции относится к другому периоду.",
  canonical_snapshot_overlap_unproven: "Сведения по счёту могут пересекаться с уже учтёнными.",
  source_snapshot_overlap_unproven: "Сведения по счёту могут пересекаться с уже учтёнными.",
  snapshot_account_already_covered_by_source: "Данные счёта уже учтены по выписке.",
  instrument_currency_or_type_conflict: "Расходятся валюта или тип инструмента.",
  investment_components_missing: "Нет данных для расчёта результата активов.",
  deposit_snapshot_missing:
    "В этом месяце нет наблюдения по депозитам этого счёта. Это не нулевые проценты.",
  calendar_month_missing_or_not_closed:
    "Нет единственного закрытого отчёта за этот календарный месяц.",
  physical_gold_period_evidence_unavailable:
    "Доходность физического золота за период не подтверждена. Текущая стоимость и прирост от цены покупки её не заменяют.",
  missing_endpoint: {
    default: "Не хватает стоимости на границе периода.",
    returns: "Не хватает стоимости на границе периода.",
    instrument: "Нет подтверждённой стоимости или количества на границе периода.",
  },
  missing_quantity: {
    default: "Не подтверждено количество на границе периода.",
    returns: "Не подтверждено количество на границе периода.",
    instrument: "Нет количества на границе; отсутствие позиции не означает ноль.",
  },
  unknown_flow: "Не все движения денег определены.",
  unknown_flows: "Не все движения денег определены.",
  flow_coverage_gap: "История движений денег покрывает период не полностью.",
  incomplete_source_coverage: {
    default: "Выписки покрывают период не полностью.",
    returns: "Выписки покрывают период не полностью.",
    instrument: "Источники не покрывают весь выбранный период.",
  },
  previous_snapshot_missing: "нет позиции в соседних закрытых месяцах",
  amortization_or_missing_terms: "есть амортизация или не подтверждено её отсутствие",
  reference_conflict: "условия выпуска расходятся с данными поставщика",
  dated_quote_missing: "нет котировки на одну из дат",
  alfa_pdf_price_missing: "для сравнения нужны обе цены из PDF",
  alfa_pdf_price_unverified: "не удалось подтвердить цену по PDF",
  alfa_pdf_price_conflict: "данные PDF расходятся с позицией",
  quote_basis_mismatch: "разные источники, единицы или базы котировок",
  nominal_or_currency_mismatch: "номинал или валюта не совпадают либо не подтверждены",
  prices_not_comparable: "нет сопоставимых цен без НКД",
  full_unit_price_missing: "нет полной цены одной бумаги",
  date_or_currency_unverified: "нужно сверить дату и валюту",
  coupon_path_unknown: "неизвестны будущие купоны",
  variable_coupon_path_unknown: "будущие переменные купоны не подтверждены",
  maturity_unconfirmed: "не подтверждено обязательное погашение",
  offer_absence_unconfirmed: "для расчёта к погашению нужно подтвердить отсутствие оферты",
  amortization_unverified: "не проверена амортизация",
  dated_nominal_missing: "нет остаточного номинала на дату",
  accrued_interest_missing: "нет НКД",
  unit_price_missing: "нет цены за штуку",
  clean_unit_missing: "нет цены без НКД",
  dirty_unit_unconfirmed: "не подтверждена цена с НКД",
  clean_price_or_accrual_missing: "не хватает цены без НКД или самого НКД",
  unit_accrual_inexact: "не подтверждён НКД на одну бумагу",
  statement_unconfirmed: "не подтверждена связь с выпиской",
  offer_not_applicable: "оферты нет",
  price_date_or_quantity_unverified: "нет цены или количества на дату снимка",
  identity_or_currency_unknown: "нужно сверить бумагу и валюту",
  quote_conflict: "котировка расходится со снимком",
  position_value_conflict: "сумма позиции не сходится с ценой",
  source_unverified: "нет подтверждённого источника",
  publication_date_unverified: "неизвестна дата публикации",
  published_after_snapshot: "часть условий опубликована позднее",
  outside_effective_dates: "условия не действовали на дату снимка",
  offer_price_missing: "нет цены выкупа",
  offer_date_missing: "нет будущей даты оферты",
  offer_conflict: "даты оферты расходятся с условиями",
  offer_window_unverified: "не подтверждено окно предъявления",
  schedule_incomplete: "неполный график",
  cash_flow_conflict: "график расходится с условиями",
  offer_not_confirmed: "условия оферты неизвестны",
  redemption_date_missing: "неизвестна дата погашения",
  bond_valuation_basis_unknown: {
    bond: "неизвестно, включает ли итог выписки НКД",
    default: "Для полного результата облигации нужен НКД на обеих границах.",
    returns: "Для полного результата облигации нужен НКД на обеих границах.",
    instrument:
      "Нужна стоимость с учётом НКД на начало и конец периода. НКД может входить в цену или указываться отдельно.",
  },
  non_positive_dietz_denominator: {
    default: "Нет положительной базы для расчёта процента.",
    returns: "Нет положительной базы для расчёта процента.",
    instrument: "Нет положительной базы для Modified Dietz.",
  },
  income_interval_unavailable: "Полученные выплаты за весь этот интервал не подтверждены.",
  interval_rate_unavailable:
    "Расчёт процента для этих границ пока недоступен. Выбери месяц или готовый интервал.",
  accepted_income_breakdown_unavailable:
    "Подтверждённый расчёт не содержит отдельного итога выплат. Они доступны для счетов в группе «По выпискам».",
  accepted_instrument_breakdown_unavailable:
    "Подтверждённый расчёт портфеля не содержит доходности отдельных бумаг. Выбери счёт в группе «По выпискам».",
  payout_link_stale: {
    default: "Связь выплаты с бумагой требует повторной проверки.",
    returns: "Связь выплаты с бумагой требует повторной проверки.",
    instrument: "Сохранённое сопоставление выплаты требует повторной проверки.",
  },
  source_period_inferred: {
    default: "Даты остатков в выписке не подтверждены.",
    returns: "Даты остатков в выписке не подтверждены.",
    instrument: "Период выписки выведен из операций; даты остатков не подтверждены.",
  },
  seam_mismatch: "Остатки соседних периодов расходятся.",
  calendar_month_not_closed: "За этот месяц пока нет закрытого отчёта.",
  calendar_month_missing: "Нет результата за полный календарный месяц.",
  calendar_month_ambiguous: "Нельзя однозначно выбрать результат месяца.",
  calendar_month_unavailable: "Результат месяца недоступен.",
  partial_calendar_month: "Неполный календарный месяц не включён в сумму.",
  exact_t_invest_mapping_required:
    "Нужно принятое сопоставление T-Invest в справочнике. Автоматический поиск не запускается.",
  exact_instrument_required:
    "Нужно подтвердить точную карточку инструмента; новый ISIN не принимается автоматически.",
  quantity_absent_or_ambiguous:
    "На выбранную дату нет однозначного количества по этому счёту и ISIN.",
  quantity_unknown: "Количество не подтверждено. Выбери дату конца точной сохранённой выписки.",
  quantity_date_unproven: "Дата количества не подтверждена как конец отчётного дня.",
  overlapping_quantity_conflict:
    "Выписки расходятся в количестве. Нужно разобрать исходные доказательства.",
  endpoint_unsettled: {
    default:
      "Расчёты на границе не завершены; это количество нельзя использовать для предварительного просмотра.",
    instrument:
      "Расчёты на границе не завершены; это количество нельзя использовать для предварительного просмотра.",
    import: "Фактическое и ожидаемое количество бумаг на конец периода различаются.",
  },
  account_binding_conflict: "Привязки счёта противоречат друг другу. Проверь разбор источников.",
  actual_provider_identity_unproven:
    "Совпадение с actual — только кандидат. Идентичность выплаты провайдера не доказана.",
  actual_attribution_unresolved:
    "Есть неуточнённые фактические выплаты. Будущий доход не подтверждён.",
  duplicate_provider_identity:
    "Повторная или неоднозначная идентичность события исключена из future.",
  error: "Не удалось получить ответ провайдера. Запрос можно повторить явно.",
  face_value_assumed: "Номинал сделки принят с допущением; нужен датированный источник.",
  trade_face_value_missing:
    "Нет номинала на дату сделки; сумма прочитана по правилу MyBroker с НКД.",
  account_money_unattributed:
    "На счёте есть операции без привязки к бумаге: результат по ней может быть неполным.",
  income_assumed: "Классификация выплаты основана на правиле по умолчанию.",
  instrument_type_unknown: "Тип инструмента не подтверждён.",
  trade_nkd_basis_unknown: "Не подтверждено, входит ли НКД в сумму сделки.",
  trade_nkd_basis_conflict: "Источники противоречат друг другу о составе НКД сделки.",
  purchase_nkd_basis_unknown: "Полный учёт НКД в стоимости покупки неизвестен.",
  source_nkd_conflict:
    "НКД в документах расходится; стоимость сделки рассчитана по цене и номиналу.",
  trade_missing_settlement: "Нужна дата фактического денежного или депозитарного расчёта.",
  trade_identity_unresolved: "Не установлена полная нативная идентичность сделки.",
  trade_components_missing: "Не хватает составляющих суммы сделки.",
  unmatched_trade_money: "Не установлена принадлежность денежной строки сделке.",
  trade_money_cash_conflict: "Сумма сделки расходится с денежными строками.",
  quantity_events_incomplete: "Не все движения количества подтверждены.",
  quantity_reconciliation_mismatch: "Количество не сверено с учтёнными движениями.",
  payout_link_unresolved_no_match: "Нужно точное сопоставление выплаты с инструментом.",
  pdf_xml_payout_mismatch: "Суммы выплат в XML и PDF расходятся.",
  unattributed_income: "Есть выплата без подтверждённого инструмента.",
  unallocated_instrument_cost: "Не установлена принадлежность расхода инструменту.",
  overlap_income_ambiguous:
    "Сумма выплат не определена: пересекающиеся выписки содержат разные записи.",
  unrecognized_money: "Есть нераспознанная денежная операция.",
  unallocated_compensation:
    "Доход счёта известен; его распределение между инструментами не подтверждено.",
  source_return_proof_compatibility_unchecked:
    "Подтверждение сохранено; совместимость с обновлением ещё не проверена.",
  repo_trade_unsupported: "Экономика REPO не поддерживается этим расчётом.",
  redemption_amortization_unsupported: "Не подтверждена экономика погашения или амортизации.",
  "4_Transfers_unsupported": {
    default: "Есть неразобранные переводы или аннулирование бумаг.",
    instrument: "Есть неразобранные переводы или аннулирование бумаг.",
    import: "Операции перевода требуют отдельной сверки.",
    brokerSource: "Переводы требуют сверки",
  },
  "5_UFSR_unsupported": {
    default: "Служебная секция источника не распознана полностью.",
    instrument: "Служебная секция источника не распознана полностью.",
    import: "В разделе UFSR есть неподдерживаемые данные.",
    brokerSource: "Данные UFSR не поддерживаются",
  },
  unparsed_source_rows: {
    default: "Не все структуры выписки распознаны.",
    instrument: "Не все структуры выписки распознаны.",
    brokerSource: "Есть неразобранные строки отчёта",
  },
  no_trajectory_model: "Недостаточно данных, чтобы надёжно спрогнозировать будущую дату.",
  goal_inactive: "Цель сейчас неактивна.",
  unsupported_goal_type: "Для этого типа цели автоматический расчёт пока не поддерживается.",
  unsupported_calculation_mode: "Для выбранного способа расчёта прогноз пока не поддерживается.",
  bank_identity_not_persisted: "банк не указан для этих данных",
  broker_identity_not_persisted: "брокер не указан для этих данных",
  cash_not_account_linked: "наличные не связаны со счётом",
  currency_conversion_not_supported: "пересчёт валюты для этого среза не поддерживается",
  currency_not_persisted: "валюта не указана",
  deposit_forecast_not_concentratable: "по оценке депозита нет датированного события",
  instrument_not_persisted: "инструмент не указан для события",
  instrument_type_not_authoritative: {
    default: "класс инструмента не подтверждён сохранёнными данными",
    risk: "класс инструмента не подтверждён сохранёнными данными",
    scenario: "Тип инструмента — не авторитетный признак акций (без look-through в фонды)",
  },
  issuer_not_persisted: "эмитент не указан",
  maturity_not_persisted: "срок погашения не указан",
  no_dated_payouts: "датированных событий в окне нет",
  unsupported_position_valuation: "оценка позиции непригодна для расчёта",
  quantity_control_mismatch: "Количество по позиции расходится с движениями бумаг в выписке.",
  latest_closed_required: "Для текущего прогноза нужен последний закрытый снимок.",
  financial_draft_required: "Сначала сохрани финансовый DRAFT из проверенной выписки.",
  closed_month: {
    default: "Месяц закрыт; обновление доступно после явного открытия заново.",
    draftPayouts: "Месяц закрыт; обновление доступно после явного открытия заново.",
    payoutApply: "Месяц закрыт. Сначала открой его для редактирования.",
  },
  draft_changed: "DRAFT или сопоставление изменились. Обнови чтение и проверь данные.",
  preview_changed: {
    default: "Данные изменились во время запроса. Обнови чтение.",
    draftPayouts: "Данные изменились во время запроса. Обнови чтение.",
    payoutApply: "Предпросмотр изменился. Обнови его и проверь выбор.",
  },
  source_projection_changed:
    "Количество или стоимость отличаются от принятой выписки; нужна сверка DRAFT.",
  mapping_ambiguous: "Найдено несколько UID. Выбери точное сопоставление в справочнике бумаг.",
  mapping_unavailable:
    "UID не найден или провайдер недоступен; проверь сопоставление и настройки Т-Инвест.",
  mapping_excluded: "Бумага исключена из обновления; проверь её сопоставление в справочнике.",
  saved_provider_identity_changed:
    "Сохранённые прогнозы используют другой UID. Сначала проверь прежние события в календаре выплат.",
  mapping_exact_identity_required:
    "Провайдер не подтвердил точные ISIN, тип и валюту; нужна ручная проверка.",
  actual_payout_review_required:
    "Есть связь с фактической выплатой. Проверь существующую сверку выплат.",
  payout_identity_review_required:
    "Возможный дубликат или отменённая выплата. Нужна ручная проверка.",
  provider_error: {
    default: "Провайдер не вернул подтверждённый ответ. Сохранённые прогнозы остаются доступны.",
    draftPayouts:
      "Провайдер не вернул подтверждённый ответ. Сохранённые прогнозы остаются доступны.",
    payoutApply: "T-Invest не удалось безопасно перечитать данные. Ничего не применено.",
  },
  provider_empty:
    "Провайдер не вернул событий. Это не подтверждает отсутствие будущих выплат; сохранённые прогнозы остаются доступны.",
  refresh_unconfirmed: "Результат запроса не подтверждён. Обнови чтение сохранённых прогнозов.",
  readback_unconfirmed: "Запись отправлена, но её чтение не подтверждено. Обнови чтение.",
  position_not_positive: "Положительная позиция в принятом DRAFT отсутствует.",
  account_crossing_coverage_unproved:
    "Не подтверждён полный список датированных пополнений и выводов счёта.",
  money_disposition_unresolved:
    "H2 не может подтвердить назначение одного или нескольких денежных событий. Принятого Money proof может быть недостаточно для поддержки события в H2.",
  legacy_cash_or_transfer_overlap:
    "Есть денежные события или переводы без совместимого подтверждения H2.",
  coupon_target_scope_conflict:
    "Основания купона не соответствуют счёту, периоду или инструменту H2.",
  material_account_exposure_unassessed:
    "Не подтверждено влияние REPO, UFSR, custody или движений бумаг.",
  statement_inventory_incomplete: "Не подтверждён полный состав счёта на обе даты.",
  statement_endpoint_value_unavailable:
    "Нет подтверждённой оценки позиций или отдельного остатка в рублях.",
  statement_source_revision_changed:
    "Источник изменился после принятия; требуется актуальная проверка.",
  statement_preview_stale:
    "Основания изменились после просмотра. Обнови результат перед экспортом.",
  frozen_dependency_changed: "Ранее подтверждённые основания изменились; требуется новая проверка.",
  statement_account_evidence_invalid: "Нельзя проверить привязку источника к счёту.",
  statement_dependencies_invalid: "Нельзя проверить актуальные основания принятой выписки.",
  statement_overlapping_source: "Есть другой источник с пересекающимся периодом.",
  statement_account_membership_unproved:
    "Не подтверждена принадлежность полного состава источника выбранному счёту.",
  not_computable_xirr_no_valid_root: {
    default: "Для этих движений нет допустимого корня MWR.",
    brokerReturn: "Для этих движений нет допустимого корня MWR.",
    class: "Для подтверждённого ряда не существует допустимого значения XIRR.",
  },
  not_computable_xirr_root_ambiguity: {
    default: "Нельзя подтвердить единственный корень MWR.",
    brokerReturn: "Нельзя подтвердить единственный корень MWR.",
    class:
      "Метод XIRR не может выбрать однозначный корень. Это ограничение метода, а не нехватка операций.",
    xirr: "Расчёт недоступен: однозначность корня для этой истории не подтверждена.",
  },
  not_computable_xirr_convergence_failed: {
    default: "Численный расчёт не сошёлся с требуемой точностью.",
    brokerReturn: "Численный расчёт не сошёлся с требуемой точностью.",
    class: "Метод XIRR не сошёлся. Это численное ограничение, а не нехватка операций.",
  },
  outlook_not_available_until_closed:
    "Данные следующего месяца появятся после закрытия текущего отчёта.",
  outlook_section_unavailable:
    "Для следующего месяца пока недостаточно подтверждённых датированных данных.",
  instrument_disposition_reconciliation_required:
    "Изменение принятого решения об инструменте требует отдельной сверки.",
  mybroker_excluded_source_impact:
    "Источник сохранён; для затронутой исторической доходности требуется полное подтверждение.",
  pending_not_cash: "Есть нерассчитанная сделка: фактического денежного потока пока нет.",
  trade_ids_incomplete:
    "Не хватает одного из двух ID сделки: автоматическое сопоставление недоступно.",
  settlement_cash_missing_or_ambiguous: "Денежная строка расчётов отсутствует или неоднозначна.",
  commission_basis_unresolved: {
    default: "Не установлено, включена ли комиссия в сумму расчётов.",
    import: "Не установлено, включена ли комиссия в сумму расчётов.",
    brokerSource: "Учёт комиссии не подтверждён",
  },
  money_link_ambiguous: "Первый ID связан с несколькими сделками: нужна сверка.",
  money_link_missing: "Для денежной строки не найдена сделка с полным ID.",
  money_semantics_unsupported: {
    default: "Есть денежные операции, для которых правила ещё не установлены.",
    import: "Есть денежные операции, для которых правила ещё не установлены.",
    brokerSource: "Денежные операции не разобраны",
  },
  immutable_trade_conflict: "Изменились исходные условия сделки: нужна сверка.",
  trade_material_conflict: "Повторная запись сделки содержит другие существенные данные.",
  pending_disappeared: "Нерассчитанная сделка исчезла без подтверждённого расчёта.",
  settled_to_pending_conflict: "Рассчитанная сделка снова отмечена как нерассчитанная.",
  document_coverage_conflict:
    "Те же байты отчёта уже сохранены с другим периодом или source account.",
  accepted_mapping_conflict: "Сохранённое сопоставление изменилось: нужна сверка.",
  accepted_class_coverage_requires_reconciliation:
    "Данные могут противоречить принятому подтверждению периода. Сначала нужна сверка этого подтверждения.",
  accepted_endpoint_quantity_conflict: "Количество бумаг расходится с принятым месячным срезом.",
  accepted_parser_version_conflict:
    "Документ уже сохранён другой версией разбора: загрузи отдельный отчёт за этот период.",
  endpoint_beginning_quantity_unavailable:
    "Нет начального количества позиции: endpoint-доказательства неполны.",
  endpoint_value_unavailable:
    "Нет начальной или конечной стоимости позиции: оценка не подтверждена.",
  rub_money_unavailable: "Строка рублёвого остатка не наблюдалась: остаток неизвестен, а не ноль.",
  rub_money_incomplete: "В строке рублёвого остатка отсутствует сумма начала или конца.",
  position_row_unclassified: "Есть строка позиции без подтверждённого типа: она не сохранена.",
  rub_money_ambiguous: "Найдено несколько строк рублёвого остатка: однозначная сумма недоступна.",
  gold_trade_history_incomplete: "Подтверди полноту истории операций.",
  gold_zero_start_unproven: "Не подтверждён остаток на начало истории.",
  clean_partial_result: "Показана только известная часть результата.",
  short_holding:
    "Годовая доходность считается, когда деньги в среднем пролежали в позиции не меньше года.",
  holding_period_unknown: "Не удалось сопоставить покупки с продажами, срок владения неизвестен.",
  position_inception_unproven: "Позиция открыта раньше начала доступной истории.",
  invested_amount_incomplete: "Известны не все покупки, сумма вложений неполная.",
  zero_invested: "Покупок в доступной истории нет, процент не считается.",
  first_purchase_date_unknown: "Неизвестна дата первой покупки.",
  position_flows_before_first_purchase: "Есть движения по бумаге раньше первой известной покупки.",
  position_result_unknown: "Итог позиции пока неизвестен.",
  selected_components_incomplete: "Показана только известная часть результата.",
  gold_fifo_order_unproven:
    "Порядок покупок и продаж в один день не подтверждён; разложение результата недоступно.",
  gold_separate_fees_unknown: "Уточни отдельные комиссии.",
  gold_amount_derived: "Сумма сделки рассчитана по сохранённой цене и количеству.",
  gold_quantity_mismatch: "Количество по операциям не совпадает с заявленным остатком.",
  gold_snapshot_quantity_mismatch: "Количество в сохранённой оценке не совпадает с историей.",
  gold_negative_running_quantity: "Продажа превышает количество золота на эту дату.",
  gold_saved_valuation_unavailable: "Не хватает сохранённой оценки остатка.",
  gold_quote_unavailable: "Не хватает сохранённой оценки остатка.",
  gold_valuation_outside_complete_scope: "Дата оценки выходит за подтверждённую историю.",
  gold_future_price_date: "Дата цены находится за пределами снимка.",
  gold_cost_allocation_unproven: "Разделение результата продаж и остатка не подтверждено.",
  fx_translation_basis_unavailable:
    "Нет авторитетной базы валютного пересчёта: точный стресс-результат не рассчитывается",
  missing_currency: "Валюта инструмента отсутствует или некорректна",
  no_deterministic_income_relationship: "У сценария нет детерминированной связи с этим доходом",
  no_fund_lookthrough: "Фонды не раскрываются до акций (без look-through)",
  no_future_capital_trajectory: "Траектория будущего капитала не моделируется",
  goal_price_basis_not_defined: "Для цели не задана ценовая база",
  no_live_fx_lookup: "Живой валютный курс не запрашивается",
  no_inferred_fx_exposure: "Валютная экспозиция не достраивается по косвенным признакам",
  no_hedge_inference: "Хеджирование не предполагается",
  no_ticker_name_issuer_domicile_inference: "Эмитент и страна не выводятся из тикера или названия",
  mapping_unresolved: "Сопоставление не подтверждено.",
  account_mapping_unresolved: "Счёт брокера ещё не сопоставлен.",
  instrument_mapping_unresolved: "Инструмент брокера ещё не сопоставлен.",
  "duplicate provider account identifier in snapshot":
    "В данных брокера повторяется один и тот же счёт.",
  "explicit mapping targets a Hermes account id that does not exist":
    "Выбранный локальный счёт больше не найден.",
  "no explicit owner mapping for provider account": "Счёт брокера ещё не сопоставлен.",
  "conflicting metadata for the same provider instrument identifier":
    "Для одного инструмента брокера получены противоречивые данные.",
  "provider account is not present in the snapshot account set":
    "Счёт брокера отсутствует в полученном снимке.",
  "provider account mapping is unresolved": "Не удалось подтвердить сопоставление счёта брокера.",
  "provider instrument is not present in the snapshot identity set":
    "Инструмент брокера отсутствует в полученном снимке.",
  "provider instrument mapping is unresolved":
    "Не удалось подтвердить сопоставление инструмента брокера.",
  "position identity or provider quantity is unresolved":
    "Не удалось подтвердить позицию или её количество.",
  "duplicate provider rows map to the same canonical account+instrument; no aggregation rule":
    "Несколько строк брокера указывают на одну позицию; правила объединения нет.",
  "provider-only position; no matching Hermes position":
    "Позиция есть у брокера, но не найдена локально.",
  "Hermes-only position; no provider row with resolved identity":
    "Позиция есть локально, но не найдена у брокера.",
  token_unavailable:
    "Автообновление котировок недоступно: read-only токен не настроен. Текущая цена не меняется. Можно ввести цену вручную в таблице позиций.",
  provider_network:
    "Внешний источник котировок временно недоступен. Локальное приложение работает.",
  quote_unavailable: {
    default: "Подходящей котировки нет. Текущая сохранённая цена не меняется.",
    quote: "Подходящей котировки нет. Текущая сохранённая цена не меняется.",
    readiness: "Для некоторых позиций нет доступной котировки в допустимом периоде.",
    readinessTitle: "Котировки требуют проверки",
  },
  unsupported: "Этот инструмент обновляется вручную. Текущая цена остаётся как есть.",
  malformed: "Ответ источника нельзя безопасно использовать. Текущая цена не меняется.",
  unmapped: "Внешний источник для этой позиции не настроен. Можно ввести цену вручную.",
  excluded: "Автообновление для этой позиции отключено. Можно ввести цену вручную.",
  ambiguous: "Нельзя автоматически выбрать источник. Текущая цена не меняется.",
  validation_error: "Выбранные строки больше нельзя применить в этом состоянии.",
  persistence_error: "Не удалось сохранить выбранный набор. Все изменения отменены.",
  mybroker_class_reconciliation_required:
    "Данные MyBroker требуют исторической сверки операций и их класса. Импорт отчёта сам по себе не подтверждает интервал без движений.",
  unsupported_class:
    "Доходность этого класса пока не поддерживается. Дополнительные подтверждения не откроют расчёт.",
  unsupported_currency: "Этот расчёт поддерживает только подтверждённые оценки в рублях.",
  membership_incomplete_or_changed: "История участия счетов неполна или изменилась.",
  historical_universe_empty: "Исторический состав портфеля не подтверждён.",
  exact_endpoint_missing_or_ambiguous: "Нет однозначной оценки на точную дату границы периода.",
  reporting_month_not_closed: "Отчёт на границе периода ещё не закрыт.",
  historical_class_unknown: "Историческая принадлежность позиций к классу не подтверждена.",
  historical_class_reclassified: "Классификация позиций менялась в выбранном периоде.",
  archived_position_incomplete: "Подтверждения по архивным позициям неполны.",
  cash_flow_class_unknown: "Класс денежной операции не подтверждён.",
  known_cash_crossing:
    "Есть денежное движение через границу класса: интервал без таких движений не подтверждён.",
  in_kind_class_unknown: "Класс неденежного движения не подтверждён.",
  external_in_kind_crossing: "Есть внешнее неденежное движение через границу класса.",
  internal_transfer_ambiguous: "Внутреннее перемещение не подтверждено однозначно.",
  position_set_changed:
    "Состав позиций изменился: подтверждение интервала без движений неприменимо.",
  position_quantity_changed:
    "Количество позиций изменилось: подтверждение интервала без движений неприменимо.",
  class_endpoint_empty: "На границе периода нет позиций класса для расчёта доходности.",
  no_crossing_coverage_missing_or_ambiguous:
    "Нет однозначного подтверждения отсутствия движений через границу класса за весь точный интервал.",
  opening_class_inventory_not_complete: "Полный состав класса на начальную дату не подтверждён.",
  closing_class_inventory_not_complete: "Полный состав класса на конечную дату не подтверждён.",
  no_crossing_coverage_not_complete:
    "Подтверждение отсутствия движений через границу класса не имеет статуса «полное».",
  no_crossing_material_changed:
    "Исходные факты изменились после подтверждения интервала. Подтверждение больше не действует.",
  not_computable_twrr_zero_or_negative_denominator: {
    default: "TWRR не определён при нулевом или отрицательном начальном капитале.",
    class: "TWRR не определён при нулевом или отрицательном начальном капитале.",
    twrr: "Расчёт недоступен: один из периодов не имеет положительной базы расчёта.",
  },
  snapshot_date_required: {
    default: "Укажи дату снимка месяца, чтобы сервер мог проверить и закрыть этот месяц.",
    readiness: "Укажи дату снимка месяца, чтобы сервер мог проверить и закрыть этот месяц.",
    readinessTitle: "Дата снимка не задана",
    finalReview: "Сначала укажи дату снимка",
  },
  salary_tax_history_incomplete: {
    default:
      "Часть истории года ещё не закрыта. Это стоит проверить, но закрытие месяца не блокируется.",
    readiness:
      "Часть истории года ещё не закрыта. Это стоит проверить, но закрытие месяца не блокируется.",
    readinessTitle: "История зарплатного НДФЛ неполная",
  },
  unresolved_payout_reconciliation: {
    default:
      "Есть выплаты с неразрешённым сопоставлением. Пока действует безопасный режим «только ручные»; закрытие не блокируется.",
    readiness:
      "Есть выплаты с неразрешённым сопоставлением. Пока действует безопасный режим «только ручные»; закрытие не блокируется.",
    readinessTitle: "Выплаты требуют решения",
  },
  section_empty: {
    default:
      "Необязательный раздел пока не заполнен. Это справочная информация и не блокирует закрытие.",
    readiness:
      "Необязательный раздел пока не заполнен. Это справочная информация и не блокирует закрытие.",
    readinessTitle: "Раздел месяца пуст",
  },
  provenance_summary: {
    default: "Проверь состав источников, которые вошли в расчёты этого месяца.",
    readiness: "Проверь состав источников, которые вошли в расчёты этого месяца.",
    readinessTitle: "Источники данных месяца",
  },
  backup_present: {
    default: "Для месяца доступна резервная копия данных.",
    readiness: "Для месяца доступна резервная копия данных.",
    readinessTitle: "Резервная копия есть",
  },
  backup_none: {
    default: "Резервная копия ещё не создана. Это контекст, а не блокер закрытия.",
    readiness: "Резервная копия ещё не создана. Это контекст, а не блокер закрытия.",
    readinessTitle: "Резервной копии нет",
  },
  month_already_closed: {
    default: "Повторное закрытие недоступно; при необходимости используй явное повторное открытие.",
    readiness:
      "Повторное закрытие недоступно; при необходимости используй явное повторное открытие.",
    readinessTitle: "Месяц уже закрыт",
  },
  quote_current: {
    default: "Применённые котировки соответствуют дате оценки месяца.",
    readiness: "Применённые котировки соответствуют дате оценки месяца.",
    readinessTitle: "Котировки в актуальном окне",
  },
  quote_stale: {
    default: "Некоторые применённые котировки старше допустимого окна относительно даты оценки.",
    readiness: "Некоторые применённые котировки старше допустимого окна относительно даты оценки.",
    readinessTitle: "Есть устаревшие котировки",
  },
  quote_source_timestamp_inconsistent: {
    default: "Дата котировки позже даты оценки месяца, поэтому её актуальность нельзя подтвердить.",
    readiness:
      "Дата котировки позже даты оценки месяца, поэтому её актуальность нельзя подтвердить.",
    readinessTitle: "Дата котировки не совпадает с оценкой",
  },
  mapped_quote_not_applied: {
    default: "Для части инструментов настроен источник котировок, но текущая цена пока не из него.",
    readiness:
      "Для части инструментов настроен источник котировок, но текущая цена пока не из него.",
    readinessTitle: "Котировка ещё не применена",
  },
  manual_source_no_provider_timestamp: {
    default: "Ручное значение не имеет времени наблюдения провайдера и не считается устаревшим.",
    readiness: "Ручное значение не имеет времени наблюдения провайдера и не считается устаревшим.",
    readinessTitle: "Ручное значение без времени провайдера",
  },
  historical_quote_provenance_present: {
    default: "После ручного изменения сохранилась исходная история котировки.",
    readiness: "После ручного изменения сохранилась исходная история котировки.",
    readinessTitle: "Сохранена история котировки",
  },
  payout_event_present: {
    default:
      "В расчёт вошли принятые выплаты. Их дата — событие, а не показатель свежести котировки.",
    readiness:
      "В расчёт вошли принятые выплаты. Их дата — событие, а не показатель свежести котировки.",
    readinessTitle: "В месяце есть выплаты",
  },
  payout_none_for_month: {
    default: "В выбранном месяце нет принятых выплат провайдера.",
    readiness: "В выбранном месяце нет принятых выплат провайдера.",
    readinessTitle: "Выплат в месяце нет",
  },
  payout_not_freshness_classified: {
    default: "Дата выплаты — событие, а не котировка; по возрасту она не помечается устаревшей.",
    readiness: "Дата выплаты — событие, а не котировка; по возрасту она не помечается устаревшей.",
    readinessTitle: "Выплаты проверяются отдельно",
  },
  broker_baseline_present: {
    default: "В месяце есть подтверждённый владельцем текущий срез брокера.",
    readiness: "В месяце есть подтверждённый владельцем текущий срез брокера.",
    readinessTitle: "Срез брокера подтверждён",
  },
  broker_observation_not_freshness_classified: {
    default:
      "Время наблюдения брокера используется отдельно и не превращается в свежесть котировки.",
    readiness:
      "Время наблюдения брокера используется отдельно и не превращается в свежесть котировки.",
    readinessTitle: "Срез брокера не оценивается как котировка",
  },
  statement_event_present: {
    default: "В расчёт вошли принятые события выписки Alfa. Их дата относится к событию документа.",
    readiness:
      "В расчёт вошли принятые события выписки Alfa. Их дата относится к событию документа.",
    readinessTitle: "В месяце есть события выписки",
  },
  statement_none_for_month: {
    default: "В выбранном месяце нет принятых событий выписки Alfa.",
    readiness: "В выбранном месяце нет принятых событий выписки Alfa.",
    readinessTitle: "Событий выписки в месяце нет",
  },
  statement_not_freshness_classified: {
    default: "Дата в выписке — событие документа, а не котировка; по возрасту она не устаревает.",
    readiness: "Дата в выписке — событие документа, а не котировка; по возрасту она не устаревает.",
    readinessTitle: "События выписки проверяются отдельно",
  },
  manual_month_data_present: {
    default: "В месяце есть данные, которые ведутся вручную.",
    readiness: "В месяце есть данные, которые ведутся вручную.",
    readinessTitle: "Есть ручные данные месяца",
  },
  manual_month_data_empty: {
    default: "В месяце нет ручных доходов, расходов, накоплений и ожидаемых выплат.",
    readiness: "В месяце нет ручных доходов, расходов, накоплений и ожидаемых выплат.",
    readinessTitle: "Ручных данных месяца нет",
  },
  deposit_cash_present: {
    default: "В месяце есть данные по депозитам или остаткам кэша.",
    readiness: "В месяце есть данные по депозитам или остаткам кэша.",
    readinessTitle: "Есть депозиты или остатки кэша",
  },
  deposit_cash_empty: {
    default: "В месяце нет депозитов и остатков кэша.",
    readiness: "В месяце нет депозитов и остатков кэша.",
    readinessTitle: "Депозитов и кэша нет",
  },
  deposit_cash_local_edit_only: {
    default:
      "Для этих данных есть только локальное время правки, а не время наблюдения провайдера.",
    readiness:
      "Для этих данных есть только локальное время правки, а не время наблюдения провайдера.",
    readinessTitle: "Депозиты и кэш ведутся локально",
  },
  source_timestamp_unavailable: {
    default: "Отсутствие времени наблюдения не означает, что данные устарели.",
    readiness: "Отсутствие времени наблюдения не означает, что данные устарели.",
    readinessTitle: "Время наблюдения недоступно",
  },
  multiple_providers: {
    default: "В выбранном месяце есть данные более чем одного провайдера.",
    readiness: "В выбранном месяце есть данные более чем одного провайдера.",
    readinessTitle: "В месяце несколько источников",
  },
  settlement_principal_unresolved: "Основная сумма расчётов не подтверждена",
  instrument_currency_unproven: "Валюта бумаги не подтверждена источником",
  instrument_type_unproven: "Тип бумаги не подтверждён",
  repo_identity_unsupported: "Финансовый смысл REPO не установлен",
  source_intake_pending: "Разбор ещё не сверён с принятым финансовым DRAFT",
  source_intake_identity_deferred: "В разборе остались отложенные решения по бумагам",
  source_intake_currency_conflict: "Валюта предложения противоречит подтверждённым данным",
  source_intake_currency_unsupported: "Финансовое принятие этой валюты не поддерживается",
  source_intake_public_proof_stale: "Публичное подтверждение устарело; требуется обновление",
  optional_empty: "Не заполнено · не блокирует закрытие",
  no_position_snapshots: "Нет позиций для отдельной проверки",
  not_computable_opening_valuation_missing: {
    default: "Нет подтверждённой оценки на начальную дату.",
    performance: "Нет подтверждённой оценки на начальную дату.",
    xirr: "Расчёт недоступен: нет полного набора подтверждённых оценок на границах периода.",
    attribution: "Не подтверждены оценки стоимости на границах выбранного периода.",
  },
  not_computable_closing_valuation_missing: {
    default: "Нет подтверждённой оценки на конечную дату.",
    performance: "Нет подтверждённой оценки на конечную дату.",
    xirr: "Расчёт недоступен: нет полного набора подтверждённых оценок на границах периода.",
    attribution: "Не подтверждены оценки стоимости на границах выбранного периода.",
  },
  not_computable_external_flows_incomplete: {
    default: "Полнота внешних пополнений и снятий не подтверждена.",
    performance: "Полнота внешних пополнений и снятий не подтверждена.",
    xirr: "Расчёт недоступен: история внешних пополнений и снятий неполна.",
    twrr: "Расчёт недоступен: история внешних пополнений и снятий неполна.",
    attribution: "История внешних пополнений и выводов за период неполна.",
  },
  not_computable_scope_coverage_incomplete: {
    default: "Компоненты выбранного охвата неполны.",
    performance: "Компоненты выбранного охвата неполны.",
    xirr: "Расчёт недоступен: не подтверждён состав портфеля на всём периоде.",
    twrr: "Расчёт недоступен: не подтверждён состав портфеля на всём периоде.",
    attribution: "Не подтверждён состав портфеля на всём выбранном периоде.",
  },
  not_computable_scope_cash_unclassified: {
    default: "Не подтверждена принадлежность денег.",
    performance: "Не подтверждена принадлежность денег.",
    xirr: "Расчёт недоступен: не подтверждён состав портфеля на всём периоде.",
    twrr: "Расчёт недоступен: не подтверждён состав портфеля на всём периоде.",
    attribution: "Не подтверждён состав портфеля на всём выбранном периоде.",
  },
  not_computable_scope_membership_history_missing: {
    default: "История состава счетов не подтверждена.",
    performance: "История состава счетов не подтверждена.",
    xirr: "Расчёт недоступен: не подтверждён состав портфеля на всём периоде.",
    twrr: "Расчёт недоступен: не подтверждён состав портфеля на всём периоде.",
    attribution: "Не подтверждён состав портфеля на всём выбранном периоде.",
  },
  not_computable_scope_membership_changed: {
    default: "Состав счетов менялся за интервал.",
    performance: "Состав счетов менялся за интервал.",
    xirr: "Расчёт недоступен: не подтверждён состав портфеля на всём периоде.",
    twrr: "Расчёт недоступен: не подтверждён состав портфеля на всём периоде.",
    attribution: "Не подтверждён состав портфеля на всём выбранном периоде.",
  },
  not_computable_currency_conversion_incomplete: {
    default: "Нет принятого перевода в валюту расчёта.",
    performance: "Нет принятого перевода в валюту расчёта.",
    attribution: "Не подтверждена единая валюта изменения стоимости за период.",
  },
  not_computable_transfer_identity_unresolved: {
    default: "Перевод не связан.",
    performance: "Перевод не связан.",
    attribution: "Не подтверждено внутреннее перемещение между счетами за период.",
  },
  not_computable_transfer_in_transit_unvalued: {
    default: "Нет принятой оценки денег в пути.",
    performance: "Нет принятой оценки денег в пути.",
    attribution: "Не подтверждено внутреннее перемещение между счетами за период.",
  },
  not_computable_transfer_reconciliation_incomplete: {
    default: "Перевод не сверен.",
    performance: "Перевод не сверен.",
    attribution: "Не подтверждено внутреннее перемещение между счетами за период.",
  },
  not_computable_valuation_boundary_missing: {
    default: "Нет подтверждённого наблюдения до/после операции.",
    performance: "Нет подтверждённого наблюдения до/после операции.",
    xirr: "Расчёт недоступен: нет полного набора подтверждённых оценок на границах периода.",
    twrr: "Расчёт недоступен: не подтверждены наблюдения до и после внешних операций.",
    attribution: "Не подтверждены оценки стоимости на границах выбранного периода.",
  },
  not_computable_valuation_boundary_order_unknown: {
    default: "Порядок наблюдения не подтверждён.",
    performance: "Порядок наблюдения не подтверждён.",
    xirr: "Расчёт недоступен: нет полного набора подтверждённых оценок на границах периода.",
    twrr: "Расчёт недоступен: не подтверждены наблюдения до и после внешних операций.",
    attribution: "Не подтверждены оценки стоимости на границах выбранного периода.",
  },
  boundary_observation_conflict: "Наблюдения стоимости противоречат друг другу.",
  not_computable_in_kind_boundary_coverage_unknown: {
    default: "Не проверена история неденежных перемещений.",
    performance: "Не проверена история неденежных перемещений.",
    attribution: "Данные по неденежным перемещениям за период неполны.",
  },
  not_computable_in_kind_movement_unvalued: {
    default: "Неденежное перемещение без подтверждённой стоимости.",
    performance: "Неденежное перемещение без подтверждённой стоимости.",
    attribution: "Данные по неденежным перемещениям за период неполны.",
  },
  not_computable_snapshot_date_missing: "Дата снимка не подтверждена.",
  not_computable_reporting_month_not_closed: "Отчёт ещё не закрыт.",
  not_computable_unsupported_position_valuation: {
    default: "Оценка позиции не подтверждена.",
    performance: "Оценка позиции не подтверждена.",
    xirr: "Расчёт недоступен: нет полного набора подтверждённых оценок на границах периода.",
    attribution: "Не подтверждены оценки стоимости на границах выбранного периода.",
  },
  opening_valuation_missing: {
    default: "Нет подтверждённой оценки на начальную дату.",
    performance: "Нет подтверждённой оценки на начальную дату.",
    xirr: "Расчёт недоступен: нет полного набора подтверждённых оценок на границах периода.",
    attribution: "Не подтверждены оценки стоимости на границах выбранного периода.",
  },
  closing_valuation_missing: {
    default: "Нет подтверждённой оценки на конечную дату.",
    performance: "Нет подтверждённой оценки на конечную дату.",
    xirr: "Расчёт недоступен: нет полного набора подтверждённых оценок на границах периода.",
    attribution: "Не подтверждены оценки стоимости на границах выбранного периода.",
  },
  external_flows_incomplete: {
    default: "Полнота внешних пополнений и снятий не подтверждена.",
    performance: "Полнота внешних пополнений и снятий не подтверждена.",
    xirr: "Расчёт недоступен: история внешних пополнений и снятий неполна.",
    twrr: "Расчёт недоступен: история внешних пополнений и снятий неполна.",
    attribution: "История внешних пополнений и выводов за период неполна.",
  },
  exact_eod_position_missing:
    "На эту точную дату нет сохранённой позиции. Это не доказывает нулевое владение или стоимость.",
  revision_journal_unavailable: "Нет надёжного журнала версий для этой границы.",
  native_position_authority_unavailable: "Нет принятого native-подтверждения этой позиции.",
  bond_nkd_basis_unknown: "Учёт НКД неизвестен: сопоставимость двух оценок не подтверждена.",
  bond_nkd_basis_incomparable: "Оценки по-разному учитывают НКД и несопоставимы.",
  quantity_changed_not_profit:
    "Количество изменилось. Разница стоимости позиции не является прибылью.",
  overlapping_endpoint_conflict: "Источники противоречат друг другу на этой EOD-дате.",
  zero_inventory_entitlement_unproven:
    "Нулевое владение и отсутствие оставшихся прав на выплаты не подтверждены.",
  archived_position_unavailable: "Архивная запись не подтверждает действующую EOD-оценку.",
  historical_identity_unknown:
    "Историческая рублёвая идентичность бумаги не подтверждена или привязка изменилась.",
  historical_identity_or_mapping_changed:
    "Историческая рублёвая идентичность бумаги не подтверждена или привязка изменилась.",
  ambiguous_eod_period: "Точная дата EOD или отчётный период не подтверждены.",
  exact_eod_date_mismatch: "Точная дата EOD или отчётный период не подтверждены.",
  source_eod_date_mismatch: "Точная дата EOD или отчётный период не подтверждены.",
  ambiguous_sides:
    "У цели уже несколько записей одной стороны. Пара неоднозначна; этот ввод её не исправляет.",
  group_membership_changed:
    "Состав или дата группы изменились. Нужна явная замена группы; отдельного редактора групп пока нет.",
  target_identity_unavailable:
    "Текущая идентичность цели недоступна (история участия или состав). Сначала исправь её — ввод наблюдений заблокирован.",
  target_missing: "Цель больше не существует в текущей версии данных. Перечитай данные.",
  active_account_snapshot_missing: "По части счетов нет снимка за выбранный месяц.",
  portfolio_snapshot_missing: "За выбранный месяц нет сохранённых данных портфеля.",
  future_dated_valuation: "Котировка датирована позже снимка. Стоимость на дату снимка неизвестна.",
  capital_coverage_partial: "Расчёт выполнен по известной части капитала.",
};

const ACTIONS: Partial<Record<string, ReasonActionKind>> = {
  mapping_ambiguous: "instrumentMapping",
  mapping_unavailable: "instrumentMapping",
  mapping_excluded: "instrumentMapping",
  mapping_exact_identity_required: "instrumentMapping",
  exact_t_invest_mapping_required: "instrumentMapping",
  actual_payout_review_required: "payouts",
  payout_identity_review_required: "payouts",
  saved_provider_identity_changed: "payouts",
  payout_link_stale: "payouts",
  active_account_snapshot_missing: "month",
  snapshot_date_required: "month",
};

/** A code never creates an action: the caller must supply an available local destination. */
export function reasonCopy(
  code: string | null | undefined,
  context: ReasonContext = {},
): ReasonCopy {
  const entry = code && Object.hasOwn(COPY, code) ? COPY[code] : undefined;
  if (!entry) return { message: UNAVAILABLE_REASON, action: null };
  const text =
    typeof entry === "string"
      ? entry
      : ((context.surface ? entry[context.surface] : undefined) ?? entry.default);
  const scope = [
    context.month && `Месяц: ${context.month}`,
    context.account && `Счёт: ${context.account}`,
    context.instrument && `Инструмент: ${context.instrument}`,
  ]
    .filter(Boolean)
    .join(" · ");
  const kind = code && Object.hasOwn(ACTIONS, code) ? ACTIONS[code] : undefined;
  const target = kind ? context.actions?.[kind] : undefined;
  const available =
    !context.closed &&
    target?.available &&
    target.href.startsWith("/v2/") &&
    !target.href.includes("\\");
  return {
    message: scope ? `${text} ${scope}.` : text,
    action: available && target ? { label: "Исправить", href: target.href } : null,
  };
}
