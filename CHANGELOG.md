# Changelog

Краткая история релизов Finance. Подробности выпусков доступны в заметках и
на [странице релизов GitHub](https://github.com/LTstripes/hermes-finance/releases).
Точное состояние установленной версии и UAT — только в
[CURRENT_STATUS](docs/CURRENT_STATUS.md).

## [1.55.0](docs/release-notes-1.55.0.md)

Общий результат брокерских счетов по выпискам, сверка папки за месяц и переоткрытие вкладов. В прогнозе видны сроки и полнота выплат. Два варианта экспорта для анализа раскрывают бюджет, расходы и инвестиции.

## [1.54.1](docs/release-notes-1.54.1.md)

Премии и кэшбэк за месяц можно раскрыть по выплатам. Исправлен разбор годового раздела НДФЛ и дивидендов за девять месяцев в брокерских выписках.

## [1.54.0](docs/release-notes-1.54.0.md)

Календарь запрашивает доли отдельных выплат при раскрытии. Вкладка «По счетам» загружает всю таблицу одним чтением. Уточнён разбор переводов и нулевых валютных остатков в брокерских выписках. Ускорена подготовка тестовых баз, проверки Windows разделены на две параллельные группы.

## Декабрь 2026 · 1.32.0–1.53.0

| Заметки выпуска | Основные изменения |
| --- | --- |
| [1.53.0](docs/release-notes-1.53.0.md) | Ускорение Портфеля, покупки, комиссии и годовая сверка Альфы |
| [1.52.0](docs/release-notes-1.52.0.md) | Точная TWRR для подтверждённых периодов, результат отдельных покупок |
| [1.51.0](docs/release-notes-1.51.0.md) | Частичный инвестиционный результат, покрытие расходов и возвраты |
| [1.50.0](docs/release-notes-1.50.0.md) | Сверка процентов по вкладам, изменений капитала и истории золота |
| [1.49.0](docs/release-notes-1.49.0.md) | Календарь доходности и изменение цен по классам в отчётах для анализа |
| [1.48.0](docs/release-notes-1.48.0.md) | Сортировка активов, архивные бумаги и закрытые позиции |
| [1.47.0](docs/release-notes-1.47.0.md) | Год по выпискам, история, цены и сверка купонов |
| [1.46.0](docs/release-notes-1.46.0.md) | Общий расчёт инвестиций, покрытие расходов и взносы по целям |
| [1.45.0](docs/release-notes-1.45.0.md) | Сверка выплат на дату фиксации прав и история накоплений |
| [1.44.0](docs/release-notes-1.44.0.md) | Сравнение цен облигаций и ускорение разбора выписок |
| [1.43.0](docs/release-notes-1.43.0.md) | Выбор снимка и сортировка облигаций |
| [1.42.0](docs/release-notes-1.42.0.md) | Расшифровка движения денег и комиссий в отчётах для анализа |
| [1.41.0](docs/release-notes-1.41.0.md) | Раздельный показ выплат и переоценки на главном экране |
| [1.40.0](docs/release-notes-1.40.0.md) | Загрузка расходов из одного PDF Сбера за несколько месяцев |
| [1.39.0](docs/release-notes-1.39.0.md) | Краткая и полная пары отчётов для анализа |
| [1.38.1](docs/release-notes-1.38.1.md) | Учёт сделки после подтверждения отдельной комиссии |
| [1.38.0](docs/release-notes-1.38.0.md) | Состав расчёта доходности и сверка вводов, выводов и переводов |
| [1.37.0](docs/release-notes-1.37.0.md) | Разбор ежемесячной выписки по дебетовой карте Сбера |
| [1.36.0](docs/release-notes-1.36.0.md) | Сравнение отчёта с расчётом по дневнику расходов |
| [1.35.0](docs/release-notes-1.35.0.md) | Обработка общей выгрузки Альфы из CSV |
| [1.34.0](docs/release-notes-1.34.0.md) | Разделение финансового отчёта и дневника для анализа |
| [1.33.0](docs/release-notes-1.33.0.md) | Сравнение брокерского счёта или ИИС с индексом полной доходности |
| [1.32.1](docs/release-notes-1.32.1.md) | Сохранение выбора при обновлении сведений о бумагах |
| [1.32.0](docs/release-notes-1.32.0.md) | Источники прироста капитала за закрытый месяц |

## [1.31.2] - 2026-12-14

- Ускорено открытие экрана месяца и уменьшено число повторных SQL-запросов в чтениях доходности без изменения финансовых результатов. Исправлены визуальная полировка брокерских выписок, приоритет ручных привязок валютных облигаций и фондов, а также запуск Test и обновление Stable в Windows. [Заметки выпуска](docs/release-notes-1.31.2.md).

## [1.31.1] - 2026-12-13

- Уплотнена загрузка брокерских выписок, улучшена компоновка вкладок и уточнено подтверждение предварительной привязки инструмента. Связанные проверки месяца запускаются локально одной командой. Для отдельных правок экрана месяца и брокерских выписок в обычных PR не запускаются проверки выпуска и восстановления. Windows smoke, продуктовые тесты и полный CI точного SHA релиза на `main` сохраняются. Версия и заметки входят в последний продуктовый PR, а полный CI обязателен для PR и точного SHA `main` перед публикацией. [Заметки выпуска](docs/release-notes-1.31.1.md).

## [1.29.5] - 2026-12-05

- Упрощён backup-first путь обновления Stable и усилены безопасные O4 проверки миграции. Для PR также добавлен узкий CI fast path только для проверенных release-notes-only изменений; полный CI для `main` остаётся обязательным. [Заметки выпуска](docs/release-notes-1.29.5.md).

## [1.29.4] - 2026-12-05

- Исправлен запуск O4 recovery readiness из чистого checkout без `.env`; обычный Start сохраняет прежнюю проверку привязки базы. [Заметки выпуска](docs/release-notes-1.29.4.md).

## [1.28.1] - 2026-12-01

- Исправлена загрузка MyBroker XML со знаком минус во втором ID незавершённой сделки; сохранена совместимость прежних ID. [Заметки выпуска](docs/release-notes-1.28.1.md).

## [1.28.0] - 2026-11-30

- Общая доходность по бумагам, золоту и вкладам с выбором состава, XIRR и TWRR. [Заметки выпуска](docs/release-notes-1.28.0.md).

## [1.27.0] - 2026-11-30

- Вкладка «Портфель» объединяет результаты по выбранным бумагам, вкладам и золоту. [Заметки выпуска](docs/release-notes-1.27.0.md).

## [1.26.1] - 2026-11-30

- Улучшена читаемость месяцев, выплат и заголовков на узком экране, исправлено закрытие подсказок, упрощены настройки, история копий и начало работы с подушкой. [Заметки выпуска](docs/release-notes-1.26.1.md).

## [1.26.0] - 2026-11-29

- Появились сравнения выплат с ценой покупки и рыночной оценкой. Исправлены расчёты на границах периода и расшифровка дивидендов. [Заметки выпуска](docs/release-notes-1.26.0.md).

## [1.25.1] - 2026-11-29

- Исправлены историческая оценка капитала, детализация выплат и фильтры расходов. [Заметки выпуска](docs/release-notes-1.25.1.md).

## [1.25.0] - 2026-11-29

- Динамика трат по категориям, сравнение дивидендов, ясные подписи ИИС, повторная проверка импорта и TWRR в финансовом JSON. [Заметки выпуска](docs/release-notes-1.25.0.md).

## [1.24.1] - 2026-11-22

- Обновлены экраны расходов, карточка покупки, подушка, график дохода, сверка выплат и формы в редакторе месяца. [Заметки 1.24.1](docs/release-notes-1.24.1.md).

## [1.24.0] - 2026-11-22

- Добавлены заполнение депозитов из CSV Альфы с подтверждением по счёту и сверка выплат по PDF. [Заметки 1.24.0](docs/release-notes-1.24.0.md).

## [1.23.1] - 2026-11-22

- Исправлено сохранение выбранного счёта и периода в доходности облигаций. Добавлена предварительная проверка среды запуска Stable. [Заметки 1.23.1](docs/release-notes-1.23.1.md).

## [1.23.0] - 2026-11-21

- Добавлены единая лента операций, заметки и параметры повторов в карточке покупки, а также отчёт о подушке безопасности. [Заметки 1.23.0](docs/release-notes-1.23.0.md).

## [1.22.0] - 2026-11-19

- Добавлен дневник трат с импортом CSV Альфы и ручного Markdown, категориями, правилами и аналитикой по месяцам. [Заметки 1.22.0](docs/release-notes-1.22.0.md).

## [1.21.0] - 2026-11-16

- Добавлен раздел «Весь доход». Налог на зарплату виден в обзоре и отчёте месяца. [Заметки 1.21.0](docs/release-notes-1.21.0.md).

## [1.20.0] - 2026-11-15

- План цели показывает необходимый взнос даже при пустом поле взноса. Исправлен фокус при вводе сумм долга и недвижимости. [Заметки 1.20.0](docs/release-notes-1.20.0.md).

## [1.19.0] - 2026-11-15

- Добавлены план достижения капитальной цели и оценка капитала для цели пассивного дохода. [Заметки 1.19.0](docs/release-notes-1.19.0.md).

## [1.18.0] - 2026-11-14

- Добавлена годовая доходность (XIRR) брокерских счетов и ИИС с первой операции. [Заметки 1.18.0](docs/release-notes-1.18.0.md).

## [1.17.1] - 2026-11-14

- В обзоре доходности снова видны короткие названия бумаг. [Заметки 1.17.1](docs/release-notes-1.17.1.md).

## [1.17.0] - 2026-11-14

- Приложение в интерфейсе называется Finance (#1197, этап #1196). Ускорено открытие доходности и месяца, результат по бумагам разделён на зафиксированный и «в цене». [Заметки 1.17.0](docs/release-notes-1.17.0.md).

## [1.16.0] - 2026-11-13

- Ускорено чтение доходности. Позиции одной бумаги сведены в общую строку с разбивкой по счетам, обновлены формы месяца и другие экраны. [Заметки 1.16.0](docs/release-notes-1.16.0.md).

## [1.15.0] - 2026-11-11

- В объяснении изменения капитала отдельно показана разница между оценками капитала и выписками. Обновлён обзор доходности. [Заметки 1.15.0](docs/release-notes-1.15.0.md).

## [1.14.0] - 2026-11-09

- Добавлено объяснение изменения капитала через поток месяца. Уточнено распознавание полного погашения облигаций. [Заметки 1.14.0](docs/release-notes-1.14.0.md).

## [1.13.0] - 2026-11-08

- Уточнено сопоставление выплат и погашений с выпусками. Доходность бумаги показывает простой процент на вложенное и годовой XIRR при достаточном сроке. [Заметки 1.13.0](docs/release-notes-1.13.0.md).

## [1.12.0] - 2026-11-08

- Продолжен редизайн «Ясный лист». Уточнены условия показа полного результата проданных позиций. [Заметки 1.12.0](docs/release-notes-1.12.0.md).

## [1.11.0] - 2026-11-07

- Доходность отдельной бумаги проверяется по её сделкам. В расчёте для облигаций согласован учёт НКД. [Заметки 1.11.0](docs/release-notes-1.11.0.md).

## [1.10.7] - 2026-11-07

- Уточнены проверки сделок и купонов по пересекающимся выпискам. Доступный результат отдельной бумаги сохраняется при неразобранных операциях других бумаг. [Заметки 1.10.7](docs/release-notes-1.10.7.md).

## [1.10.6] - 2026-11-06

- Обзор доходности, карточка бумаги и AI-отчёт используют общую основу расчёта. Доходность покупок показывает распределение продаж по FIFO. [Заметки 1.10.6](docs/release-notes-1.10.6.md).

## [1.10.5] - 2026-11-05

- В карточке бумаги доступен результат за наиболее широкий подтверждённый период. Уточнена проверка пар РЕПО. [Заметки 1.10.5](docs/release-notes-1.10.5.md).

## [1.10.4] - 2026-11-04

- Fix redemption principal/quantity/date, overlapping payout components and
  agreeing evidence links; preserve independent components when totals are incomplete.
- Scope new custody confirmations to immutable originals and retain strict,
  faster compatibility checks for existing proofs without automatic writes.
- Retain verified T-Invest TLS, sanitized diagnostics and instrument-card speed/layout fixes.
- [Release notes 1.10.4](docs/release-notes-1.10.4.md).

## [1.10.3] - 2026-11-04

- Ускорено открытие капитала. Подтверждённый денежный подарок учитывается как внешний приток. [Заметки 1.10.3](docs/release-notes-1.10.3.md).

## [1.10.2] - 2026-11-03

- Ускорено чтение объяснения капитала и сохранённого прогноза выплат. В строке бумаги видны результаты по счетам. [Заметки 1.10.2](docs/release-notes-1.10.2.md).

## [1.10.1] - 2026-11-03

- Убран старый мастер закрытия месяца. Добавлены сводка проверки рублёвых источников и экран доходности инструментов. [Заметки 1.10.1](docs/release-notes-1.10.1.md).

## [1.10.0] - 2026-11-03

- Упрощён приём брокерских выписок и объединены страницы доходности. В закрытии месяца часть блокировок заменена предупреждениями. [Заметки 1.10.0](docs/release-notes-1.10.0.md).

## [1.9.4] - 2026-11-01

- Исправлен показ сохранённых подтверждений облигаций из брокерских выписок. [Заметки 1.9.4](docs/release-notes-1.9.4.md).

## [1.9.3] - 2026-11-01

- Ускорено открытие месяца и выплат за счёт переиспользования проверок выписок в рамках одного чтения. [Заметки 1.9.3](docs/release-notes-1.9.3.md).

## [1.9.2] - 2026-11-01

- Добавлены подтверждения сделок, НКД, комиссий и брокерских бонусов для уже сохранённых выписок. [Заметки 1.9.2](docs/release-notes-1.9.2.md).

## [1.9.0] - 2026-10-31

- Добавлены компактный обзор доходности и отдельные страницы бумаг. В настройках сгруппированы действия с данными, источниками и экспортом. [Заметки 1.9.0](docs/release-notes-1.9.0.md).

## [1.8.1] - 2026-10-30

- Exact distinct-root XIRR certification supports repeated sign changes and
  certified rational tangencies, retaining ambiguity and numerical-limit guards.
- Source-return boundaries distinguish explicit zero from missing quantity;
  malformed PDF identity scope, independent metric coverage, actual income
  presentation and source-proved event identity survive proof Reload.
- [Release notes 1.8.1](docs/release-notes-1.8.1.md) describe backup-first update
  and fresh explicit proof replacement, without financial reimport or Close.

## [1.8.0] - 2026-10-30

- #987-#991: dated personal instrument detail, native bond BUY accrued-interest
  handling and source-backed issue attribution, retaining ambiguity/UNKNOWN guards.
- [#992](https://github.com/LTstripes/hermes-finance/pull/992): one Alfa investment
  PDF corroborates existing XML payouts; explicit source-only evidence Save and
  ordinary RUB/period-rate readers survive retry and Reload without duplicate cash.
- Schema `0067_investment_report_proofs` extends the existing append-only proof
  host, preserves historical financial data and requires exact current bindings.
  Historical intervals stay distinct from monthly coverage; CLOSED is unchanged.
- [Release notes 1.8.0](docs/release-notes-1.8.0.md) describe the combined scope
  and backup/migration/recovery boundaries. No implicit financial Apply/Close,
  provider action or valuation-evidence activation.

## [1.7.1] - 2026-10-29

- [#984](https://github.com/LTstripes/hermes-finance/pull/984): ordinary instrument
  API and Returns readers consume explicitly accepted, source-bound bond endpoint
  evidence. Matching reported dirty values are counted once; absent, revoked or
  stale evidence leaves UNKNOWN, and separate accrued interest remains NULL.
- Exact database/source/row/date bindings and independent financial guards remain
  required. No schema change, automatic evidence activation or financial rewrite.
- [#986](https://github.com/LTstripes/hermes-finance/pull/986): reuse verified source
  reads within a request, avoid unused Returns projections and redundant page
  reads, and show the selected period/basis with preserved NULL reasons.
  Month keeps one source-review entry and uses saved financial DRAFT positions
  for the existing explicit forecast action; source/month/revision and navigation
  guards remain intact. Source Save and financial Apply remain separate.

[Release notes 1.7.1](docs/release-notes-1.7.1.md) describe the combined Returns/Month
and bounded R2 scope and the separate update/activation procedure. Publication,
installation and acceptance remain recorded in [CURRENT_STATUS](docs/CURRENT_STATUS.md).

## [1.7.0] - 2026-10-28

- [#970](https://github.com/LTstripes/hermes-finance/pull/970): durable actual
  payout settlement, dividends and scoped Close dependencies, with schema
  `0066_actual_payout_links` and preserved historical financial facts.
- [#981](https://github.com/LTstripes/hermes-finance/pull/981): explicit T-Invest
  forecast save/refresh from eligible financial DRAFT positions, reusing existing
  receipt/revision writers and calendar GET without reviving actual payouts.
- [#977](https://github.com/LTstripes/hermes-finance/pull/977) and
  [#980](https://github.com/LTstripes/hermes-finance/pull/980): clearer Month
  source/actual/forecast presentation, guarded ISIN/date navigation and explicit
  source-period choice when no CLOSED reporting month provides a default.
- [#976](https://github.com/LTstripes/hermes-finance/pull/976) and
  [#979](https://github.com/LTstripes/hermes-finance/pull/979): native source-account
  aliases, signed partial RUB coverage and a four-category Returns basket with
  explicit period/Back/Reload behavior and honest unavailable composite results.
- [#971](https://github.com/LTstripes/hermes-finance/pull/971),
  [#972](https://github.com/LTstripes/hermes-finance/pull/972) and
  [#975](https://github.com/LTstripes/hermes-finance/pull/975): trusted exact-ISIN
  names, query/hash-preserving legacy Month redirect and included-NKD reader fix.

[Release notes 1.7.0](docs/release-notes-1.7.0.md) describe schema/update/recovery
boundaries and the deferred Owner UAT. This entry does not attest publication,
installation or financial Apply/save/Close; see [CURRENT_STATUS](docs/CURRENT_STATUS.md).

## [1.6.0] — 2026-10-25

- [#964](https://github.com/LTstripes/hermes-finance/pull/964):
  отдельная понятная «Доходность»: выбор счёта/периода, карточки ₽/%,
  график месячной истории, инструментальная детализация, топ-5 плюса/минуса;
  совместимые старые ссылки, точный выбор истории и Back/Reload.
- [#965](https://github.com/LTstripes/hermes-finance/pull/965):
  сохраняются применимые признаки несогласованных границ и причины выплат
  через ⓘ; результат всего счёта подписан как результат счёта, а не бумаги.
  Числа и финансовая методика не изменены.
- [#962](https://github.com/LTstripes/hermes-finance/pull/962):
  компактные отчётные месяцы, один рабочий Month с плитками и встроенными
  разделами, брокерский XML/исключения/количества/T-Invest preview,
  финальный строгий Close с подтверждённым GET и восстановлением ACK;
  исправлены desktop таблицы и ложное «источники проверены».

[Release notes 1.6.0](docs/release-notes-1.6.0.md): обновление представления
Month/Returns и source-only review. Финансовые контракты и schema 0065
не изменены; недоказанные периоды остаются NULL. Ограничения native DPI/zoom,
реальных финансовых действий и live provider UAT сохранены. Текущее состояние
публикации, установки и приёмки — в [CURRENT_STATUS](docs/CURRENT_STATUS.md).

## [1.5.0] — 2026-10-25

[Published v1.5.0](https://github.com/LTstripes/hermes-finance/releases/tag/v1.5.0),
exact `f963374ac0b6b6b5c156f013785c78b900004b7c`, schema 0065.
Guarded source custody-proof #957/#959 allows one independently attested
source-only confirmation to supply two supported June/July source account
months in ordinary Month/Monthly Returns after Reload, without storing
original XML or money/rates. #958 adds bounded dividend narrative recognition
without creating duplicate economic payments. Windows Owner-local rollout
was separately authorized, backed up and accepted with all historical
financial rows and nine CLOSED retained. New #962/#964/#965 screens are
outside this immutable release. See
[1.5.0 release notes](docs/release-notes-1.5.0.md).
For the release record, see [issue #940](https://github.com/LTstripes/hermes-finance/issues/940).
The original comment linked in the published notes is no longer available.

## [1.4.0] — 2026-10-24

[Published v1.4.0](https://github.com/LTstripes/hermes-finance/releases/tag/v1.4.0),
commit `b027bcd90c56c500d271a9ee963485bdfa67ea79`, schema 0064.
One-time source-only historical intake, native source account/month and
instrument evidence and corresponding provisional readers. Its detailed
changes and preserved regression notes follow.

### Added

- [#911](https://github.com/LTstripes/hermes-finance/pull/911): domain monthly return chain separating contributions from growth, with approximate Modified Dietz monthly/chained returns and XIRR; a missing boundary withholds the chained return, with per-segment handling in [#913](https://github.com/LTstripes/hermes-finance/pull/913).
- [#913](https://github.com/LTstripes/hermes-finance/pull/913), merged as `4efbd433`: read-only source monthly returns service and `GET /api/source-returns/monthly`, plus persisted provisional money classification from [#912](https://github.com/LTstripes/hermes-finance/issues/912) in migration `0060_source_money_classifications`; includes user overrides, seam/missing-endpoint flags and partial contiguous segments.
- [#915](https://github.com/LTstripes/hermes-finance/pull/915), squashed as `a9a239d8`: read-only per-instrument monthly/all-time source returns for [#914](https://github.com/LTstripes/hermes-finance/issues/914), counting NKD once where an accepted proof or unique per-row MyBroker inference resolves the basis (ambiguous rows withheld), keeping uncovered income NULL, withholding only affected months for unsupported structure, withholding identity-less trades, distinguishing missing from partial months, flagging approximations and treating `RUR` as `RUB`.
- [#917](https://github.com/LTstripes/hermes-finance/pull/917), merged as `e31848d0`: v2 «Доходность по месяцам» page with multi-file source upload over the read-only monthly and per-instrument source returns, per-file save errors that do not reject the batch, contributions vs growth, and approximate/partial/income-complete flags.

### Fixed

- [#932](https://github.com/LTstripes/hermes-finance/pull/932): real MyBroker statements — account scope from document evidence, service XML branches no longer block reads, dividend transfers default to dividend, `filename (1).xml` accepted.

### Changed

- [#918](https://github.com/LTstripes/hermes-finance/pull/918), merged as `d931f5b6`: the docs-only CI classifier accepts `docs/archive/**`, and an unknown Playwright project fails with the list of valid projects instead of an opaque error.
- [#919](https://github.com/LTstripes/hermes-finance/pull/919), merged as `889eb60a`: CI speed-up splitting release runtime safety from release safety, rebalancing backend integration/persistence lanes and caching setup without dropping coverage.

- Face-value test follow-up to [#924](https://github.com/LTstripes/hermes-finance/pull/924): the overlap conflict test now covers missing, empty and blank trade nominal against explicit `1000`, and a non-overlap test pins option A (empty nominal assumes 1000 with `face_value_assumed`, explicit `1000` uses the strict rule, invalid nominal is withheld without fallback). Tests only, synthetic data.

### Fixed

- [#929](https://github.com/LTstripes/hermes-finance/pull/929), SEC-01–SEC-06: redact route/exception and rejected-remote diagnostics, hide SQL parameters, bound uploads before multipart spooling, cap recovery/XLSX archives before member reads, strengthen privacy/artifact gates, and omit supplied values from generic validation errors.
- [#928](https://github.com/LTstripes/hermes-finance/pull/928): expand the certified unique-root XIRR bracket for short periods and isolate Decimal precision; preserve NULL income for uncovered source months and NULL flow totals without a source-backed interval. Three synthetic regressions remain deferred by the protected-file boundary.
- Follow-up to #926/#927: reject conflicting current boundary observations before XIRR amount matching; preserve grouped opening-flow and account-only evidence behavior. Recognize verbal НКД as linked purchase settlement or unknown, scope broker transfers to their actual account boundary, and refresh only assumed default classifications on a new exact re-save while preserving manual/confirmed choices.
- Resolve all six synthetic import findings (including the MEDIUM duplicate-position finding): unsupported income-like operation names, cross-account transfers, duplicate account/ISIN positions, out-of-document Money dates, unconsumed amount leaves and financial nodes outside Report. Ambiguous operands withhold dependent numbers with reasons. All 12 strict xfail cases become normal regression tests. Saved duplicate rows are checked independently of parser flags, and clean overlaps cannot silently clear the endpoint conflict. Baseline hunt results remain historical; partial-period P1–P3 behavior is unchanged.

- Astra audit HIGH fixes 1-5: boundary-flow XIRR inclusion, statement flow-coverage continuity, financial parser blockers, cash/NKD classification precedence, and negative Modified Dietz chain factors; synthetic regression coverage.

### Known limitations

- The source-return tests use synthetic data only; CI success does not establish Owner-real numerical UAT or financial authority. The #917 page is synthetic-tested UI under the same limit. Known limitation: non-dict proof claims raise `AttributeError`.


## [1.3.0] — 2026-10-16

Published [Hermes Finance v1.3.0](https://github.com/LTstripes/hermes-finance/releases/tag/v1.3.0), exact release commit `a9c88266fffe26e83688c52fc8f425b04fa14812`, annotated tag object `13e727903c18484b8ff817f0b16f71664060c1d3`, schema `0058_broker_money_ownership`. [Release #38937979090](https://github.com/LTstripes/hermes-finance/actions/runs/38937979090) and exact source push CI #38933101012 succeeded.

- Source-first MyBroker Preview → explicitly incomplete DRAFT → independent GET/reload, immutable receipts and zero-write multi-original preflight.
- Bounded reviewed Money/H2 evidence, historical endpoints/crossings/coverage and retirement; absent tax/cost/NKD remains unknown, cash/payout effects are not duplicated.
- Indicative account-period S3 and bounded RUB class-return Phase 1; real source authority and exact XIRR/TWRR remain evidence-gated. Later account WHAT-IF and durable intake are outside this published cut.
- Source/account Close guards remain: incomplete DRAFT is not bookkeeping completeness, auto-close or universal import.
- Supported synthetic compatibility from v1.1.0/v1.2.0 schema 0044 through 0045–0058, rollback and consistent backup/recovery with CLOSED/provenance preservation.
- #744/#829, broad historical financial Apply/Close and unproved #814 economics were excluded.

[Owner-local #836 release receipt](https://github.com/LTstripes/hermes-finance/issues/836#issuecomment-6222421447) records the separate backup-first Stable update, separate Start and limited continuity/API/UI/reload checks, with guarded `0044 → 0058`. This historical installation receipt is not general financial UAT acceptance. The publication-specific scope remains in [version notes](docs/release-notes-1.3.0.md); current runtime evidence belongs in CURRENT_STATUS.

## [1.2.0] — 2026-10-04

Published 2026-10-04 as GitHub Release `Hermes Finance 1.2.0`. Annotated tag object `f9311d26c1aae7295361937096844f4dde615b55` peels to exact released commit `8a0cb257da6ca6a661eb5044d0dd72dac28d90fc`; canonical CI `37206069556` and Guarded Release `37206660242` succeeded. The Owner chose ordinary Stable use over several days as the next real-history validation path instead of repeating the already-covered focused Test route before the Alfa PRO situation settles.

### Added / improved owner workflow

- delivered the accepted post-v1.1.0 six-slice UX wave: exact-month navigation/final review, collapsed future-payout groups with bulk and individual Apply, contextual provider mapping/provenance, clearer money/debt/link editing and linked-pair explanation;
- completed #667 month-list follow-up: one primary exact-month entry, clearer secondary actions and truthful latest/older report routing;
- added server-owned same-day quote Preview evidence and retained fail-closed Apply semantics rather than trusting browser-supplied prices;
- preserved explicit Preview → Apply → authoritative reread for provider and payout operations.

### Performance and financial correctness

- portfolio/account XIRR and exact TWRR Phase A remain delivered with explicit preparation/availability diagnostics and correction/invalidation guards;
- accepted data-integrity hardening keeps month/Close/evidence races atomic, coherent SQLite reads, exact coverage/provenance and unknown/unavailable distinct from zero;
- asset-class XIRR/TWRR is still not implemented: #534 accepted BLOCK ON EVIDENCE and #535/#540 remain deferred until historical class identity, class-boundary events/coverage, exact class valuations, class PRE/POST evidence and lifecycle/currency rules are funded.

### Runtime, recovery and repository maintenance

- completed the Owner filesystem migration/legacy cleanup and daily workspace janitor deployment while preserving Stable/Main/Test/Owner/Ops boundaries;
- retired the Windows Launcher GUI/package/tests/jobs from the repository; direct Prepare/Validate/Start is the supported runtime path;
- preserved backup-first immutable Stable update, Windows production smoke, recovery rehearsal and direct-operations runtime inventory protections.

### CI/test maintenance

- ordinary superseded PR runs now cancel safely without affecting canonical main/release/protected integration work;
- removed duplicate fixed-viewport executions while retaining unique visual coverage;
- deduplicated overlapping visual CI only when exact tree identity is proven;
- added fail-closed docs-only PR fast path while canonical main and release gates remain full.

### Known limitations / unchanged boundaries

- Alfa PRO build 5.26.6.594 exposes a new Trading core on port 3366 and read-only API tokens, but the public token/handshake contract is not established; current Hermes may report an unrecognized protocol. This remains #646 and is not represented as resolved by v1.2.0;
- /v1 remains intentionally available;
- class returns #535/#540 and configurable dashboard #389 remain outside this release;
- local single-user Windows-first runtime remains loopback-only at 127.0.0.1:8000, with no cloud account/auth/telemetry/trading/background provider refresh.

## [1.1.0] - 2026-10-01

- В интерфейс v2 перенесены редактор и закрытие месяца. Добавлены детализация капитала и первый этап расчёта доходности портфеля и счетов. [Заметки 1.1.0](docs/release-notes/release-notes-1.1.0.md).

## [1.0.0] — 2026-09-21

Published owner-accepted release after Stable `v0.9.0`. The annotated `v1.0.0` tag peels exactly to Owner-tested code `caf4fdad99cc02f5bc171ec3b1d726b8516ad45e`. Owner OPS03 Preview/UAT, guarded publication, the real backup-first OPS02 Stable transition `v0.9.0 -> v1.0.0`, and production Start/data continuity all passed.

### Added

- complete UI v2 owner experience: «Мои финансы», Capital, «Доход и планы», contextual Reports/history, native Monthly Close and full «Данные и приложение»;
- native Data/App catalogs/mappings, exports, safety-gated local backup/restore, settings, tax brackets and runtime diagnostics;
- protected recovery-point publisher for an explicitly attested `external_encrypted_destination_v1` filesystem destination;
- bounded verified retention for Hermes-managed recovery points (#460 / PR #473), preserving unknown/foreign/corrupt artifacts and deterministic verified-point limits;
- durable `/v1` previous-interface rollback alongside the primary v2 route.

### Changed

- `/` is now the accepted primary UI v2 entry; `/v2` remains valid and historical legacy routes/editors remain available;
- UI v2 default switch passed comparative review and exact-SHA Owner UAT before canonical integration;
- Windows launcher/runtime remains a prepared-runtime shell around the proven external OPS01/OPS02/OPS03 operations rather than a monolithic updater.

### Fixed

- restore results distinguish confirmed negative outcomes from possibly-mutated ambiguity via machine-readable `restore_outcome_ambiguous`;
- ambiguous restore UI claims neither success nor failure, refreshes shared reads and never blind-retries;
- cleanup cannot overwrite an already-classified ambiguous restore outcome.

### Release boundary

- v1 retirement remains a separate later decision;
- #461 isolated DR rehearsal, #462 legacy post-restore month-state reload and #476 real-backend G04 CI gate remain outside this release;
- local single-user loopback-only/privacy boundaries remain unchanged;
- published Stable is now `v1.0.0`; the predecessor `v0.9.0` remains immutable history.

## [0.9.0] — 2026-09-17

Published owner-accepted release after Stable `v0.8.2`. The annotated `v0.9.0`
tag peels to exact released and owner-UAT code
`c90a842ec5e85fc5ac0de4aedd5d7fd14c09ae36`. Owner OPS03 Preview/UAT, the first
real OPS02 Stable transition `v0.8.2 -> v0.9.0`, and production Start/health/data
continuity all passed.

### Included since v0.8.2

- Decision Support v1 / Scenario Lab and related deterministic owner decision surfaces;
- Performance v1: exact portfolio/account XIRR and TWRR, valuation/flow hardening, and explicit exact-zero versus unavailable semantics;
- bounded PERF04A/B/C decomposition and reconciliation evidence without unsupported instrument-level P&L attribution;
- linked asset / credit-card debt and linked-financing integrity, plus canonical AI financial-review/export hardening;
- OPS01 explicit Prepare + deterministic Start and OPS02 explicit immutable published Stable update operation;
- OPS03 exact-SHA isolated Preview/UAT preparation and CI/release-safety improvements.

### Not changed

- UI v2 remains a separate workstream and is not part of this release;
- canonical Alembic head is `0041_debt_linked_account`; release preparation added no migration or schema semantics;
- local single-user Windows-first runtime remains loopback-only at `127.0.0.1:8000`;
- no cloud, auth, telemetry, trading, provider write, automatic upload or background provider refresh;
- closed months remain immutable until explicit Reopen; unknown/unavailable evidence is not silently converted to zero;
- private Stable/Preview/runtime data, `.env`, databases, backups, exports/PDFs and credentials remained outside release publication artifacts.

## [0.8.2] — 2026-09-05

Published maintenance release after Stable `v0.8.1`. This entry documents
already integrated changes and does not add product behavior, financial
formulas, provider writes or schema changes. The launcher Stable self-update
experiment is not a proven canonical flow; it is closed `not_planned` and
tracked for redesign in #313.

### Included maintenance

- launcher owner-safe Stable release update path and restart-safe process ownership / Stop recovery (#298, #299);
- final owner-facing launcher visual/content polish (#302);
- current-state Tax/IIS Planner Lite backend and owner UI without implicit year-end projection (#142);
- Deterministic Financial Insights Engine v1 and AI Analysis Bundle integration in schema `1.2.0` (#143); the dedicated Insights UI remains deferred.

### Not changed

- canonical Alembic head remains `0036_broker_baseline_provenance`; no migration or schema semantics changed;
- local single-user Windows-first runtime remains loopback-only at `127.0.0.1:8000`;
- no cloud, auth, telemetry, trading, provider write, automatic upload or background provider refresh;
- provider/network/file actions remain explicit owner actions; closed months remain immutable until explicit Reopen; unknown/unavailable evidence is not silently converted to zero;
- #308 remains a non-blocking cosmetic follow-up;
- private Stable/Preview/runtime data, `.env`, databases, backups, exports/PDFs and credentials are outside release preparation.

## [0.8.1] — 2026-09-04

Release-prep maintenance on top of the published 0.8.0 state. This entry
documents already integrated changes and synchronizes release identity; it
does not add product behavior, financial formulas, provider writes or schema
changes.

### Changed

- launcher-owned Preview update, one-click prepare/repair/start, clearer Stable/Preview identity and owner-facing primary actions (#277–#279);
- launcher desktop layout/readability polish without safety-semantic changes (#284);
- clearer AI/export fact quality: calculated-vs-actual salary semantics, valuation freshness versus position completeness, explicit missing-history/active-account states, warning dedupe, IIS coverage and additive AI Analysis Bundle schema 1.1.0 while preserving portfolio-review package 1.0.0 (#285);
- repository-owned safe workspace cleanup that protects Stable/Preview/runtime data (#280).

### Verification infrastructure

- backend pytest parallel lanes with slow-test telemetry (#282);
- deterministic quote-freshness regression test with a pinned clock (#292).

### Not changed

- canonical Alembic head remains `0036_broker_baseline_provenance`; no migration or schema semantics changed;
- local single-user Windows-first runtime remains loopback-only at `127.0.0.1:8000`;
- no cloud, auth, telemetry, trading, provider write, automatic upload or background provider refresh;
- provider/network/file actions remain explicit owner actions; closed months remain immutable until explicit Reopen; unknown/unavailable evidence is not silently converted to zero;
- private Stable/Preview/runtime data, `.env`, databases, backups, exports/PDFs and credentials are outside release preparation.

## [0.8.0] — 2026-09-02

Published owner-workflow release. This entry records the already published `v0.8.0` identity; it does not introduce new product code, financial semantics or provider write behavior.

### Added

- Guided Monthly Close Wizard (#236 A–H): one month-scoped workflow for exact-month review, Alfa baseline/reconciliation, explicit T-Invest/provider actions, payout PDF orchestration, final review and explicit Close/Reopen;
- owner-facing month/readiness/Dashboard/Risk wording and layout polish;
- safe duplicate/inactive instrument cleanup with read-only inspection and fail-closed deletion guards;
- explicit concise/full portfolio review handoff packages in JSON and Markdown from the same backend facts, with no automatic upload/LLM call/write-back;
- Windows launcher package/install artifact verification, shortcut validation and synthetic start/stop/Git-mutation guards.

### Changed

- product/package identity synchronized to `0.8.0` across backend/frontend metadata and lock files;
- Backend CI timeout temporarily raised from 15 to 30 minutes after one hosted runner reached ~83% of the monolithic suite and hit the old limit; durable parallel-lane/slow-test work is tracked in #282;
- owner workflow keeps provider Price/UchPrice/NKD/P&L comparison-only and preserves unknown/unavailable states instead of converting them to financial zero.

### Release evidence

- release candidate: `920cca87066190a7776e8583e3d639ecfd89c5be`;
- exact-head PR CI run `33665746651`: SUCCESS;
- PR #281 merge / released main commit: `ec185deab8d3fe949e7d579e5041d23216a6d73f`;
- post-merge exact-main CI run `33668924186`: SUCCESS;
- guarded Release run `33669922698`: SUCCESS;
- published annotated tag `v0.8.0` object `2f27d9e34271843d97eed1138bd8b388630bd7a8`, peeled to `ec185deab8d3fe949e7d579e5041d23216a6d73f`.

### Owner acceptance note

Pre-release Preview UAT was intentionally not represented as passed because the current launcher cannot update an unreleased Preview checkout itself. Hands-on acceptance is performed on released Stable 0.8.0. Concrete defects become patch/follow-up work. Launcher normalization begins with #277.

### Follow-up / tech debt

- #277–#279 launcher normalization and owner update flows;
- #280 controlled cleanup of old `D:\Finance` workspaces/artifacts;
- #282 split backend pytest into parallel lanes and add slow-test telemetry.

## [0.7.0] — 2026-08-30

Published 0.7.0 for the accepted R07 tree. This entry records already integrated product work and the post-release identity; it does not change product code, financial semantics or provider write behavior.

### Added

- AI Analysis Bundle: schema-valid, explicit owner-downloadable, read-only JSON without LLM/cloud calls, persistence or formula duplication;
- Monthly Close Cockpit with server-derived blockers, advisory warnings and context;
- Cash-flow Ladder for upcoming dated treasury events, keeping redemption principal separate from passive income;
- Risk & Allocation for selected-month persisted RUB valuation, explicit allocation and payout/redemption concentration;
- Freshness & Provenance Center with persisted clocks and reason codes;
- Reconciliation Center with normalized row states and compatibility diagnostics;
- current-state Tax/IIS Planner v1;
- deterministic Insights backend v1 over persisted evidence, without claiming full UI or AI Analysis Bundle integration;
- XIRR and exact TWRR contracts with persisted evidence and fail-closed unavailable states;
- guarded Windows Stable/Preview launcher owner Start/Stop controls, without Git branch/state mutation;
- persistent owner-confirmed Alfa account/instrument mapping registry and owner-approved baseline quantity apply with provenance;
- row-scoped selective apply: unrelated unresolved/conflicting rows do not block a safe selected subset, while selected unsafe/stale rows fail closed;
- UI/visual-audit polish and semantic test-taxonomy/verification work.

### Changed

- product/package identity is synchronized to `0.7.0` in backend/frontend metadata, generated lock metadata, health/release expectations and Windows smoke expectations;
- backend CI timeout is 15 minutes;
- provider Price/UchPrice/NKD/P&L remain comparison-only and never silently overwrite Hermes;
- canonical Alembic head for the accepted tree is `0036_broker_baseline_provenance`.

### Release evidence

- published stable identity: `v0.7.0` @ exact released main SHA `06dc3ba3f4a8a8d150eca1879949a6984e1ac6b7`;
- exact-main CI #425 (run `33325251688`) completed successfully; published 2026-08-30;
- owner Stable promotion for 0.7.0: `PASS`, 2026-08-30;
- owner UAT for issue #201 is recorded as `PASS` on 2026-08-30;
- final accepted selective-apply integration is merge `d51427989bbe7a195668208318d1eaa2316da6f1`;
- launcher owner-controls integration is baseline commit `72dabb27ffeac3ba59b90ba7aad67e40ac61b79f`.

### Not changed

- no cloud, auth, telemetry, trading or provider write path;
- no Preview → Stable data copy and no private account IDs, balances, tokens, databases or UAT payloads in the repository;
- XIRR/TWRR never infer missing historical membership, valuation boundaries, cash-flow order or roots; ambiguous or incomplete evidence remains unavailable;
- local runtime remains Windows-first and loopback-only at `127.0.0.1:8000`.

### Deferred

- #141 Scenario Lab;
- #142 projection expansion beyond current-state Tax/IIS v1;
- #143 Insights UI and AI Analysis Bundle integration beyond deterministic backend v1;
- #203 Phase 2B test rehome/dedupe;
- #202 residual workspace/ACL cleanup;
- #229 owner workflow/Alfa UX consolidation.

## [0.6.3] — 2026-08-25

Maintenance on top of 0.6.2: dashboard information architecture and payout readability, approximate deposit-interest forecast completeness, and explicit T-Invest batch refresh with clearer payout-calendar UX. No new product line, provider write or trading semantics.

### Added

- dashboard cards now distinguish passive-income fact, forecast/goal and mandatory-expense coverage;
- selected-month deposit snapshots contribute an explicitly approximate annualised monthly forecast component; manual expected interest remains additive;
- explicit owner-triggered `Проверить все позиции T-Invest` and `Проверить изменённые` preview actions;
- clearer payout-calendar month disclosure and instrument/company-first payout rows with account secondary, source/provenance and redemption-as-capital context.

### Changed

- actual mandatory-expense coverage remains a backend/domain Decimal calculation distinct from forecast coverage;
- mortgage context is visible without the old hidden extra-metric interaction;
- `Ручные ожидаемые выплаты` is clearly manual-only/additive and follows the merged calendar in DOM order;
- single-position preview and explicit Apply/re-fetch/stale-preview guards remain available.

### Not changed

- deposit forecast is an approximation from the selected month snapshot; maturity and rate changes are not modeled;
- T-Invest refresh is explicit and owner-triggered; quantity changes do not start background provider/network refresh;
- batch preview does not imply cross-position atomic Apply;
- statement retract/edit/delete semantics, provider counting semantics, CLOSED guards and provider/privacy boundaries remain unchanged;
- no cloud, auth, telemetry, trading or provider write operations were added;
- no new Alembic revision; canonical head remains `0029_statement_event_retract`;
- local runtime remains loopback-only (`127.0.0.1:8000`).

## [0.6.2] — 2026-08-25

Maintenance on top of 0.6.1: auditable retract for wrongly applied Alfa statement payouts, plus month-editor / statement-review layout polish. No new product line, provider or trading semantics.

### Added

- safe undo/retract for wrongly applied Alfa statement payouts:
  - auditable `active | retracted` statement-event lifecycle;
  - `retract` append-only revision;
  - statement-created payout retract removes its financial effect while retaining audit evidence;
  - linked-existing retract only detaches statement provenance and preserves the original manual flow;
  - the same statement can be re-imported after retract with a corrected mapping;
  - CLOSED/missing month fail closed;
  - explicit owner UI `Отменить импорт` / `Отвязать выписку`.

### Changed

#### Month editor and statement review

- unnecessary desktop horizontal overflow removed in targeted month tables (deposits, positions, debts, property);
- position inline-edit uses a dedicated readable layout instead of wrapping Save/Cancel in the action column;
- Alfa prepared-import review is denser: identity, account, event/date, class badge and concise decision text;
- simple new rows use a short decision label instead of a long repeated sentence;
- actual-payout green accent no longer crosses the date text.

### Not changed

- no OCR;
- no persistent raw Alfa/provider payload;
- no persistent Alfa account mapping;
- Apply remains explicit and selected-row only;
- duplicate/idempotency guards remain;
- CLOSED and missing-month operations still fail closed;
- generic investment-flow delete must not silently destroy statement provenance;
- retract is statement-specific and auditable;
- no provider or trading semantic change;
- no new Alembic revision in this prep task; canonical head remains `0029_statement_event_retract` (already on main from M06-04);
- local runtime remains loopback-only (`127.0.0.1:8000`).

## [0.6.1] — 2026-08-25

Maintenance UX on top of 0.6.0. No schema, provider or persistence change.

### Changed

#### Month editor

- deposit and table actions moved into the shared three-dot overflow menu;
- missing Edit actions added for manual investment flows, expenses, savings, debts and property/mortgage using the existing PATCH contracts;
- position valuation provenance moved into a compact HelpTip/details control;
- spacing tightened in dense month tables.

#### Quotes and Alfa statement review

- quote preview hierarchy made readable: proposed price and quote date grouped; secondary provenance and long guidance moved behind accessible detail;
- transient Alfa PDF mappings retained while the import panel remains mounted, with an explicit reset; no persistent Alfa provider mapping;
- an explicit owner action can save a statement ISIN into canonical `Instrument.isin` only when safe; a conflicting non-empty ISIN is never silently overwritten; T-Invest mapping remains separate;
- prepared Alfa statement rows show human-readable account, instrument, event, date, gross, tax, net and classification;
- candidate reconciliation shows meaningful evidence instead of only row IDs;
- safe `select all ready` and clear-selection controls.

### Not changed

- no OCR;
- no persistent raw Alfa/provider payload;
- no persistent Alfa account mapping;
- Apply remains explicit and selected-row only;
- duplicate/idempotency guards remain;
- CLOSED and missing-month operations still fail closed;
- no provider or trading semantic change;
- no Alembic migration;
- local runtime remains loopback-only (`127.0.0.1:8000`).

## [0.6.0] — 2026-08-25

Owner-triggered Alfa PRO current snapshot review/apply and a narrow Alfa depository income-payment PDF import.

### Added

- explicit owner-triggered Alfa PRO current-state snapshot: local loopback only, transient account/instrument mapping, preview, then selected apply;
- provider Price / UchPrice / NKD / P&L remain evidence for comparison, not silent authoritative writes;
- Inspect → transient mapping → Prepare → explicit selected Apply for the accepted Alfa depository income-payment PDF family (`Отчет о произведенных выплатах доходов по ценным бумагам`);
- text-layer PDF parse only (no OCR); exact-same PDF is idempotent / duplicate-protected;
- manual matching cash-flow candidates require an explicit `create_separate` or `link_existing` decision;
- additive statement provenance tables; CLOSED and missing-month operations fail atomically and never auto-reopen.

### Changed

- Alfa snapshot and statement network/file work happen only after an explicit owner action; startup, dashboard and month reads stay local;
- no persistent Alfa provider account/instrument mapping is stored;
- no automatic creation of account, instrument or reporting month from provider or report data.

### Not changed

- T-Invest quotes and payout calendar remain owner-triggered and read-only;
- local runtime remains loopback-only (`127.0.0.1:8000`); no auth, cloud, VPS, telemetry, background provider refresh, browser → Alfa WebSocket, or trading/order/signing APIs;
- this is not generic brokerage or bank transaction import.

## [0.5.0] — 2026-08-18

Owner-controlled future investment payout calendar on top of locally stored Hermes positions.

### Added

- explicit Fetch → Normalize → Preview → owner selection → Apply workflow for T-Invest coupons, dividends and redemptions;
- provider-neutral payout domain, deterministic T-Invest payout adapter and additive applied-payout / revision / reconciliation persistence;
- merged 12-month payout calendar that keeps manual expected flows first-class and records append-only provider provenance;
- dedicated payout preview/apply UI and Month → Payments calendar that distinguishes manual vs provider rows;
- countable applied provider coupons feed the existing C04 forecast through the merged read model.

### Changed

- payout fetch remains read-only and happens only after an explicit owner action; startup, dashboard and month reads stay local;
- successful apply freezes quantity/total from the local `PositionSnapshot` and never edits manual expected-flow rows;
- unresolved plausible duplicates stay manual-only until the owner chooses `keep_both`, `count_manual` or `count_provider`.

### Fixed

- T-Invest mapping discovery now shows name, ticker, class code, venue and API-trade availability so the owner can choose among several valid candidates;
- a long mapping dialog stays inside the viewport and scrolls without moving the Accounts page behind it;
- payout preview without an accepted T-Invest mapping explains that a saved source is required instead of a generic validation phrase.

### Not changed

- provider dividends stay calendar-visible and do not replace or supplement C04's historical dividend component;
- principal redemption remains future cash flow and is never passive income;
- reaching an expected event date does not create a realized investment cash flow;
- local runtime remains loopback-only (`127.0.0.1:8000`); no auth, cloud, VPS, telemetry or trading workflow.

### Release status

- Released 2026-08-18 as `v0.5.0`.
- GitHub Release `0.5.0` published as Latest.
- Exact released commit: `7a032eb8c61c675f3a779f9afda59d47e9c8dc81`.
- Final exact-main CI `32140936658` passed.
- Owner live T-Invest smoke passed.

## [0.4.0] — 2026-08-16

Owner-triggered T-Invest market quotes with preview, selective apply and append-only provenance.

### Added

- provider-neutral market identity (`provider` + `provider_instrument_id` + optional `provider_venue_id`);
- T-Invest read-only production market-data path: instrument mapping, quote preview and selective apply;
- explicit owner-triggered quote preview with no startup or background refresh;
- selective explicit apply, atomic selected-set semantics and a `preview_changed` guard;
- append-only immutable snapshot-scoped quote provenance that survives later manual or mapping edits;
- sanitized provider-failure and manual-fallback UX for editable months.

### Changed

- production runtime remains loopback-only (`127.0.0.1`); external market network happens only after an explicit owner action;
- T-Invest is the only production quote source for 0.4; MOEX ISS stays a reference adapter and is not a silent fallback.

### Release status

- Tagged as `v0.4.0` @ `5a29afb9870304faffb9c5911d4c23bcb2563349`.
- The Git tag is the verified immutable identity of 0.4.0.
- `r04` is a closed historical development lineage.
- After publication, canonical `main` may advance; it need not equal `v0.4.0`.

## [0.3.0] — 2026-08-13

Release candidate focused on the completed 0.3 product pass and safe local delivery.

### Added

- persisted passive-income history boundary with migration-safe defaults and shared backend eligibility semantics;
- capital composition analytics history and the completed Dashboard, Analytics, Goals, Accounts, Settings, and month-workspace UI pass;
- canonical Windows production launcher checks for frontend build, migrations, readiness, and localhost-only serving.

### Changed

- user-facing copy and state presentation now use product language across the main application flows;
- responsive and accessible action presentation was tightened without changing financial formulas or persisted financial contracts.

### Release status

- This is a release candidate. No tag or GitHub release is created by R03-15.

## [0.2.0] — 2026-08-11

Первый post-MVP релиз, сфокусированный на финансовых инвариантах, локальной надёжности, полноценных пользовательских разделах и owner-led smoke/backfill.

### Добавлено

- annual opening YTD gross context для корректного прогрессивного НДФЛ при неполной истории календарного года;
- fail-closed ошибка `salary_tax_history_incomplete` и нормативная семантика `closed`/`draft`/`reopen` для известности прошлых месяцев;
- Goals API/UI, единый source of truth основной цели и backend-derived status/progress/forecast;
- Accounts & Instruments и Settings как полноценные UI-разделы вместо staged placeholders;
- безопасное администрирование налоговой шкалы целиком на календарный год с блокировкой ретроактивной правки года, содержащего закрытые месяцы;
- отображение backend-derived текущей ставки НДФЛ и нескольких ставок при пересечении порога одной выплатой;
- Windows production smoke в CI;
- localhost Host/Origin protection для state-changing запросов;
- process-local DB maintenance guard для backup/restore;
- явная verification policy для targeted/full-suite проверок;
- полная локализация основных user-facing error/reason/domain labels;
- единое user-facing форматирование количества позиций и backend validation: акции — положительное целое количество, дробность сохраняется для типов, где она допустима.

### Изменено

- frontend exact-money boundary больше не использует JS `Number` для финансовой арифметики; деньги остаются exact decimal/minor-unit до presentation boundary;
- SQLite locking contract зафиксирован на rollback journal + эффективном `busy_timeout=5000 ms`; WAL не включён без воспроизводимой необходимости, чтобы не усложнять локальный Windows backup/restore;
- cash-flow contract явно учитывает `include_in_cash_flow` и исключает double count active/passive income;
- optional instrument в новой фактической инвестиционной выплате теперь по умолчанию пуст и сбрасывается после сохранения;
- прогресс основной passive-income цели теперь использует rolling average фактического net passive income по закрытым месяцам, а не C04 forecast monthly total; forecast остаётся отдельной прогнозной метрикой;
- пользовательская документация и runtime/package metadata синхронизированы с 0.2.0.

### Исправлено по owner smoke

- неполная YTD-история НДФЛ больше не блокирует открытие и заполнение исторического draft-месяца: недоступной остаётся только расчётная налоговая часть;
- заполненный draft-месяц можно штатно удалить вместе с принадлежащими ему месячными строками в одной транзакции, сохраняя DB-level `ON DELETE RESTRICT` как общий safety guard;
- диагностированный `0 ₽` dividend component не оказался потерей данных: owner подтвердил, что выплата была заведена как `coupon`; отдельный последующий smoke выявил уже продуктовую семантику Goal — фактические купоны/проценты не должны исчезать из `Текущего значения` только из-за пустого expected-calendar, что исправлено R02-27.

### Известные ограничения

- приложение остаётся single-user/local-only: auth, cloud, VPS и HTTPS-контур не входят в 0.2.0;
- автоматические MOEX-котировки не загружаются;
- календарь ожидаемых выплат в 0.2.0 заполняется вручную через `expected_cash_flows`; автоматическая генерация по позициям/MOEX отложена до отдельного контракта источника и refresh semantics;
- PDF-импорт Альфа-Инвестиций не входит в обычный пользовательский workflow;
- точная доходность с датированными внешними потоками (например Modified Dietz) остаётся будущей задачей;
- приложение не является бухгалтерской, налоговой или торговой системой;
- private seed, база, exports и backups должны оставаться локальными и не попадать в Git.

## [0.1.0] — 2026-08-09

Первый локальный MVP для ежемесячного контроля личных финансов.

### Добавлено

- локальный FastAPI + React/Vite application на SQLite;
- production local build с единым PowerShell launcher на `127.0.0.1:8000`;
- месячные snapshots, draft/closed lifecycle и clone следующего месяца;
- зарплата, прогрессивный НДФЛ, премии и дополнительные доходы;
- депозиты, cash balances, брокерские позиции и backend-расчёт market value;
- фактические и ожидаемые investment cash flows;
- расходы, savings allocations, долги, недвижимость и ипотека;
- IIS profile, contributions и информационные tax benefits;
- comments и month closeout;
- dashboard KPI, capital/passive-income charts и asset allocation;
- инвестиционный результат по счетам и инструментальным классам;
- Markdown и JSON export с безопасными именами файлов;
- SQLite online backup, список backup и защищённый restore с pre-restore backup;
- локальный private seed loader без вывода полных внешних кодов;
- backend API, frontend component tests и Playwright smoke coverage;
- privacy guard для tracked paths/content и пользовательская документация запуска.

### Известные ограничения

- MVP рассчитан на одного пользователя на локальном Windows-компьютере; авторизации, облачного режима, VPS и HTTPS нет;
- котировки MOEX не обновляются автоматически, цены вводятся вручную;
- импорт PDF Альфа-Инвестиций не входит в обычный пользовательский workflow;
- страницы «Цели», «Настройки» и справочник «Счета и инструменты» в основном frontend navigation пока содержат staged placeholders;
- приложение не является бухгалтерской, налоговой или торговой системой;
- private seed, база, exports и backups должны оставаться локальными и не попадать в Git.

[0.2.0]: https://github.com/LTstripes/hermes-finance/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/LTstripes/hermes-finance/releases/tag/v0.1.0
