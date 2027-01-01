# Product and user journeys

Current normative handbook. Historical evidence and section-by-section provenance are in the [migration map](archive/2026-10-18/MIGRATION_MAP.md); it is not required reading for ordinary work. Current delivery/installation/task state is owned by [CURRENT_STATUS](CURRENT_STATUS.md).

[1. Purpose and product boundaries](#p1) | [2. Monthly workflows](#p2) | [3. Screens and honest interpretation](#p3) | [4. Supported source families](#p4) | [5. Goals, scenarios and exports](#p5) | [6. Desktop UX](#p6)

### Find a rule by task

Read the relevant product subsection and its linked financial contract; do not reread all P for a localized change.

- **Month, statement import, Close/Reopen** — [Monthly path](#p2-statement-led-target) · [Manual month lifecycle](#p2-master_spec-931) · [C3 Close](ARCHITECTURE_AND_CONTRACTS.md#c3-user-close-warnings).
- **Expenses, reserve and recurring payments** — [Diary](#p2-spending-diary) · [Reserve](#p2-spending-reserve).
- **Capital, income, historical scope** — [Home/Capital](#p3-ui_v2_analytics_reconciliation-86-home-and-capital) · [Income](#p3-ui_v2_analytics_reconciliation-86-income).
- **Returns, account and instrument detail** — [Returns workspace](#returns-workspace) · [Period and scope](#p3-performance_ui_v2_contract-34-4-период-и-состав).
- **Sources, goals, exports** — [Source families](#p4) · [Goals/scenarios/exports](#p5).
- **Visual change, actions or layout** — [Formatting/states](#p6-master_spec-1152) · [Action hierarchy and disclosure](#p6-030-55) · [Density](#p6-030-owner-review-2026-08-12-24).

<a id="p1"></a>
## 1. Purpose and product boundaries

Finance is a local single-user Windows application for monthly personal finance, portfolio evidence, actual income, planning and review. The normal endpoint is `127.0.0.1:8000`; the owner-facing UI is Russian. It supports desktop/laptop browser use, keyboard navigation and browser zoom. Public hosting, multi-user authentication, telemetry, trading and autonomous investment actions require a separate product decision.

The five books are the complete current handbook: product here; [financial/data contracts](ARCHITECTURE_AND_CONTRACTS.md); [development and integration](DEVELOPMENT.md); [runtime, releases and recovery](OWNER_RUNTIME_OPERATIONS.md); and [current evidence, limitations and next actions](CURRENT_STATUS.md). ADRs explain decisions, release notes describe their version, and the archive preserves provenance. Their historical next-task lists are not standing instructions.

Reporting month and snapshot date are separate identities. A month may contain a later observation date; the UI must show both. CLOSED financial facts remain immutable until explicit Reopen. Money and rates use exact backend arithmetic; frontend display is never financial authority. C2 owns definitions and formulas; no display may silently fill absent observations with zero.

<a id="p2"></a>
## 2. Monthly workflows

<a id="p2-spending-reserve"></a>
### Подушка в разделе расходов (#1235)

В карточке месяца видны сумма резерва на дату остатков и срок покрытия по
средним обязательным расходам. Для сохранённой цели показаны сумма и конечная
дата. Шкала доступна при положительной цели и известном резерве. До настройки
карточка ведёт к выбору источников и цели. Нажатие на срок или «Быстрый расчёт»
открывает состав резерва и обязательных расходов, включая способ оценки каждой
категории. Пробный срок от 1 до 12 месяцев показывает ориентир
по среднему обязательному бюджету. Проба не сохраняется и не меняет календарь
платежей. Если бюджет неизвестен или равен нулю, срок оценить нельзя.

Кнопка «Настроить подушку» раскрывает форму. В ней владелец выбирает доступные
рублёвые остатки последнего закрытого отчёта, целиком или частично, и задаёт
период цели. В отчёте видны дата остатков, сумма резерва, нормальный
обязательный бюджет, месяцы покрытия и календарная потребность. Для цели с
положительной суммой и известным резервом видна шкала прогресса. Когда разница
известна, рядом показано, сколько осталось накопить или какой запас получился.
Целевые деньги на продление входят в выбранный остаток один раз. Загрузка
расходов и настройка подушки независимы от закрытия.

<a id="p2-spending-diary"></a>
### Расходы и единая лента операций (#1227, #1233)

В «Расходах» две вкладки, «Месяц» и «Разбор». Загрузка выписки открывается
из заголовка с выбранным календарным месяцем. В начале месяца видны факт,
регулярные расходы с отметкой о неполной разметке и обязательные с долей.
Регулярные включают повторяющиеся платежи и подписки вне событий. Обязательность
задаётся отдельно, поэтому группы могут пересекаться.

Для сравнения факта используются до трёх полных прошлых месяцев. Под графиком
по месяцам одна строка показывает период, изменение итога к среднему и до двух
наибольших по модулю изменений категорий со знаком в рублях. Возвраты уменьшают
расходы в месяце получения. Учитываются и категории, расходы по которым исчезли.
Для всех изменений в строке используется тот же период и состав счетов, что для
линии среднего. При несопоставимых данных объяснение и отклонения скрыты.
Если среднее после округления до копеек равно нулю, изменение доступно в рублях.
В этом случае в «Расходах» и «Обзоре» видно, что для процента нет базы.
В подробностях видны состав выборки и ограничения.

Строка с процентом разбора по сумме, остатком
и числом операций открывает «Не разобрано» или весь список, если всё
разобрано. При неполном охвате прогресс относится только к известным операциям.

В «Разборе» сверяются расходы дневника и отчёта. Возвраты уменьшают расходы
в месяце получения. У прогресса раскрывается пояснение, почему сумма для
разбора может отличаться от расходов. Для процента и остатка связанный
возврат за покупку того же месяца уменьшает сумму покупки. Возврат без связи
или за другой месяц учитывается отдельно без знака минус. При нулевой базе
процент не показывается. Счётчик включает все неразобранные операции, даже
при полном возврате.

Прогресс показан за весь месяц. Поиск и дополнительные фильтры уточняют
список и суммы на кнопках. «Не разобрано» показывает сумму к разбору и
число операций в выборке. Если расходы по этим строкам отличаются, в списке
видны обе суммы. В «Крупные и неразобранные» также попадают крупные покупки
и отклонения от обычной суммы. Видно число уже разобранных операций.
Покупка с указанным событием считается разобранной даже без регулярности.

График переключается между месяцами и днями. Из категории открываются
история, покупки и разбор этой категории. Отклонение можно смотреть в рублях
или процентах. Из трёх крупнейших покупок открываются их карточки. Ссылка
«Все операции» раскрывает полную ленту. Ссылки на источник и тип расходов
открывают её с нужным фильтром. В статусе источников раскрываются банки,
счета и даты выписок.

В разделе «Категории» выбор типа расходов меняет состав операций, суммы категорий и итог. Если в одной категории есть обязательные и комфортные покупки, каждый фильтр показывает свою часть. На графике истории возвраты могут опустить расходы ниже нуля.

График категорий сравнивает выбранные категории по месяцам в рублях и учитывает фильтр источника. Таблица под графиком показывает точные суммы, пропуски и частичные периоды. Если после применения файла пропал ответ, кнопка «Проверить сохранение ещё раз» повторяет чтение результата загрузки.

В карточке покупки из выписки, Markdown или записи отчёта доступны заметка, индивидуальная обязательность для бюджета и параметры будущего повтора. Первоначальная обязательность берётся из категории или записи отчёта; личный выбор имеет приоритет в планировании. Годовой платёж отражается в фактических расходах один раз. Средний месячный ориентир для продления равен ожидаемой сумме, делённой на интервал в месяцах. Отключение повтора сохраняет факт и заметку. Последующую покупку можно вручную отметить как оплату по существующему графику или самостоятельную трату относительно него. Решение можно отменить. Обе покупки остаются в фактическом отчёте, а подтверждённая оплата графика исключается из среднего по категории. При неоднозначном импорте пометка видна в «Пометки без покупки» и может быть явно привязана к покупке того же месяца.

Владелец загружает за календарный месяц CSV Альфа-Банка, исходную PDF-выписку
Сбера по рублёвому платёжному счёту и ручной Markdown в любом сочетании.
Выписки загружаются по одной, с отдельной проверкой и применением каждой.
К выписке можно добавить ручной файл. Дневник доступен и для CLOSED без Reopen.
Сама загрузка не меняет записи и итоги отчёта. В «Месяц → Итоги» владелец
может оставить ручной расчёт или принять сверенный дневник в черновик.
До выбора показаны доходы, обе суммы расходов, накопления и свободный остаток.
Уникальные траты из выписки и ручных записей дополняются фактическими платежами
по подтверждённым связям. Разница с округлённой записью видна рядом. В ленте
есть сумма всех частей платежа и основание связи. Шаблоны без подтверждения
и планы в дневник не входят. В случае неполной выписки можно принять известную
часть. При открытых вопросах или платежах в обработке доступны разбор и
обычное ручное закрытие. Нулевая сумма после загрузки отличается от пропуска.

После принятия выбранные суммы участвуют в бюджете и отчёте. Чтобы изменить
ручные записи, в черновике можно вернуть ручной расчёт. Новая загрузка не
меняет уже принятые расходы. При расхождении в итогах видна новая сумма,
а в черновике доступно повторное принятие. Закрытый отчёт сохраняет
исходную версию до явного открытия.
Из раздела «Расходы и план» отчёта можно перейти в ленту за его календарный месяц.
В закрытии за доступный для загрузки месяц основные действия открывают ленту и импорт
выписки или ручного Markdown. Записи самого отчёта и план по категориям раскрываются отдельно;
накопления доступны в своём блоке. Копии покупок в отчёте при импорте не создаются.
После сводки видны динамика и категории, затем крупнейшие покупки и график по дням.
Лента операций с фильтрами завершает экран. Ссылка из отчёта ведёт сразу к ней. До загрузки файлов
видны отдельные записи из отчёта и действия загрузки.
Раздел «Расходы» открывает последний загруженный месяц, а до первой загрузки —
предыдущий календарный месяц. Месяц, выбранная категория, тип и источник
задаются в адресе. Рабочий отчётный месяц в боковой панели не меняет выбор.

Экран показывает итог, источники, сравнение с прошлыми полными месяцами,
историю по типам трат, категории, крупнейшие покупки, накопительные траты
по дням и операции. К графику месяцев есть таблица. Незагруженный месяц
показывается без итога. Расходы из отчёта такого месяца видны отдельно как
известная часть. Линия по дням не включает расходы без даты и записи месяца,
их суммы указаны рядом. Тип новой категории — «Прочие».

У суммы расходов и в истории видны источники учтённых строк. Среднее подписано
фактическими месяцами. Разница в составе счетов, наличии ручного файла или
записей отчёта видна рядом. При наличии данных можно отдельно сравнить весь
итог с предыдущими месяцами с тем же набором счетов. В графике подсказка
появляется у активного месяца. Стрелки меняют месяц, Enter его открывает.
Число платежей в обработке сохраняется и при нулевой общей сумме.

За выбранный месяц владелец проверяет preview, разбирает исключения
и применяет результат. Preview ничего не пишет. Он показывает добавление,
изменение, исчезновение, обе суммы связанных записей и изменение итога.
Исчезновение внутри заменяемого диапазона требует отдельного подтверждения.
Повтор того же содержимого, в том числе после переименования, не меняет данные.
Технические строки сохраняются и показываются свёрнутым количеством.
После применения экран подтверждает результат отдельным чтением месяца.
Открытые исключения доступны по действию «Разобрать». Из разбора ссылка
«Категории и правила» сразу открывает правила по продавцам. Действие
«Изменить категорию» из расходов за месяц открывает строку этой категории.
При возврате в расходы по ссылке или кнопкой «Назад» восстанавливаются
месяц, фильтры, положение на странице и фокус на исходной ссылке.

Для Сбера подходит исходный PDF с текстовым слоем за один или несколько месяцев.
Предпросмотр проверяет весь документ, показывает остатки и обороты выбранного
месяца и учитывает только его операции. Для следующего месяца подходит тот же PDF.
Неполный первый или последний месяц сохраняет фактические границы.
Если строка не прочитана или контрольные суммы расходятся, приложение показывает
ошибку, сохраняет прежнюю выписку и позволяет применить исправный ручной файл.
Зарплата, аванс, отпускные, годовая и прочие премии показаны отдельно.
Возмещения командировочных вынесены в свою строку. Эти поступления не входят
в расходы, не требуют разбора и не записываются в доходы отчёта.

Для перевода между банками видна возможная встречная операция.
Владелец подтверждает, относится ли каждая сторона к своим переводам.
Пополнение счёта для обслуживания долга и погашение кредитки после учтённой
покупки исключаются из трат по решению владельца. Для возможного платежа
по кредиту приложение подсказывает совпавшую запись ипотеки или кредита.
Владелец подтверждает расход и связь отдельно. Тогда платёж учтён один раз.

Для загрузки истории можно выбрать несколько CSV Альфы за раз, по одной
выписке на календарный месяц. Месяц определяется по датам операций.
Если за месяц выбрано несколько файлов, владелец оставляет один.
Ошибки отдельных файлов не мешают загрузить другие месяцы.
Владелец проверяет и применяет каждый месяц отдельно или пропускает его.
После подтверждения сохранения открывается проверка следующего месяца
с учётом уже принятых решений. При выходе список файлов и неприменённые
решения теряются. Загруженные ранее ручные записи сохраняются.

Покупки относятся к месяцу даты операции. Для покупок Альфы в обработке
владелец может отложить решение, принять их в расходы или исключить по одной
либо проверенной группой. Статус банка остаётся виден до замены выписки.
Повторная загрузка показывает разницу и оставшиеся вопросы. Переводы, возможные возвраты, неизвестные технические
операции требуют решения владельца. Наличие карты не является критерием:
обычные платежи со счёта без карты учитываются. Списание «Накопления» —
техническое перемещение, как перевод между своими счетами. Снятие наличных не является тратой;
наличные покупки поступают из ручного файла. Другие валюты не суммируются с
рублями. Пустая категория означает «Без категории» и входит в итог.
Правило продавца сильнее категории банка; ручное решение по строке сильнее
правила. Возврат уменьшает свою категорию в месяце возврата, включая
отрицательную категорию без доли. Доли положительных категорий дают 100%.
В разделе «Возвраты и входящие деньги» выбор «Не трата» для пополнения
касается только этой строки. Покупки у того же продавца в других месяцах
сохраняются, правило продавца не создаётся.

Ручной файл: frontmatter `finance_expenses: 1`, `month: YYYY-MM`; фиксированная
таблица `Дата | Сумма | Категория | Описание | Оплата`. Допускаются дата без года
и пустая дата; отрицательная сумма означает возврат. Оплата — `нал`, `сбер`,
`альфа` или пусто. Текст вне таблицы не интерпретируется. Нечитаемая строка
видна как ошибка; пропуск требует явного подтверждения. Возможный дубль
ищется среди учтённых операций указанного банка. При пустой оплате проверяются
оба банка, наличные остаются отдельно. Требуется та же сумма со знаком и,
если дата задана, разница в пределах трёх дней. До выбора «та же»/«отдельная» ручная
строка исключена из итога; предвыбранного ответа нет.

Траты месяца складываются из дневника и фактических расходов, записанных в месяце.
Одинаковая категория или сумма сама по себе не исключает запись месяца.
Исключение допустимо только по подтверждённой связи с операциями дневника;
обе суммы остаются доступны. Владелец может подтвердить отдельную трату,
удалить связь или запомнить связь повторяющегося расхода по категории и
продавцу для следующих месяцев. Неоднозначная связь не применяется автоматически.
Неперенесённые решения и связи возвращаются в исключения с прежним решением;
до разбора такого исключения итог неизвестен, известный подытог доступен.

Незагруженный месяц имеет неизвестный итог, а загруженный пустой ручной файл —
нулевую известную сумму. Покрытие различает «только выписка», «выписка + ручной»
и «только ручной». Период берётся из имени CSV Альфы или заголовка PDF Сбера.
Охват виден отдельно для каждого банка и счёта, с перечислением интервалов.
Ручной файл его не меняет. Неизвестный период
не доказывает полноту. Среднее берётся максимум за три прошлых полных месяца;
месяцы без ручного файла участвуют с соответствующей отметкой. Apply разрешён
с отложенными обычными исключениями; они сохраняются для последующего разбора.
Нечитаемые строки и исчезновение операций требуют явного решения. Детали модели
и API v1/T1b — [C2](ARCHITECTURE_AND_CONTRACTS.md#c2-spending-diary).

After successful financial DRAFT acceptance and an independent reread of current
positions, the existing T-Invest forecast refresh starts automatically for every
eligible positive native broker/IIS position in that month, across accounts.
Source-only XML Save does not trigger it. **«Обновить прогноз Т-Инвест»**
remains available for an explicit refresh. A source-list filter does not narrow
either action. Automatic batching and status follow [C9](ARCHITECTURE_AND_CONTRACTS.md#c9). Exact ISIN/UID/type/RUB discovery uses the existing
instrument mapping; ambiguities and excluded instruments stay in manual review.
The next click refreshes existing events and appends changed revisions. Calendar
GET/Reload never contacts the provider or repeats a write. A valid empty provider window for a stock or bond is normal and does not erase saved events. Partial failures retain
successful positions and show exceptions; a lost acknowledgement requires GET
recovery before another explicit click. Coupons/dividends and principal repayment
are separate, labelled announced/forecast with personal tax/net unknown. Source
previews and actual payout reconciliation retain their existing authority.

В деталях ожидаемого дивиденда объявленная сумма сравнивается со стоимостью покупки оставшихся акций по FIFO и с последней сопоставимой рыночной оценкой на дату снимка. Для каждой базы нужны тот же счёт и количество. Проценты относятся к одной выплате. Дата оценки и дата количества показаны отдельно. Для свежих данных выберите «Проверить в Т-Инвестициях». Для купона и полученной выплаты также можно посмотреть долю к подтверждённой стоимости покупки и долю к рыночной оценке на указанную дату. Сравниваются позиции на одном счёте в одной валюте. Отдельная комиссия исключена. Учёт НКД в покупке и рыночной оценке показывается раздельно. При недоказанном составе суммы покупки процент относится к подтверждённой сумме сделки с пометкой о неизвестном учёте НКД. У каждой выплаты видны её статус и доступность данных для расчёта.

Under **Доходы → Выплаты**, the latest CLOSED reference forecast starts on
the browser's local day by default. Opening an archived forecast starts on the
report's snapshot date. **От сегодня** and **От даты отчёта** change only the
viewing interval. Both pages display its first and last calendar days, the source
snapshot and available evidence of freshness. Overdue plans without evidence
of receipt remain available separately. A confirmed plan or a past due date
does not establish payment. An empty schedule with uncertain coverage has no
known amount. Any part of the interval beyond the saved forecast horizon is flagged.

The Income overview defaults to 30 days and shows up to five nearest dated
payments. **Все выплаты** opens the same forecast, start and range. Both views
total the entire selection and keep principal separate. The 14- and 30-day
windows count the first day and use the backend's account-level exclusions for
estimated interest. The standalone calendar defaults to a rolling year. Its
last partial month remains selectable even if the year spans thirteen calendar
months. The ladder supplies estimates for its own twelve monthly buckets only.
Dated interest and monthly deposit estimates stay separate where they may
overlap. An absent deposit snapshot is distinct from a known zero rate. Explicit
selections survive navigation between views and a visit to a linked instrument.
The selected saved forecast version follows the payout window. The rest of
Income uses the latest CLOSED plan. A disputed receipt flags only the affected
dates. Past disputes remain visible without including their amounts in totals.
For incomplete periods, a principal-only event cannot establish zero income
and an income-only event cannot establish zero principal.

Concentration and largest payers use the report's twelve-month schedule. The caveat names the snapshot date and tax limitation. Without an explicit month, the page selects the latest CLOSED report; invalid explicit month parameters never fall back silently. **Требует внимания** lists missing mappings, conflicts, incomplete or unavailable forecasts; the last forecast date comes from backend evidence and stays explicitly unknown when absent. Failed reloads retain the previously loaded calendar and its date in the same month/version. **Обновить прогноз Т-Инвест** uses eligible saved positions from the latest CLOSED snapshot or the selected DRAFT. It shows the quantity date, last successful check and position-specific issues. A verified calendar with no events is a valid result. The latest CLOSED page opens the current reference forecast by default and links to the forecast saved at Close. Current Income planning and the cash-flow ladder use the reference schedule. **Перечитать календарь** reloads saved data locally; provider preview, explicit selected-row Apply, diagnostics and manual editing live in the one-click disclosure. Monthly broker statements and payout PDFs are uploaded only through the Month workspace's **Брокерские выписки** intake. The forecast page retains its separate multi-month statement preview and selected-row apply at #statement-import; this route is not a second monthly upload point. The importer keeps its explicit month scope and CLOSED protection.

Start with the selected reporting month and its snapshot date. Manual facts, full source documents and provider observations have different authority. The supported source flow is: unchanged original → zero-write Preview → explicit identity/mapping review or durable non-economic journal → strict financial DRAFT Apply → ACK → independent GET → readiness review → explicit Close. A journal Save preserves observations and decisions; it creates no financial positions, cash, income, flows or accepted financial receipt.

The user may close the selected month with incomplete data or unfinished steps.
Navigation between pages and month panels, browser focus/visibility and reconnect
reuse cached reads. Saved writes invalidate dependent reads; **Обновить** explicitly
reloads the current view. Close retains its authoritative pre-command checks and
independent status readback. The ordinary final review shows each issue once,
using the account's display name and a plain next step in its native section.
Source findings with the same next action are summarized once per account;
the individual findings and all diagnostic codes remain available in details.

Final review shows short warnings beside **Закрыть месяц** and retains them after
Reload in the closed month. It does not claim that all checks passed. Corrections
use the existing editors after **Открыть месяц заново**. See the single normative
[Close/completeness contract](ARCHITECTURE_AND_CONTRACTS.md#c3-user-close-warnings);
[legacy intentional-empty receipts](ARCHITECTURE_AND_CONTRACTS.md#c3-empty-manual-close)
remain available for recovery of an already submitted intent.

Data → Files permits source review without selecting a month. Keep every observed position, trade, Money occurrence and unsupported branch visible. The full original is indivisible: hiding one problem row does not turn 12 of 13 into a complete source. A default RUB preference is a proposal with provenance, not denomination proof. An incomplete DRAFT may retain unresolved evidence under its explicit contract; financial Apply requirements remain separate from the
[Close policy](ARCHITECTURE_AND_CONTRACTS.md#c3-user-close-warnings).

After a successful ACK, failed readback is recovered by GET. Never replay a financial POST merely because GET failed. If ACK itself is lost, the outcome is uncertain: resolve the same immutable intent/key and committed state. After mapping changes obtain a fresh full-original Preview. Saved decisions may survive restart; original bytes must be reselected for mutations/reparse. C3–C5 own exact rules.

The Month workspace uses authoritative read models without a second progress ledger. It offers one final review and explicit Close panel; the retired step-by-step wizard is not rendered. Optional provider tools remain in their native sections and native month edits retain the selected context. Final review composes existing income, capital, budget, tax and readiness reads. Close is explicit; next-month outlook is read-only until an explicit month-create/copy action.

`/v2/close` is the normal **Month** entry: personal data first, then broker statements before dependent positions and payouts, followed by comments and final review/explicit Close. It reuses the existing editor sections, shared multi-file source-intake upload and saved-source/exception list. The ordinary **Выплаты** entry reuses saved financial DRAFT positions for the existing T-Invest forecast refresh, shows a compact result and links to the saved calendar, alongside accepted actual records. It does not mount a second XML upload/review. Source-only Save does not establish that financial DRAFT. Source observations and quantity-date scenarios remain accessible in **Брокерские выписки**, with payout observations in a separate disclosure; an earlier scenario date never becomes month-end EOD. Source observations are not added to accepted actual totals; unknown tax remains unknown. Manual payout forms are secondary disclosures, retaining existing records and guards. Panel/section/step links, exact month/account/ISIN/quantity date, dirty/pending recovery and Back/Reload remain supported. Each XML has its own Save/readback result; a broken file does not discard valid siblings. Month displays sources bound to that month and unbound sources overlapping its calendar period, with an explicit source-account filter; this display never binds or financially accepts an original. Source review reuses the existing identity/journal/strict-DRAFT controls, with exact originals reselected after reload. Unknown ISINs require explicit review. Account-and-period links open the existing read-only bond/monthly-return reader; source estimates do not establish financial readiness. The backend-owned DRAFT/Close/Reopen workflow and existing routes remain available.

Settings opens an overview at `/v2/data/overview` with six cards for accounts
and instruments, spending categories and rules, sources, backups, the AI report
and the application. Each card opens its existing action or detail screen.
The overview also links to planning, taxes and benchmark comparison.
Source diagnostics, backup confirmation and export choices stay available.
Unavailable reads never become zero counts or an assertion that no backups exist.
Each detail page links to **Обзор** and the same six card destinations, highlighting
the current one on direct entry. **Резервная копия** and **Отчёт для AI** use
the existing backup and export anchors on **Экспорт и копии**. Source intake
remains linked from **Приложение → Диагностика** and highlights **Источники данных**.
The source page keeps `/v2/data`.

**Категории и правила** uses one page at `/v2/data/rules`. **Категории**
supports search by name, type or bank alias, rename, type changes and merging.
**Правила по продавцам** (`rules=merchants`) supports seller and category search
and confirmed deletion. **Связи с месяцем** (`rules=links`) supports search by
month or entry name and explicit unlinking. Each tab has its own local search
and reset. An empty list and no matches are distinct. Navigation with an
unfinished rename asks before discarding it. Selecting a tab submits no form.

**Данные отчётного месяца →** links open `/v2/close?month=id`. The separate manual
editor remains available while its explicit verified reread/remount action has
no equivalent in the month panels.

The **Все месяцы** list at `/v2/data/months` and `/v2/reports` uses one component,
with period, status, closed-report liquid capital and passive income from their
existing readers. It does not calculate historical changes. A partial capital
subtotal is marked **неполный**, with one explanation under the table. Consecutive
closed periods without confirmed capital collapse into a range; expanding it
retains each period and its actions. Both routes highlight the month plate.
Home and month overview link to **Все месяцы**. The closed overview links to
**Состав капитала на эту дату** at the existing report address. Historical reports
omit unavailable change blocks and successfully loaded empty holdings sections;
failed reads retain their retry controls.

In the period list, every compact row has the same primary **Открыть** action
to `/v2/close?month=id`, including immediately after create/copy and list readback.
Copy, the separate manual editor, reports and eligible draft deletion live in the
accessible **⋯** menu. There is no duplicate **Проверить и закрыть** action.
The workspace initially shows the existing manual tiles, **Брокерские выписки**
and **Закрыть месяц**, with no work area below them. Choosing a tile opens one
inline work area; another tile replaces it. The active tile and `panel` URL agree;
Back/Reload and **← К месяцу** preserve the exact month. Existing leaf forms keep
their own Save/readback actions and APIs. Dirty changes require explicit discard;
pending writes and uncertain ACK/readback require recovery before navigation.
Internal month panels use the same «Ясный лист» groups and tiles as the month
report: one work-area heading with its existing total and one **← К месяцу**
link. A closed panel shows **Месяц закрыт — только просмотр.** once, saved facts
without edit forms/actions, and no empty groups or wholly unknown columns.
Reopen stays on **Итоги** in a closed month (**Закрыть месяц** while open). Rates use Russian decimal
format and a percent sign. Linked account/debt context appears only in debts;
actual payouts precede collapsed forecasts. The statements panel takes its
warning count from the same checklist step as the month navigation; file Save
status remains a separate fact. These changes do not replace section Save,
readback, validation or the authoritative backend values.
In open months, expense edits use **Готово**, Enter to save and Escape to cancel,
with focus on the first field. Each expense group has an add row; uncommon row
actions for expenses, debts and property use **⋯**. Position creation and its
instrument mini-form open explicitly; manual prices are edited in the table and
saved through the existing position writer. A changed manual price proposes the
reporting snapshot date in both editors. An explicit date takes precedence.
An unchanged price retains its date, including when only quantity changes.
The owner can mark a frozen position, the last known price or a verified date.
A marker follows the valuation through month cloning and is cleared on a new
quote. The marker alone never blocks closing. **Подтянуть котировки** opens the
existing explicit preview and selected-row Apply. Closed month step marks use
**✓** as a presentation of the closed lifecycle, while the separate remarks keep
their authoritative checklist state. Month figures use whole-ruble display with
exact amounts in tooltips, preserving the shared sub-ruble and UNKNOWN rules.
The **Брокерские выписки** panel is the single upload point for monthly broker
statements and related month documents, including the depositary income-payment
PDF and Alfa investment-report PDF. Consolidating these monthly uploaders does
not remove the separate source-return proof confirmation in Returns diagnostics
or the multi-month statement forecast preview at `#statement-import`. After the
source receipt is reread, the existing financial-import contracts process each
known, unambiguous operation for an open month. No second confirmation is
needed for those operations. A first-seen account alias is staged only after an
exact effective identity or native account code identifies its target; a clean
preview by itself does not identify the account. Ambiguous mappings and rows
remain visible as partial results.

The depositary PDF is applied only for accounts with a matching XML accepted
and reread for the selected month. A PDF without that XML, or paired with an
XML that failed or belongs to another account, remains partial and does not
write payouts for that account. Exact existing payout matches may be linked
automatically. Each file keeps its own outcome, so verified XML siblings remain
accepted when another file needs review. The investment report is reconciled
against the selected XML through the existing proof flow; it does not grant
financial authority or close the month.

After Reload, selecting the same original reconciles the saved receipt and
financial readbacks before it considers another write. When a write may have
committed but its exact result cannot be reread, the result says that the write
is unconfirmed and preserves any phase already verified. Re-selecting the same
original lets the existing idempotent readers resolve that state without a
blind replay. The detailed source and reconciliation diagnostics remain
expandable; replacing existing evidence still requires explicit confirmation.

The **Брокерские выписки** panel leads with the step status and, when saved
files exist, a compact **Загруженные файлы · N** table: account/type, filename,
status, a short result from the saved DTO and an available delete action with a
plain reason when the server blocks deletion. Empty drafts show only the upload
prompt; closed empty months say that no statements were uploaded. Closed months
show the read-only status, saved file list and any checklist remarks, without
upload or delete actions. Pending operation decisions follow the file table and
remain available in the ordinary path. Unknown values stay unknown; a successful
file row uses its own saved positions, trades, ending cash and payout counts,
while errors, stale evidence and unconfirmed readbacks keep their explanations.

**Подробная сводка по счетам** is collapsed by default and opens the account
table and PDF reconciliation. **Ручной разбор и технические детали** is also
collapsed by default and contains `BrokerMonthReview` and its saved-money tables,
the saved month sources and account filter, instrument links and provisional
results, plus manual XML/PDF forms, `SourceReportPreviewPanel` and
`SavedInvestmentReports`. It opens only after an explicit click or when an
available manual-review action routes the user there and focuses the review.
For preliminary instrument identification, a saved registration-to-ISIN
reference may supply a candidate only when resolution is unambiguous and has no
conflicting evidence; an issuer name cannot choose a target. A unique issuer
match in this account's monthly holdings may preselect an instrument. Saving it
requires an explicit user click. See the [C5 MyBroker identity and
candidate rules](ARCHITECTURE_AND_CONTRACTS.md#c5-mybroker_money_candidates-1).
In **Счета и инструменты → Регистрационные номера** the owner can correct an existing
registration-to-ISIN link after checking the two instruments and affected draft
payouts. This action does not record a payout or change closed months.
The **Выплаты** panel retains the provider forecast action. Saving a source and
accepting a financial month use their existing separate writers and readbacks.
The Close checklist keeps its backend-owned readiness.

Full calendar originals and historical/partial overlaps are counted separately;
historical/partial overlaps are collapsed separately. Both the month list and
saved-review selector include bound sources or unbound calendar overlaps, not
unrelated unbound months. An overlap never hides the missing full-month
original/closing EOD. Accounts from
earlier saved originals remain selectable for inspection; they do not supply this
month's closing EOD. Monthly results require exact calendar boundaries; absent
results name the required EOD dates instead of displaying zero.

The final tile composes the existing month totals, filling/readiness status and
visible warnings with explicit user-decided Close. Technical provenance and extended
checks remain in **Подробнее**. A confirmed lifecycle change requires independent
workflow GET and invalidates Home/Capital/Returns/chart reads. The final review
refreshes before the confirmation dialog. Confirmation checks the selected month's
identity/status through the bounded month GET; POST revalidates financial guards
under its writer reservation. Unrelated dashboard refreshes do not delay readback. Unknown Close ACK
keeps commands/navigation blocked with GET-only recovery. No second calculation
or progress/financial ledger is introduced. Desktop deposit rows allocate space
to names, exact amounts and actions; narrower work areas use labelled fields
without hiding data or clipping overflow.

The Month source-account filter also selects the read-only instrument list for that calendar month's EOD interval. Stocks and bonds reuse the same dated detail as the bond reader: full P&L/Modified Dietz, known partial components and conditional statement estimates remain separate, with NULL and evidence reasons preserved. An explicit missing ISIN never substitutes another instrument. The reporting snapshot date remains separate from the selected result interval and payout quantity date.

T-Invest source payout preview runs only after an explicit action for the displayed account, ISIN and quantity date. It keeps saved actuals (including later known payments), `possible_paid` candidates, countable future candidates and other unresolved rows separate, with no combined actual/forecast total or automatic paid-state mutation. It shows announced amounts with unknown personal tax, source-observed quantity and source/revision provenance. Account/ISIN/date/source changes retire the ephemeral result; Reload requires another explicit request. This read-only slice changes no Close or financial writer. See [instrument analysis](ARCHITECTURE_AND_CONTRACTS.md#c7-instrument-return-v2) and [source payout preview](ARCHITECTURE_AND_CONTRACTS.md#c9-source-payout-preview).

Month offers saved closing dates and guarded source quantities for the selected
account/ISIN, with concrete identity, settlement or conflicting-source reasons.
The default date remains the selected month's closing date: an earlier quantity
requires explicit selection and is labelled a payout scenario. Local discovery
never calls T-Invest. Selecting a historical quantity neither fabricates a monthly
return nor persists a forecast or accepted position.

<a id="p2-statement-led-target"></a>
### Statement-led monthly workflow — Owner target

The approved product direction is one ordinary monthly path. [CURRENT_STATUS](CURRENT_STATUS.md#s3) identifies what is delivered, pending and frozen; the sequence below is not a claim that every step is already connected.

1. **Manual personal facts:** salary and other personal entries, deposits/savings, credit-card debt and comments stay convenient to enter and correct.
2. **Broker statements:** upload one or several originals; show which securities were bought/sold, dates, quantities, prices/costs, new securities and actual coupons/dividends. Match known instruments and create clearly identified new ones without a separate manual catalogue task. Ask for decisions only on unresolved or conflicting facts; reuse saved mappings. The Owner default is RUB unless explicitly specified otherwise, with provenance and contradictory evidence preserved under C/#889.
3. **Future payouts:** refresh the existing T-Invest schedule by ISIN, using the relevant MyBroker-derived position quantity and its date. Reconcile statement-observed payouts with forecast events so paid events do not remain future and the same income is not counted twice. Forecast is not actual receipt; an unknown tax basis must not be labelled personal after-tax income.
4. **Recalculation:** backend read models provide the supported instrument and account/month results. The instrument view includes dated acquisition/disposal history, position/value, payouts and costs, and a supported period percentage. Reinvestment must not duplicate income. Full result, known partial components and missing evidence remain distinguishable; C owns formulas and authority.
5. **Dashboards:** present those same saved facts and forecasts without requiring another round of input. Keep correction/history access, recoverable Save/readback and explicit Close/Reopen.

The normal presentation is one month workspace with a useful instrument detail. Technical preparation and diagnostic material is secondary and opened when needed; show a short actionable explanation when missing evidence affects a result. Legacy manual/service screens are optional capabilities, not required monthly steps.

This target changes neither journal Save into financial Apply nor a forecast into confirmed income. Implement the missing statement → identity/position → forecast connection through the accepted contracts, preserving provenance, deduplication, currentness and manual facts. Do not introduce another finance ledger to hide a disconnected workflow.

The month workspace accepts XML and Alfa investment PDFs in one file selection.
After the existing source-intake write and independent reread, it reuses the
effective account mappings and the existing BrokerMonth Apply, Money evidence,
and investment-report proof contracts automatically for an open DRAFT month.
Known, unambiguous facts complete without a second confirmation; exact trade
settlements stay with their accepted trade cash legs and are not posted again
through Money. Unsupported or ambiguous mappings and operations remain visible
as partial results. A single per-file summary follows independent financial
readbacks. PDF proof reconciliation does not create financial authority or
close the month. This composes existing parsers and financial mechanisms; it
does not create a parallel importer or journal.

The backend [saved-statement payout preview](ARCHITECTURE_AND_CONTRACTS.md#c9-source-payout-preview)
exposes dated source-observed quantity and actual-vs-schedule candidates to typed consumers.
It is provisional and read-only; an ambiguous paid match needs review and cannot count
again as a future payment. Screen integration remains a separate UI milestone.

Historical loading is part of the same source-first direction. A long report can supply dated events and outer valuations; missing intermediate month-end values require specific additional evidence. Do not demand redundant monthly exports, invent intermediate prices, or imply that accepting a long file automatically reconstructs every financial month.

<a id="p-month-intake"></a>
#### Сверка папки и продолжение месяца (#1507, #1608, #1609, #1611–#1614)

В «Месяце» выбери «Сверить выписки за месяц». Можно указать папку, выбрать
отдельные файлы или перечитать уже загруженное. Сверка показывает текущий
дневник, предложение по расходам и принятый итог отчёта. Раскрой счета для
проверки периодов и пропусков. Исправь только документы с замечаниями.
Переход в дневник или брокерские выписки передаёт выбор файлов в этой вкладке.
Каждый раздел требует своего действия для записи. Повторная сверка читает
сохранённые данные. Закрытие месяца остаётся отдельным решением.

- Если у Сбера расходится только конечный остаток, видны обе суммы и разница.
  Можно отдельно принять проверенные строки с сохранением оригинала.
  До получения корректного документа покрытие остаётся частичным.
- Сверка доходов показывает банковские и ручные суммы раздельно. Когда
  известна только выплата зарплаты или премии, можно указать сумму на руки.
  Позднее привяжи расчётный листок к этой выплате при совпадении суммы.
- Для брокера и ИИС выбери исходные XML и общий инвестиционный PDF.
  Первичная проверка папки показывает, какие документы новые и какие заменяют
  сохранённые. После сохранения оригинала в разделе брокера сверь суммы денег,
  количество бумаг, расчёты и выплаты. Подтверди новые связи бумаг отдельно.
  После перерыва укажи оригиналы вновь. Принятые шаги видны при перечитывании.
- В «Депозитах» выбери «Переоткрыть вклад» для каждого истёкшего договора.
  Перед закрытием в банке сохрани условия, возврат, начисленные проценты и движения.
  Выбери прежний счёт, используй подсказки из выписки или укажи известные
  данные по документу либо снимку экрана. Для переезда накопительного счёта
  укажи отдельный новый счёт. Разнеси тело, проценты, деньги из других
  накоплений, новые деньги и изъятия. Проверь остаток после переноса.
  В истории можно уточнить неполную запись. Остатки и полученные проценты
  в отчёте месяца подтверждаются отдельно.
- В начале следующего месяца проверь наступившие сроки и найденные совпадения
  по возвратам, покупкам в обработке, расчётам и выплатам. Подсказки
  не переносят прошлые решения в новые денежные операции.

<a id="p2-master_spec-931"></a>
### Manual month lifecycle and editor capabilities

<a id="p2-master_spec-931-112-список-месяцев"></a>
#### 11.2. Список месяцев

Функции:

- открыть месяц;
- создать пустой месяц;
- создать месяц на основе предыдущего;
- закрыть месяц;
- повторно открыть закрытый месяц;
- удалить только черновик с подтверждением;
- изменить дату снимка;
- увидеть источник данных.


<a id="p2-master_spec-931-113-копирование-месяца"></a>
#### 11.3. Копирование месяца

При копировании переносятся:

- счета;
- активные позиции и количества;
- депозиты и накопительные счета;
- денежные средства;
- обязательные расходы;
- плановый бюджет (§9.16);
- плановые откладывания;
- долг по кредитке, включая ставку и окончание договора;
- недвижимость, ипотека, платёж и ставка ипотеки;
- зарплатные настройки;
- цели;
- ИИС-настройки.

При копировании обнуляются:

- фактические купоны;
- дивиденды;
- полученные проценты;
- премии;
- кэшбэк;
- комиссии;
- налоги;
- пополнения;
- выводы;
- комментарии;
- фактический net, если он должен вводиться после выплаты;
- `next_due_date` долга (ближайший платёж подтверждается в новом месяце заново).

Перенесённые доходы, расходы и откладывания остаются шаблонами до явного подтверждения сумм. Панели предлагают «Подтвердить без изменений» через обычные записи и повторное чтение. Месяц-источник не угадывается по календарю.

На обзоре черновика шаг с `has_templates` показывает эту подпись и приглушённую
сумму, в том числе при смеси подтверждённых строк и шаблонов. В закрытом месяце
эта подсказка подтверждения не отображается.

Счётчики замечаний шагов и итогов месяца берутся из единого `remark_count`
чек-листа; итоговый список — из его `remarks`. В закрытом месяце шаги показывают
число замечаний без предложения исправлять закрытые данные.

В позициях месяца у бумаг из выписки колонка «Результат за всё время» показывает
backend-результат на дату снимка и ведёт к инструменту с возвратом в месяц.
Таблица и обзор появляются сразу; результаты загружаются отдельными запросами.
При загрузке виден «…», при ошибке — «—» с причиной. Для месяцев без бумаг
из выписки запросы результатов не выполняются.
Если во всей группе результат неизвестен, пустая колонка скрыта; отдельное
неизвестное значение остаётся «—». Результат ручной позиции сохраняет прежний смысл.

Обзор месяца показывает «Результат бумаг за месяц» отдельным ленивым чтением, отдельно от
изменения капитала и пассивного дохода. Неполный итог подписан «известная часть»,
оценка — «оценка по выпискам», отсутствие данных — прочерк с одной причиной.
Это результат бумаг по выпискам без процентов вкладов и физического золота.
В закрытом месяце «Изменение капитала за месяц» раскрывает расчёт по отчёту
и переходы к «Изменению» и сверке расходов. У долга по кредитке своя подпись,
в том числе при нулевом остатке. Прочие долги не относятся к кредитке.
Стоимость недвижимости, остаток ипотеки и ежемесячный платёж по договору
показаны отдельно. Фактические списания проверяются по дневнику расходов.

Если для включённой позиции известна только цена после даты снимка, история оставляет пропуск. Покрытие ипотеки, прогресс цели по капиталу и сценарии показывают, когда для расчёта не хватает оценки на нужную дату.

В отчёте закрытого месяца ссылка «Доходность за месяц →» открывает точный
календарный период общего портфеля. При отсутствии единого результата видна
причина и доступен выбор отдельного счёта. В разделе «Портфель» отдельно
показаны известные результаты активов и изменение капитала.

Копирование должно быть транзакционным: либо создаётся весь новый месяц, либо ничего.


<a id="p2-master_spec-931-114-редактор-месяца"></a>
#### 11.4. Редактор месяца

Редактор состоит из разделов:

1. Общие сведения.
2. Доходы.
3. Депозиты и накопительные счета.
4. Инвестиционные счета.
5. Позиции.
6. Фактические инвестиционные выплаты.
7. Прогноз будущих выплат.
8. Обязательные расходы.
9. План расходов.
10. Откладывание.
11. Долги.
12. Недвижимость и ипотека.
13. Цели.
14. Комментарии.

Каждый раздел поддерживает добавление, изменение и удаление строк.
Панели месяца позволяют перечитать сохранённые данные с подтверждением отказа от несохранённых правок и повторной загрузкой форм. Старый адрес редактора перенаправляет в соответствующую панель; `action=reopen` сохраняет явное подтверждение.


<a id="p2-master_spec-931-115-счета"></a>
#### 11.5. Счета

Нужны статусы:

- активный;
- замороженный;
- закрытый;
- скрытый.

Замороженный счёт может входить в капитал, но не предполагает новых операций.


<a id="p2-master_spec-931-116-депозиты"></a>
#### 11.6. Депозиты

Для каждой строки:

- название;
- тип;
- баланс;
- ставка;
- прогноз процентов;
- фактически полученные проценты;
- комментарий.


<a id="p2-master_spec-931-117-инструменты-и-позиции"></a>
#### 11.7. Инструменты и позиции

Пользователь может:

- создать инструмент;
- выбрать существующий инструмент;
- указать ISIN;
- указать счёт;
- указать количество;
- среднюю цену;
- текущую цену;
- дату цены;
- добавить примечание.

Должно быть видно, рассчитана цена вручную или получена из источника.

В сводке по всем счетам карточка различает выплаты по выпискам и
подтверждения в журнале. Это два представления выплат, их нельзя складывать.
Показывать выплаты как часть общего результата можно только при совпадении
счетов и периода расчёта.

Из шапки карточки бумаги можно перейти к покупкам без нового запроса и
потери выбранного счёта. Раздел «Результат покупок» показывает по каждому счёту
дату, купленное и оставшееся количество, сумму покупки с НКД без комиссии,
выручку от продажи или погашения и стоимость остатка. Сначала видны пять
покупок. Продажи относятся к самым ранним покупкам (FIFO).

Рядом можно сравнить изменение цены и итог за срок владения в рублях и
процентах. Процент по цене относится к стоимости покупки, процент итога —
к затратам на покупку с её комиссией. Оба показателя даны без пересчёта на год.
Срок в днях считается от поставки до выбытия или даты оценки остатка.
При разных сроках для частей покупки виден диапазон. Если данных недостаточно,
срок неизвестен.
Нажатие на итог раскрывает точные суммы, распределённые чистые купоны или
дивиденды и привязанные комиссии покупки и продажи. Общие и дневные комиссии
счёта между покупками не делятся. При сравнении тарифов это может создавать
видимое преимущество. При неполной истории, неподтверждённых правах
на выплату, комиссии или оценке остаются доступные суммы и объяснение
пропуска. Это аналитика приложения для сравнения покупок. Для налогового
учёта используются документы брокера.


<a id="p2-master_spec-931-118-доходы"></a>
#### 11.8. Доходы

Поля для зарплаты:

- gross;
- расчётный налог;
- расчётный net;
- фактический net;
- дата выплаты.

В обзоре месяца рядом с «Зарплата и другие доходы» и в закрытом историческом
отчёте налог виден без открытия редактора: до налога → расчётный налог с применёнными
ставками → фактически на руки. Используются существующие данные API;
неизвестный налог не показывается как ноль. Если фактический net отличается
от расчётного больше чем на 1 000 ₽, расхождение объясняется одной строкой с
обеими суммами; меньшая разница не показывается.

Премия и дополнительные доходы вводятся отдельными строками.
Если за месяц было несколько премий или выплат кэшбэка, в черновике и
закрытом месяце для каждого вида виден итог на руки по строкам денежного
потока. По раскрытию видны даты, названия и суммы отдельных выплат.
Исключённые из итога строки отмечены. Итог доступен только для чтения.

При наличии оригинала выписки Сбера в редакторе доходов появляется сверка
фактических зачислений с сохранёнными суммами на руки. Зарплата и аванс
показаны вместе, отпускные, годовая и обычная премии — отдельно. Видны
даты и суммы выплат. Командировочные показаны только для справки.
Ожидаемые зачисления в сверку не входят.

В черновике можно отметить выплаты для сверки зарплаты (включая отпускные
по выбору) или премий. Отдельная команда заменяет сумму на руки одной
сохранённой строки выбранного вида. Начисление и налог сохраняются.
При отсутствии строки, нескольких строках одного вида, неподтверждённом
шаблоне или закрытом месяце доступно только сравнение.

Кэшбэк отображается в прочих доходах/экономии и не попадает в пассивный доход.


<a id="p2-master_spec-931-119-расходы"></a>
#### 11.9. Расходы

В текущей версии ведутся обязательные расходы по категориям. Структура позволяет вести
«комфортный бюджет» без миграции всей модели.

Плановый бюджет ведётся отдельно от фактических расходов (§9.16 `planned_budget_lines`)
и не считается «бюджетом» по факту. Пустой план валиден и не блокирует закрытие месяца.


<a id="p2-master_spec-931-1110-долги"></a>
#### 11.10. Долги

Для долга владелец ведёт:

- название;
- текущий долг;
- годовую ставку / APR (пусто = неизвестно, `0` = реальная нулевая ставка);
- ближайший обязательный платёж, когда применимо;
- окончание договора, когда применимо;
- комментарий.

Даты и ставки необязательны: их отсутствие не мешает закрытию месяца.


<a id="p2-master_spec-931-1111-недвижимость"></a>
#### 11.11. Недвижимость

Поля:

- ориентировочная стоимость;
- остаток ипотеки;
- ежемесячный платёж;
- годовая процентная ставка ипотеки (пусто = неизвестно, `0` = реальная нулевая ставка);
- комментарий.

Ставка вводится владельцем вручную и не выводится из платежа или остатка. Расчёт графика
амортизации, процентов и даты окончания ипотеки в scope не входит.


<a id="p2-master_spec-931-1112-иис"></a>
#### 11.12. ИИС

Для основного ИИС показывать:

- тип ИИС;
- дату открытия;
- контрольную дату возможного закрытия;
- внесённые суммы по годам;
- выполнена ли сумма для вычета за год;
- полученные налоговые вычеты;
- планируемые вычеты;
- результат без налоговой выгоды;
- результат с полученной налоговой выгодой.


<a id="p2-master_spec-931-1113-комментарии"></a>
#### 11.13. Комментарии

Пользователь может добавлять несколько заметок к месяцу, менять порядок и удалять их.

<a id="p3"></a>
## 3. Screens and honest interpretation

Home and Capital show the selected monthly/closed-history known subtotals with coverage. An exact sum of known rows may have partial source coverage. Keep missing accounts visible and attach reasons to totals, deltas, goals and allocation; C2 owns the required-account rule. When an account snapshot is missing, show available account names in the warning and its details; if a name is unavailable, say it is unknown rather than exposing an internal ID. Missing calendar months are gaps, not zero points.

The [shared navigation](#p6-master_spec-1152-124-навигация) groups the existing
routes under five destinations. The standard Test port 18869 has a visible label
in the sidebar. On desktop the sidebar remains visible as the page scrolls and
scrolls independently at short heights.

Capital shows a monthly change explanation for adjacent month-end snapshots:
начальный капитал → поток месяца до откладывания (доходы − внесённые расходы) →
изменение стоимости инвестиций без выплат, уже учтённых в потоке → разница оценки
капитала и выписок → переоценка физического золота → отдельный необъяснённый
остаток → конечный капитал.
Рынок берётся из подтверждённого результата выписки с известными оценками и
потоками без предположений; равенство оценки выписки и снимка не требуется.
Разница оценки отдельным слагаемым согласует результат выписки со снимком:
капитал считает облигации без НКД и не включает мелкие рубли на счетах, а выписка
брокера — с ними; это разница основы оценки, а не прибыль или убыток. Это объяснение
основы учёта, а не подтверждение причины каждого расхождения. Если рынок счёта
неизвестен, его разница оценки тоже неизвестна с той же причиной.
Из «Капитала» и из истории доступна сверка в итогах выбранного закрытого месяца.
Изменение денег, вкладов, позиций, золота и долгов показано отдельно от причин.
Для обеих основ рядом видны остатки после каждого шага. Сначала проверяются
пропуски, затем крупные изменения по счетам. В деталях есть даты цен, разница
оценок и подсказка, какие выписки или расчёты сверить. Необъяснённый остаток
не доказывает расход, прибыль или убыток и не требует балансирующей записи.
Если за последний закрытый месяц загружен дневник, рядом показываются разница
расходов с отчётом и условный остаток с учётом дневника. Указаны доступные
источники, неполнота выписки и переход к расходам этого месяца. Если есть
спорные или ещё проводимые операции, вместо условной суммы показана причина.
После правок дневника сравнение может уточняться. Суммы графика, отчёт и
статус закрытого месяца остаются прежними.
Проценты, купоны и дивиденды входят в поток один раз. Откладывание и погашение
кредитки с депозита внутри капитала — переводы; покупки по карте владелец вносит
как расходы. Существующая связанная пара показывается одной позицией периметра,
без повторного вычитания долга. Движение обязательств не является строкой суммы.
При росте долга по картам больше внесённых расходов дать одну контекстную подсказку
с обеими суммами; не объявлять её доказательством пропущенной покупки.
Amounts are backend-owned known contributions. Unknown investment/gold rows remain
unavailable with one plain-language explanation; their known parts stay visible
and the unallocated change remains in the residual. Missing endpoints or calendar
months withhold the bridge instead of fabricating a zero baseline. The API supplies
one investment-item hint covering simultaneous valuation and flow gaps; unsupported
source sections must not be presented as fixable merely by classifying cash rows.
C2 owns the formulas and evidence gates. The additive flow bridge preserves the legacy API
decomposition; Capital uses the flow bridge with a legacy fallback.

**Портфель** открывает «Состав» последнего закрытого отчёта. Выбранный закрытый
месяц сохраняется на вкладках «Состав», «Доходность» и «Изменение». Неизвестный
номер отчёта и черновик по прямой ссылке дают пояснение и вход в список месяцев.
Предварительная оценка черновика остаётся отдельным блоком.

В «Составе» раскрываются три показателя. «Ликвидный капитал» показывает активы и
включённые обязательства. «Доступно сразу» использует тот же резерв на дату снимка,
что и раздел доходов. В него входят доступный сразу ликвидный резерв и свободный
остаток после подтверждённых обязательств. В расшифровке видны учтённые суммы,
исключённые вклады и денежные остатки с причинами исключения. При неполных
сведениях видна только подтверждённая часть. Отсутствие данных отличается от нуля.
В «Крупнейшей позиции» доступны пять крупнейших позиций по данным распределения.
Деньги и вклады исключены из рейтинга, доли относятся ко всем ликвидным активам.
При неполном охвате счетов карточка и её расшифровка показывают известные
суммы и объясняют, почему доли позиций и всего топ-5 неизвестны.
Недвижимость, ипотека и её покрытие показаны отдельно.

В «Составе портфеля» по умолчанию открыта «История». Столбцы и таблица по месяцам
переключаются между суммами и долями за 3, 12 месяцев и всю историю. Пропуск
остаётся видимым. «На дату» показывает снимок выбранного отчёта. Кольцевая
диаграмма и легенда используют те же классы, суммы и доли, что и таблица позиций.
База долей — ликвидные активы до вычета долгов. При нулевой или неполной базе
либо неполном распределении вместо кольца показаны доступные суммы и пояснение.
Выбор сектора или строки легенды открывает позиции класса. Доступны стрелки,
Enter и касание.

Таблица «Счета и позиции» переключается между классами и счетами. Суммы и доли
групп берутся из распределения. В группе раскрываются три крупнейшие ненулевые позиции
и остальные по запросу. Ссылка с фильтром раскрывает подходящие группы.
«Доли, выплаты и погашения» сохраняют прежние возможности распределения и месяц.

Рядом со стоимостью и долей доступны денежные результаты за выбранный месяц и
12 месяцев вплоть до позиции. У каждого периода свой итог. Нажатие на сумму
открывает «Доходность» с тем же периодом и соответствующим фильтром или позицией.
«Закрытые и пустые позиции» раскрываются отдельно. Счётчик показывает число
строк, рядом отмечены периоды с известным результатом, включая ноль. Подтверждённое
закрытие, нулевая стоимость и отсутствие оценки в снимке различаются. Переходы
за оба периода и итоги сохраняются при группировке по классам и счетам. Самостоятельные
снимки вклада различаются по счёту и дате, совпадение названий их не объединяет.
Название бумаги открывает подробную карточку с возвратом к отбору и прокрутке.

«Изменение» раскрывает путь от начального капитала к конечному, по отчёту
или с дневником. За месяц сохраняются корректировки и исключения действующего
расчёта. Необъяснённый остаток показан один раз, рядом доступна сверка. Периоды
6 и 12 месяцев доступны при наличии подтверждённого расчёта за весь интервал.
Показаны изменение по классам и расшифровка по счетам. Для интервалов без
готовой разбивки изменений показываются доступные суммы на границах.
В месячном графике отдельно видны личные накопления и результат активов.

В «Разборе» Обзора, на вкладке «Изменение» и в закрытом месяце доходы
и расходы раскрываются за один и тот же месяц. Заработок, кэшбэк и прочие
поступления за вычетом расходов дают личные накопления. В этой разбивке
пассивный доход, включая проценты вкладов, входит в «От активов» вместе
с изменением брокерских счетов без повторного учёта выплат и переоценкой
физического золота. В водопаде за месяц пассивный доход уже в потоке месяца.
Разница оценки и необъяснённый остаток идут отдельно. При полной сверке
достаточно короткого статуса с раскрытием. Итоги по инструментам и бумагам
могут иметь другой охват и не прибавляются к изменению капитала.

Изменение остатков по классам показано до вычета долгов, даже если результат
по инструменту неизвестен. В сверке по связанным счетам за последний месяц
суммы счетов, связанных с кредиткой на обе даты, исключены из строк денег и
депозитов и показаны вместе с долгом один раз. Эти две разбивки не складываются.

Home keeps reconciliation in «Разбор» and
shows readable RUB vertical axes on portfolio/passive-income graphs, including
zero and negative observations with unchanged exact tooltips.

Income opens with **Доход в месяц**, **Покрытие обязательных расходов** and **Ждём за 30 дней**.
The selection switches one chart. Monthly facts, coverage and payments share
keyboard navigation, exact tooltips and drill-downs. Coverage compares passive
income with recorded mandatory expenses in the latest closed month. **За месяц**
uses one monthly fact, **В среднем** the actual C03 window and **Прогноз** the
monthly C04 estimate. The headline shows the average and the monthly shortfall
or surplus. A missing mandatory fact is shown as a dash. A recorded zero or
offsetting adjustments show zero. Neither gives a coverage percentage.
Statement dates alone do not establish complete expense classification.
When diary expenses include other items, coverage refers only to those marked
mandatory. Detail lists the reporting months, categories, matching monthly
sources and annual forecast components as of the snapshot.
The separate **Какую часть расходов покрыл пассивный доход** disclosure loads on
request. It compares net receipts with ordinary spending and all diary
spending over the same eligible closed months, independently of the chart
range. It shows the months, account counts, skipped periods, changes in
scope and the largest month's share of payouts. Partial classification
limits the ordinary figure to marked spending. It shows the remaining review
volume, signed effect of refunds and up to three links to unclassified rows.
The figures describe observed months only. An unusual month is never projected
forward and review is optional.

The passive-income history retains its average and goal lines, month selection
and sources. The selected payout total separates dated income from estimates included
by the backend. Principal stays separate. The monthly forecast uses the ladder's
snapshot-based estimate in place of dated interest. Its detail states the
dated amount independently. Overview, payouts, goals, tax/IIS and scenarios
share the **Доходы** heading and month-preserving tabs. The existing payout
route remains `/v2/data/payouts`. Plan and fact
keep mandatory rows apart and show a missing value as a dash. Without any planned
row, expense coverage and a link to the Month budget replace the plan table. Savings
are omitted only when every row and the authoritative total are known zero. Capital leads with
liquid capital, its backend change against the previous closed report and the
composition chart. Its expandable monthly table follows the selected period
and amount/share mode, including gaps, coverage and debts in rubles, and is
keyboard accessible. The monthly bridge is a waterfall of the same backend
amounts. The page title carries the closed-report chip instead of a separate
context row.

The all-history brokerage view leads with the brokerage total in whole rubles, received coupons and
dividends and the selected accounts beside them. Leaders and laggards share one
bar chart from zero that ranks only full results; partial amounts stay in the
instrument table with one footnote. The instrument page leads with the total,
its percent and the bridge «стоимость и сделки + выплаты»; FIFO purchases follow
and per-account details, trades and payouts come last. A material caveat of the
total, such as unattributed account money, is stated once beside it and once
above the purchases, never on each row. Exact kopecks stay on the instrument
page and in titles.

The brokerage overview table, chart and counts use one exact ISIN as one instrument.
Its existing guarded summary supplies the result and payments; multiple accounts
are always visible as indented rows below that total. Only account rows show
percentages. Rate sorting uses the account with the greatest absolute result;
missing values sort last. The first ten entries and expansion count instruments.
Known zero results are counted separately from missing or partial totals.
Linked accounts use catalogue names, with source identifiers in titles and the
existing label as fallback. The overview period appears once in the header;
an account valuation date remains visible when it differs from its period end.
Missing annual rates share one explanation from their most frequent reason code.
On the instrument page, the short name stays in the heading, the full name stays
with its type and ISIN, and an entirely unavailable annual column is omitted.
Default payout classification is explained through the result information control.

При отсутствии истории по выпискам страница показывает название, если оно
известно, и ISIN. Если все снимки относятся к счетам, исключённым из расчёта
доходности, страница поясняет это. В остальных случаях она сообщает о нехватке
истории. Из карточки можно вернуться к прежним фильтрам. Для бумаги из выписки
без записи в справочнике доступны операции и результат. Повторная загрузка
предлагается при техническом сбое.

Performance separates capability from data readiness and separates portfolio, account, class and instrument scopes. XIRR is annualized; TWRR is period return; statement S3 and WHAT-IF use nonannualized `rate_fraction`. Readiness explains each metric independently with its required evidence and supported next action. PERF04 is a money bridge, not a percentage return or automatic profit/loss. The instrument readers show known net payouts, comparable EOD observations and executions with partial coverage; they do not promise a complete stock/bond economic result.

Exact historical performance uses historical membership, dated cash/in-kind coverage, exact endpoints and required PRE/POST observations. Current holdings, empty XML or matching totals cannot establish missing flows. Hard reasons remain visible in hypothetical results; solver failure is distinct from missing evidence. Preparation forms protect unsaved edits, use exact identity/currentness and independently reread saved evidence. See C6–C7 for the complete metric contracts.

<a id="returns-workspace"></a>
### Returns workspace

На экранах доходности, карточки бумаги, календаря выплат и разбора расходов
готовые суммы доступны, пока загружаются независимые подробности. Пока нет
ответа, видна загрузка. Ноль, прочерк и пояснение о пропуске появляются
после расчёта. При ошибке можно повторить чтение без записи данных.
Смена периода, инструмента или вкладки исключает показ запоздавшего ответа
для прежнего выбора.

В календаре выплат видны даты и суммы. Доли купона или дивиденда
загружаются при раскрытии конкретной выплаты. Если прогноз изменился,
обнови календарь и выбери выплату заново.

На вкладке «По счетам» итог и таблица появляются вместе. До их загрузки
виден индикатор. При смене счёта используется та же актуальная сводка.
Если обновить её не удалось, вместо прежних сумм доступен повтор чтения.

«Доходность» по умолчанию показывает известный денежный результат активов за
12 месяцев. Доступны отчётный месяц, 3 и 12 месяцев, фильтры по счёту и классу.
Итоги, разбивки и месячные столбцы читаются из `investment-results`. Сумма
за период берётся напрямую, каждый столбец использует свой закрытый месяц.
Пропуск месяца отличается от нуля. Штриховка обозначает известную часть.
В плотных таблицах у такой суммы стоит `*` с пояснением под таблицей и
доступной подписью. Знак `≈` обозначает оценку. Признаки могут сочетаться.

При смене периода или счёта график и суммы начинают загружаться независимо.
Оценка и XIRR владения по бумагам могут появиться позже. Пока идёт расчёт,
данные прежнего выбора не подставляются. На полном экране «Год по выпискам»
таблица доходности по активам в фоне не загружается.

Кнопка «К доходности» в карточке возвращает к строке бумаги с теми же
фильтрами и периодом без повторного открытия боковой панели. Справочник
внизу карточки облигации загружается при приближении к нему или раскрытии.

Под графиком за 3 или 12 месяцев можно раскрыть границы расчёта и сверку
с итогом. У каждого столбца свои даты оценок и операции. Закрытый отчёт
может отсутствовать даже при наличии выписки за весь период. В пояснении
видно, за какие месяцы нет отчёта или данных, где известна только часть
результата и каких оценок не хватает. При разном составе классов указаны сами
классы. При одинаковом составе классов и полном ряде без оценочных сумм
сверка учитывает копейки до округления. Итог за период остаётся самостоятельным.

Сортируемая таблица бумаг, вкладов и золота начинается с крупнейшего денежного
результата. «По влиянию» сравнивает известные суммы по модулю с сохранением
знака. Суммы без оценки остаются внизу в обоих направлениях этой сортировки.
Поиск по названию, тикеру из справочника или ISIN сочетается с фильтрами.
Заголовки актива, счёта, стоимости, выплат, результата и годовой ставки
управляют той же сортировкой, что список и стрелка. Пропуски всегда идут
после известных значений. В расшифровке выплат первыми идут ненулевые
суммы всех классов, за ними нули, затем пропуски. В изменении цены пропуски
также идут последними.

Для бумаги «В плюсе», «В минусе», «Ноль» и «Известные» требуют полного
денежного результата на выбранных счетах. При известной выплате и неизвестной
переоценке видна сумма выплаты. Бумага остаётся в «Без оценки» и не занимает
место в списке лидеров. «Без оценки» исключает архивные строки.
«Архивные» показывает бумаги, по которым на всех выбранных счетах доказаны
пустые границы и отсутствие событий внутри периода. Поздняя выплата или
продажа в периоде сохраняет бумагу в обычной выборке. «Закрытые» показывает
подтверждённое закрытие по всем счетам бумаги или позиции в золоте.
Для этого фильтра достаточно доказанного выбытия, даже когда начальной цены нет.
Один ISIN даёт одну строку,
каждая запись вклада на дату отчёта считается отдельно.

Итог периода сохраняет выбранные счёт и класс активов. При поиске или
фильтрации таблицы рядом показан итог выборки по всем её страницам. Строка
без оценки не добавляет ноль. Ссылки из Обзора сохраняют отчёт и период,
например `/v2/returns?view=results&month=7&months=12&filter=negative&order=impact#result-table`.
Для `filter` доступны `positive`, `negative`, `zero`, `unknown`, `known`, `closed` и `archived`.
Без фильтра открываются все строки. Поиск `q`, порядок `order`, направление
`asc` и страница `page` сохраняются в адресе. Полная карточка показывает
границы выбранного в таблице периода рядом с охватом всей истории.

В диаграмме изменения капитала шаг рынка можно разделить на акции и
облигации при полном совпадении границ, суммы и вклада каждого счёта
до копейки. В остальных случаях доступные изменения цены показываются
отдельно для сравнения. Изменение остатков по классам включает покупки
и переводы. Подставлять его в диаграмму вместо рыночного результата нельзя.

Полностью пустые колонки скрыты. В карточке видны стоимость и
её дата, купоны, дивиденды или проценты, «Изменение цены» с пояснением о
продажах и итог. Выплаты учитываются один раз. Для одной бумаги на нескольких
счетах доступны денежная сводка и расшифровка каждого счёта без общего процента
по ISIN. История сделок открывается отдельным чтением при переходе в полную
карточку. Возврат восстанавливает период, фильтры, сортировку, позицию и
прокрутку. У золота сохраняются даты оценок и вход в историю операций.
Для исключённой суммы рядом видна подтверждённая причина. Несовпадение
границ периода и возможный двойной учёт объясняются отдельно. Если причина
неизвестна, карточка сообщает только об исключении суммы.

В сводке при совпадении дат, классов, счетов и позиций видна TWRR за
выбранный период. При расхождении количества бумаг или золота обе ставки
скрыты до сверки. Сам по себе пропуск в истории выплат не мешает показать
подтверждённые ставки. Рядом указаны обе даты оценок. Годовая XIRR доступна
независимо от TWRR. Для интервала короче 365 дней у XIRR есть предупреждение
о приведении к году и о том, что это не прогноз. Если точная TWRR
недоступна, сводка сохраняет доступную годовую ставку и поясняет ограничение.
Ставка вклада относится к условиям договора. «Подробнее о расчёте» показывает
границы и охват XIRR и TWRR, причины пропусков, отдельно Дитца по выпискам
всех брокерских счетов за отчётный месяц. Дополнительные действия ведут к
обновлению сведений о бумагах, выбору состава и дат, истории и диагностике.

«Доля вложений с полным результатом» показывает, какую часть стоимости
выбранных бумаг, вкладов и золота на конец периода описывает полный денежный
результат без допущений. Свободные деньги и долги исключены. В раскрытии
видны обе суммы, позиции на каждом счёте, источники оценок и причины исключений.
При неизвестной стоимости, пропущенном счёте или нулевой базе вместо процента
видна причина. Если одна и та же позиция на одну дату по-разному оценена в
закрытом отчёте и выписке, в расшифровке видны обе суммы. Доля недоступна.
Денежный результат сохраняется, у доступных ставок указан источник оценки бумаг.
Подтверждённое закрытие сохраняет денежный результат без веса на конец
периода. У вклада учитывается конечный остаток, полнота процентов проверяется
по счёту за все месяцы. Денежный остаток на счёте, даже нулевой, не заменяет
остаток вклада. Поиск и фильтры таблицы не меняют сводку.

**По составу** на экране «Доходность» показывает известный результат выбранных классов в рублях. Можно оставить все счета или выбрать один счёт, всю историю либо две даты оценок. Вклад каждого класса раскрывается до конкретной бумаги, записи вклада или позиции в физическом золоте. При переходе в карточку бумаги ссылка назад восстанавливает состав, счёт и период. Пустой выбор предлагает включить класс активов. Брокерский обзор и история по месяцам сохраняют собственный охват.

Пояснение к каждой ставке открывается нажатием или с клавиатуры. Общая причина пропуска показана один раз. Если диагностика выявила пробел в истории участия счетов, «Проверить состав счетов» открывает проверку за расчётный период. При нескольких проблемных счетах пользователь выбирает счёт явно. Возврат восстанавливает состав и период.

Карточка доходности предлагает «Брокерские счета», «Весь портфель» и «Свой состав». В пользовательском составе доступны фильтры по классам, счёту и датам. Выбор сохраняется на этом устройстве, а явная ссылка открывает свой состав. XIRR показывает годовую ставку, TWRR — доходность за указанный период. Рядом с процентами видны даты оценок. По умолчанию для полного и пользовательского портфелей берутся крайние закрытые оценки. Если для одной из ставок не хватает данных, рядом указана причина. Подтверждённые суммы по позициям остаются доступны в разбивке.

На вкладке «По счетам» в «Доходности» можно раскрыть «Сравнить счёт с индексом», выбрать один рублёвый брокерский счёт или ИИС, две даты оценок и загрузить CSV индекса полной доходности. Пример файла доступен в форме. Браузер сохраняет один проверенный ряд, который можно заменить или удалить. Ошибка файла оставляет прежний ряд доступным. В резервную копию финансовой базы этот ряд не входит.

Если ряд ещё не выбран и не сохранён, после выбора счёта и дат форма проверяет
оценки и движения по счёту. При пробеле видна причина, а если известен
источник, дата события и период выписки. Уровни индекса
проверяются отдельно при сравнении.

На экране видны стоимость счёта и условная стоимость вложений в индекс на конец периода. При сопоставимых налогах и расходах видны разница в рублях и доступные годовые XIRR. Когда из доходности исключён подарок брокера, отдельно видны исходная стоимость по выписке, поправка и стоимость без подарка для расчёта разницы и XIRR. В подробностях показаны даты, суммы движений, применённые уровни и условия. Пробел в данных ограничивает только сравнение. В «Экспорте и копиях» сравнение можно включить в отчёт для AI или снять флажок. Выбор счёта и периода действует в текущей вкладке до перезагрузки. При изменении данных отчёт скачивается без устаревшего сравнения с пояснением.

В карточке бумаги можно открыть сохранённые сведения Т‑Инвест и явно обновить их; для новой привязки сначала выбирают кандидата с точным ISIN и типом. Пакетное обновление действует на видимый список бумаг. Условия, рейтинги, статусы групп, даты наблюдения и купоны/оферты/погашения/конвертации сохраняются отдельно от денежных потоков. Открытие карточки и AI-выгрузки читает только сохранённые сведения: опубликованное событие не доказывает личную выплату и не меняет доходность или финансовые записи.

An instrument may show a supported later-start period when its earliest history
has no reliable opening valuation. Overview, standalone card and AI keep the
same actual account/issue dates; other unavailable instruments remain visible.
When only distribution of known negative common expenses is missing, show the
separate amount and period percentage labelled **Без нераспределённых расходов
счёта**. Keep the full result unknown and retain those expense rows; do not turn
unknown valuations or movements into zero to obtain this estimate.

The explicit `/v2/returns?view=overview` entry opens the all-history brokerage view.
Owner rule B9 (14.11.2026): beside the main result show one annual XIRR for
brokerage and IIS accounts with `include_in_returns=true`, or the selected
account's own XIRR. Use dated external deposits/withdrawals from each account's
first operation and the complete securities-plus-cash valuation on one date.
Transfers within the selected portfolio cancel only with proved paired identity;
coupons, dividends and cash interest retained inside it are income, not deposits.
Their withdrawal to a bank is a withdrawal. Owner decision 14.11.2026 for B9:
from 90 to less than 365 capital-weighted days show a preliminary annual rate,
e.g. «≈15,2% годовых», with one line «деньги вложены в среднем 8 мес. — процент
пока предварительный» (months = floor(days / 30.4)). At 365 days or more show
the ordinary rate without this prefix or line; below 90 days explain that the
average invested duration must reach 90 days, with no percentage. This also
applies when filtering one account. Never use the age of a token first
contribution. Individual instrument XIRR retains its 365-day threshold.
Caption: «годовых, с <дата первой операции>». One sentence explains XIRR on hover.
Incomplete history, valuation or transfer evidence shows one plain-language
reason, with no percentage or technical code. For otherwise complete history,
unknown operations below 100 RUB may be assumed internal only for this metric;
show an explicitly labelled estimate explaining that assumption. Retained bond
redemptions and amortizations are internal portfolio events, not contributions.
The all-history brokerage view retains result cards, a graph of
supported observations, searchable instruments and leaders. Both available broker
accounts are selected initially; a selector chooses one or both, each with its own
proved history. The broker RUB result uses eligible nonoverlapping account
components once. It is neither full portfolio P&L nor a profit floor. Never add
its instrument or payout explanations again, sum rates or average different
account periods. A changed account must select its own supported interval rather
than retain another account's inception dates. Private runtime/browser display names are
labels only and never alter source identity, mappings or financial records.
В карточке бумаги «Сверка выплат по месяцам» показывает по каждому привязанному
счёту отдельно купоны и дивиденды после налога. Виден итог журнала, сколько
распределено по всем бумагам, какая часть относится к выбранной бумаге и сколько
осталось без однозначного подтверждения. Один вопрос поясняет остаток. Список
зачислений из выписок объясняет расчёт доходности. Пробел в выписке не отменяет
полученные деньги. Закрытый месяц можно проверить без повторного импорта.

Each account result retains its explicitly linked ИИС/Брокерский type and native
account id as identity metadata, its own period and last valuation date. Missing or ambiguous links
say that the account connection is unconfirmed; equal amounts never choose a
financial account. Instrument and monthly results retain their individual dates.
Account history continues through newer saved months under the
[C7 continuity contract](ARCHITECTURE_AND_CONTRACTS.md#c7-returns-overall);
missing evidence remains a visible gap, independently of Close.
Confirmed cash gifts are external incoming capital for source-account returns,
separate from personal deposits. Their posted date/amount enter the existing
schedule once; gifts are not investment profit and sale proceeds are not a second
contribution. Ordinary source confirmation requires no later classification save.
Unsupported in-kind gifts retain their actual evidence gap rather than invented cash.

Figures and actions lead. Do not present a technical prose wall, repeated
provenance/caveats, a column of account/period codes, or empty blocks. Show known
zero and missing data distinctly; omit irrelevant zero coupon rows for stocks.
Explain a material incompleteness once in plain language, with an actionable
detail only where necessary. Different-method percentages are secondary and
retain method and exact dates. A position is compared by its simple return on
invested purchases (not annualized) and, when the capital-weighted holding period
is at least 365 days, by its annual XIRR (owner decision on #1016). A shorter
holding shows no annual figure and says so once. Position Modified Dietz is not
shown. In «Брокерские счета», a separate statement panel shows the joint Modified
Dietz estimate and money-weighted return over the selected calendar month, or over the
latest closed month alongside lifetime figures. Show dates, account count and coverage.
Keep annualization in the explanation and show independently available rates even if
TWRR cannot be verified. An unavailable estimate never blocks importing or closing.

On Home, «Накопления и результат активов» opens a history ending at the
selected closed month. Compare personal savings and the known contribution
from assets month by month and across the chosen period. Include cashback
and other confirmed non-passive receipts in personal savings. Keep coverage
changes and unexplained differences visible. Only a comparable, fully
explained series can establish when cumulative asset income and revaluation
first exceeded cumulative savings.

In the home bridge, display included passive income, gold revaluation and market
change excluding payouts separately. In the instrument list and detail, a dated
partial statement result may explain a closed position when ordinary P&L is missing.
Identify its commissions and dates. Keep ordinary P&L, rankings and sums unchanged.
Closed positions, including proved full bond redemptions, use the same annual
eligibility rule. Show the holding period from the first purchase to final
disposal; if cash arrives later, distinguish the last included payment date.
Do not extend holding duration to the report date after the position closes.

All exact ISIN groups, including sold instruments and separate account contexts,
remain reachable from Returns. Entering an instrument opens its own exact-ISIN page
over all available account histories; individual account periods, rates and
local gaps remain visible through the existing detail presentation. The instrument list
shows a server-owned paper aggregate with its simple return and eligible annual
XIRR, followed by account rows for papers on multiple accounts. «Стоимость» shows
the open-lot valuation. «В портфеле / Проданные / Все» defaults to «В портфеле»
and uses quantity at valuation; unknown quantity stays visible and is not sold.
The optional «Разложение результата» reveals «Зафиксировано» and «В цене» inside
the result column, keeping the table within 720px content. Selection and breakdown
are retained in the URL and on Back. The instrument card shows both amounts below
the result, with explanations of FIFO cost, received income and remaining value.
Unknown figures show dashes with reasons; a closed position has exactly zero «В цене».
Account dates, explanation and assumptions expand on demand;
unavailable values show a dash and a short review reason. The shared instrument
card also exposes the calculation's assumptions briefly, with expandable details. The default
overview loads visible summaries and identity metadata only; instrument details load on
entry, and credited coupon/dividend events load on disclosure. Known paid income
is shown across included accounts, then by account, ISIN and dated operation,
without adding it again to P&L. Back/Reload preserve context. Capital provides the same entry; accepted
TWRR/XIRR and coverage diagnostics remain in the account details. Accepted account
and portfolio views also show known accepted coupon/dividend net payments by
instrument, independently of unavailable P&L or percentage. Mark their coverage
as partial once, without an estimate label. Gross and withheld tax are separate
explanations; unknown tax stays a dash and is never deducted from net again. All screens use backend `short_name`: one short catalogue/source name, with ISIN
only as a secondary identity. Missing names show «Без названия»; only exact
source/catalogue metadata may name a security, without changing the Owner catalogue.

Deposits are outside this Returns UX package and remain a separate task; their
existing data and independent readers are preserved. Gold shows saved unrealized value and cost-based
percentage with its valuation date, independently of an unavailable realised or
period return. A compact manual BUY/SELL history may be confirmed inside the
existing gold instrument, using its existing monthly price field. It preserves
actual dates, grams, amount/fee basis, completeness and correction history;
supported realized, unrealized and total results remain independently visible.
The gold card labels the clean FIFO parts «Зафиксировано» and «В цене», with
the same explanatory disclosure as securities. Without a saved valuation the
known realized part remains visible and the unrealized part is unknown.
Unknown separate commissions retain an estimate; they are never recorded as zero.
Preview/confirmation records Owner evidence without rewriting CLOSED months or
broker operations. It is not a universal transaction editor, a second price
field or a deposit importer. Use one compact heading and exact quantities without
insignificant trailing zeros. Real Owner entry and visual acceptance remain
separate authorized operations.

The following selected-period capabilities remain on the lazy
`/v2/returns/account` screen; they are not hidden monthly operands in the default.

«Моя доходность» on this same screen selects brokerage, IIS, deposits/savings
and physical gold, all checked initially, over one backend-selected period.
URL/Back/Reload retain membership. Empty selection asks for a category; unknown
data do not uncheck a category or become zero. The first bounded panel shows a
separately labelled source-only partial RUB result and separate actual deposit
interest, with dates, observation coverage and concrete exclusions. It does not
add these different methods. Full basket result/rate and unsupported physical
gold period return remain unavailable; principal increases and current cost gains
are not period income. A unique explicit source-id link selects the mapped catalogue brokerage/IIS
category; this does not assert historical financial membership. An unlinked
account cannot enter either single-category result. Existing account/class detail retains its scope. Exact
capabilities and conservative crossing exclusions are in [C7](ARCHITECTURE_AND_CONTRACTS.md#c7-returns-selected-basket).

`/v2/returns/account` retains explicit selected account/EOD dates and existing
source/accepted URL compatibility. The source-versus-accepted selector is removed
from the ordinary journey; provenance and precise financial basis remain in
explanations rather than being silently switched. CLOSED alone is not numerical
financial acceptance. The selected scope uses its existing producer and refusal
reasons; stale evidence never receives numeric fallback from a different basis.
Refresh, cancellation, errors and Back/Reload retain their selection guarantees.
The full detail still shows interval result/rate, credited coupons/dividends and
available history separately. Unknown values remain unavailable with reasons.

Without an explicit scope, the monthly screen opens the first account with saved
periods; an explicit portfolio URL retains its existing availability. Accounts use
the overview's segmented selector and catalogue names, with a neutral account type
while names load and the native identifier only in the title. The selected period
result leads; nonzero coupons/dividends are secondary and all-history is a link to
the overview. Monthly bars and the ordinary paged month table select the same
period used by instruments and rankings, preserving gaps, signs and zero. A custom
interval remains a secondary action. Known partial amounts are labelled as such,
without claiming a complete account result or inventing a percentage.
Instrument search, type filters, exact header sorting and on-demand trades include
sold securities; the ordinary table starts with ten rows and has no disclosures
or reason codes in its rows. Money uses whole rubles, rates one signed decimal,
and exact precision remains in titles/details. Rankings compare only full
instrument-v2 results with the same dates, method and basis; positive/negative
rows share one zero-based RUB chart. Method and source explanations are secondary.
Conditional bond estimates remain in details. The overview never replaces a
whole-period result with available fragments or calculates financial returns.
Custom intervals keep unavailable account rates explicit while retaining any
independently supported dated instrument results.

Expanding an instrument reuses the shared source detail: personal RUB result for
the displayed interval, remaining quantity and reported value at a visible date,
and actual credited coupons/dividends. Closed positions remain reachable. Dated
buys/sales expose their own prices, units, amounts, NKD, commissions and settlement
dates; payments retain withholding unknowns and source references. Full results,
known components and conditional statement estimates remain distinct. Modified
Dietz is secondary, named with its actual interval and nonannualized units. The
source-history flag does not establish lifetime ownership or move the starting
boundary to the first visible buy.
Source rows without an effective instrument binding appear in a separate
disclosure with account cash, reasons and references. A name match alone does not
make them this instrument's operations; pending trades with a native binding
remain in its history with their uncounted status.

The retired `/v2/capital/performance`, `/v2/capital/monthly-returns`,
`/v2/capital/monthly-result` and `/v2/capital/statement-return` routes replace their
history entry with `/v2/returns`, or its account/instrument context. Internal
links use Returns directly. Explicit `account_id` becomes the existing
`account:<id>` scope; source account, ISIN and selected bond interval survive. A legacy bond-slice URL with no
`bond_period` means **full source history**, not the latest CLOSED month.
For a history longer than 12 months, the selected past month remains visible
in the chart/table after period changes, Back and Reload; cards and top five
use that exact same period. An explicit `month=<id>` resolves the exact CLOSED
report to its calendar boundaries through a read; invalid, missing, repeated or
DRAFT month IDs never substitute the latest report.

The sidebar has one Returns item and one Income/plans item; Month is reached
through the working month plate (12.4). The current parent remains marked on nested
routes and is visually distinguished with a left marker and WCAG AA text contrast.

The overview links to account diagnostics through “Подробнее о данных”.
“Подробнее о данных” on `/v2/returns/account` lazily opens the existing source
confirmation/bond tools or accepted XIRR/TWRR preparation and observed captures.
The separate-statement result and its scenario are a nested disclosure there.
These tools retain their existing explicit identity, currentness, write guards
and financial authority; `diagnostics` can open a disclosure but never a retired page.

The diagnostic bond block in the account details shows each native
account separately: reported quantity/value and their EOD boundary, dated trades
with source price units/NKD/commission, actual coupon rows and source references.
Account, bond and month selection travel in the page URL for Back/Reload. Missing
holdings, values, NKD, gross or tax remain unknown. The server's complete economic
P&L/Modified Dietz are separate from its eligible conditional `statement_estimate`;
the latter is explicitly labelled as an estimate using statement value with
unverified valuation/NKD composition. Known coupon components are not full P&L.
Forecast stays in the existing income view. This read-only presentation grants
no financial position, Apply or Close authority and does not replace the Month
workspace or its existing guards.

<a id="p3-ui_v2_analytics_reconciliation-25"></a>
### Preserved analytics meanings

<a id="p3-ui_v2_analytics_reconciliation-25-2-semantic-guardrails"></a>
#### 2. Semantic guardrails

1. **Monetary result for a reporting month is not XIRR/TWRR or profit earned during that month.** [Dashboard result service and DTO](../backend/src/hermes_finance/services/dashboard.py) combine cash income recorded in the selected month with unrealized result from open-position snapshots. The latter is not the month-over-month change in unrealized result. Keep both components separately labelled; do not rename their displayed sum to "earned this month".
2. Account results and instrument-class results are not identical scopes. Cash events without an instrument can appear by account but not by class. A cash-income-only class has no current market/cost/unrealized evidence; preserve its null values and unavailable total, not invented zeros. Class grouping here is `instrument_type`, not a new Performance asset-class taxonomy. [S3]
3. Capital delta is a change of state, not investment return. Home/Capital already label the distinction; class transfers may change rows without increasing capital. [Home](../frontend/src/ui-v2/UiV2Page.tsx), [Capital](../frontend/src/ui-v2/UiV2CapitalPage.tsx)
4. The exact monetary bridge after external flows is not P&L, "earned" or class/instrument return attribution. Preserve the existing labels, exactness gate, scope, currency and interval. [Performance details](../frontend/src/ui-v2/ReturnsPerformanceDiagnostics.tsx), [Capital](../frontend/src/ui-v2/UiV2CapitalPage.tsx)
5. Allocation/concentration is not class performance. Risk allocation describes denominators, support, holdings and future payout/redemption concentration; #534/#535/#540 own the delivered bounded class-specific rate capability in C7. [Allocation](../frontend/src/ui-v2/UiV2CapitalAllocationPage.tsx), [Performance plan](archive/2026-10-18/docs/performance/PERFORMANCE_UI_V2_PLAN.md)
6. Current v2 Home/Capital and Income planning use latest closed data; historical facts and draft work have separate destinations. D2 below approves not recreating the old global selected-month planning mode, not deleting local factual or workflow context. The new allocation detail has its own local month selector, including drafts; the [Returns report shortcut](#returns-workspace) selects closed months only. [Allocation detail](../frontend/src/ui-v2/UiV2CapitalAllocationPage.tsx), [Returns workspace](#returns-workspace)

<a id="p3-ui_v2_analytics_reconciliation-86"></a>
### Current route, period and scope rules

<a id="p3-ui_v2_analytics_reconciliation-86-5-route--period--scope-contract"></a>
#### 5. Route / period / scope contract


<a id="p3-ui_v2_analytics_reconciliation-86-home-and-capital"></a>
#### Home and Capital

- `/v2` and `/v2/capital` show latest closed data. A newer draft is workflow context, not confirmed financial truth.
- Their current `month`/`step` handling contributes to a legacy return path; it does not select a historical main-data view. Do not pretend otherwise by changing only a link label. [Home](../frontend/src/ui-v2/UiV2Page.tsx), [Capital](../frontend/src/ui-v2/UiV2CapitalPage.tsx)
- Historical closed capital facts live in `/v2/reports/:monthId`; current latest closed is deliberately handled by Home/Capital rather than duplicated in the archive. [Reports](../frontend/src/ui-v2/UiV2ReportPage.tsx)
- Accepted #575, #569 and Performance #531 detail routes remain available. The ordinary Capital page embeds existing allocation/concentration and removes duplicated summary panels; their source calculations and diagnostic destinations are retained. Empty Home/Capital/Income actions lead to native `/v2/close`. All are native `/v2` routes.


<a id="p3-ui_v2_analytics_reconciliation-86-income"></a>
#### Income

- `/v2/income` plans from latest closed. Its `month` selects factual passive-income breakdown, not historical/draft planning, goals or ladder. [Income](../frontend/src/ui-v2/UiV2IncomePage.tsx)
  Its 30-day headline includes the backend's undated deposit-interest estimate
  for the same period. A separate table below the dated/monthly ladder shows
  each deposit estimate, including estimates excluded when dated account interest
  already supplies the forecast. Explain constant balance/rate and unknown payment
  date once; keep dated totals, principal and existing monthly estimates distinct.

- D2 does not overload this parameter or remove legitimate local month/as-of selection in #552 Goals, #553 Tax/IIS, #556 Scenario Lab or #569 risk detail. Those task contracts remain unchanged.


<a id="p3-ui_v2_analytics_reconciliation-86-monetary-result-detail-delivered-by-575"></a>
#### Monetary-result detail

The standalone monthly-result page is retired. Preserve its monetary-result meaning and exact report-ID compatibility in the [Returns workspace](#returns-workspace). [Historical implementation](https://github.com/LTstripes/hermes-finance/blob/a1a60f06f693bd020df58a6d3db2bc2eaf06da29/docs/MASTER_SPEC.md#p3-ui_v2_analytics_reconciliation-86-monetary-result-detail-delivered-by-575).

<a id="p3-ui_v2_analytics_reconciliation-86-allocation-detail-and-iis-writes-delivered"></a>
#### Allocation detail and IIS writes

- [Allocation detail](../frontend/src/ui-v2/UiV2CapitalAllocationPage.tsx) at `/v2/capital/allocation` has a local month selector (closed or draft) and canonical class/account allocation, top positions, payout/redemption concentration, support and exclusions. The [Capital link](../frontend/src/ui-v2/UiV2CapitalPage.tsx) carries the latest closed month; this does not create a global Home/Capital historical mode. Explicit invalid/duplicate month and mismatched response fail closed in this detail.
- [IIS forms](../frontend/src/ui-v2/UiV2IisAccountForms.tsx) are reached through [account catalogs](../frontend/src/ui-v2/UiV2DataCatalogsPage.tsx) with an account identifier. They write the existing profile, contribution and type-A benefit records for the account/tax year, then confirm through fresh reads. The contextual link returns to the Tax/IIS planner. They are not a second tax planner or a reporting-month write model.


<a id="p3-ui_v2_analytics_reconciliation-86-performance"></a>
#### Performance

- Accepted #529 owns exact period/scope/action contracts; accepted #531 supplies the portfolio/account detail now embedded in the [Returns account details](#returns-workspace).
- Accepted #532/#533 supply evidence preparation/capture on the same tree. Canonical CI retains `performance-real-backend.spec.ts`: unavailable -> XIRR-only -> explicitly observed synthetic PRE/POST -> TWRR, correction invalidation and stale-token rejection.
- Historical Performance periods remain required under the accepted Performance scope. D2 does not waive them.
- Bounded class-return API/UI is delivered under C7 C1–C5/no-crossing rules. It does not replace the separate monthly monetary result. Current acceptance/UAT evidence belongs in S2.


<a id="p3-ui_v2_analytics_reconciliation-86-legacy-compatibility"></a>
#### Legacy compatibility

UI v1 was removed in #905. `/v1` and the former legacy paths redirect to their native `/v2` workspaces; there is no retained second interface or legacy escape. A native route must still explain an invalid, deleted or reopened target instead of silently substituting latest closed data. [App routes](../frontend/src/app/App.tsx)


<a id="p3-ui_v2_analytics_reconciliation-86-monthly-close-wiring-accepted-and-integrated-571"></a>
#### Monthly Close navigation and acceptance

In the DRAFT month editor, Assets → Deposits accepts a monthly Alfa savings-account CSV. The owner maps each statement account locally, checks period coverage, compares the calculated closing balance and observed interest with the existing snapshot, and confirms each account separately. The editor reads back the saved deposit before reporting success. The spending diary and income entries are separate.

The optional local [Finance statements skill](../skills/finance-statements/SKILL.md) reviews the available all-account Alfa CSV and monthly Sber payment-account PDF alongside saved spending, deposit snapshots and accepted broker evidence. The owner opens the month, supplies the files and reviews one proposal. The review itself is read-only. It flags possible duplicate expenses, distinguishes returned capital and interest from additional funding, and keeps ambiguous transfers open. Only confirmed changes go through the existing application paths. Broker documents still use their own import. Closed reports stay unchanged.

Current [Close action map](../frontend/src/components/month-close/navigation.ts) defines native paths for every guided action with `monthly-close-v2` origin: editor/general/positions under `/v2/data/months/:monthId`, native payout/freshness tools (retired broker tools follow [C4](ARCHITECTURE_AND_CONTRACTS.md#c4-0016-owner-approved-alfa-baseline-and-broker-mappings-19)), final review/close at `/v2/close`, and next-month management under `/v2/data/months`. [Final-review Edit links](../frontend/src/components/month-close/FinalMonthReview.tsx) use the exact native month/section and return to the same Close step; CLOSED v2 review hides mutation links. [Editor](../frontend/src/ui-v2/UiV2MonthEditorPage.tsx) and [month management](../frontend/src/ui-v2/UiV2MonthsPage.tsx) retain return context, and [v2 Close](../frontend/src/ui-v2/UiV2ClosePage.tsx) validates workflow/final-review/outlook month identity while reusing the backend-owned lifecycle/readiness reads.

Retain real-backend Monthly Close and statement journeys for native navigation, historical archive readback and statement import/apply/readback. Registration of a harness is not a passing run or Owner PASS. D4 owns verification and S owns current status. [Historical integration evidence](https://github.com/LTstripes/hermes-finance/blob/a1a60f06f693bd020df58a6d3db2bc2eaf06da29/docs/MASTER_SPEC.md#p3-ui_v2_analytics_reconciliation-86-monthly-close-wiring-accepted-and-integrated-571).


<a id="p3-ui_v2_analytics_reconciliation-86-6-owner-decisions--recorded-2026-09-26"></a>
#### Accepted analytics scope

The following decisions remain product requirements. [Owner decision and historical provenance](https://github.com/LTstripes/hermes-finance/blob/a1a60f06f693bd020df58a6d3db2bc2eaf06da29/docs/MASTER_SPEC.md#p3-ui_v2_analytics_reconciliation-86-6-owner-decisions--recorded-2026-09-26).

<a id="p3-ui_v2_analytics_reconciliation-86-d1--keep-approved-575-delivered"></a>
#### D1 — preserve monetary result

- Preserve monetary result by account and instrument class in a compact Capital detail, using existing Dashboard API.
- Keep closed historical factual context and separate cash-income/month versus unrealized/snapshot meanings.
- No second XIRR/TWRR implementation, no new financial calculations, no artificial portfolio/class totals.
- Keep this accepted scope; old staging/retirement checkpoints remain historical.


<a id="p3-ui_v2_analytics_reconciliation-86-d2--bounded-global-mode-reduction-approved"></a>
#### D2 — no global historical/draft planning mode

Do not reproduce the old global arbitrary-month selector that moves the entire Dashboard/Analytics/planning picture to an historical period or draft. Consequently there is no requirement to recreate the historical/draft forecast/coverage/ladder as that global dashboard mode.

Preserve:

- latest-closed confirmed Home/Capital/planning;
- closed historical facts in Reports, factual Income history and #575;
- draft editing/readiness/validation in native editor/close;
- existing local month/as-of contracts in Goals, Tax/IIS, Scenario and risk detail;
- historical Performance periods/scopes assigned to its own stream.

This does not authorize deleting stored history, APIs, financial logic, existing routes, or any unrelated capability. No speculative new draft-preview feature is introduced. If an implementation uncovers another missing local fact/action, retain it as a bounded gap rather than treating D2 as permission to drop it.

The bounded UX decisions do not bypass D5 acceptance/integration/release gates.

<a id="p3-performance_ui_v2_contract-34"></a>
### Performance detail, periods, diagnostics and preparation UX

<a id="p3-performance_ui_v2_contract-34-3-информационная-архитектура"></a>
#### 3. Информационная архитектура


<a id="p3-performance_ui_v2_contract-34-31-обзор-capital"></a>
#### 3.1. Обзор Capital

Существующий PerformanceBlock заменяется компактным summary, не дублируется:

- «Доходность за период · TWRR»;
- «Доходность ваших вложений · XIRR, годовых»;
- даты интервала, валюта и вход «Состав расчёта»;
- один основной переход «Подробнее» либо «Проверить данные» по состоянию.

На первом экране максимум две приоритетные причины. Доступная метрика остаётся видимой независимо от другой. Нулевое значение показывается как 0%, убыток со знаком; unavailable не получает зелёный ноль. Денежный bridge убран из ряда процентных KPI и доступен только в деталях с названием «Изменение стоимости после внешних потоков» и оговоркой «Не прибыль и не доходность».


<a id="p3-performance_ui_v2_contract-34-32-delivered-detail-and-preparation-routes"></a>
#### 3.2. Delivered detail and preparation routes

- [Подробности Returns](#returns-workspace): интервал, scope, две метрики, одна таблица по счетам, раскрываемые основания/методика и контекстная проверка данных. Действия доступны только в принятом объёме C6; отсутствие нужной authority сохраняет read-only/UNKNOWN.
- «По счетам / По классам» используют принятые ограниченные class C1–C5/no-crossing правила, без обещания доходности всех классов.

URL-параметры подробностей: `start`, `end` (ISO dates), `scope=portfolio|account:<id>`, `view=accounts|classes`, `diagnostics=performance` для раскрытия. Сервисам по-прежнему передаются их существующие `scope=portfolio|account` и `account_id`; UI не меняет финансовый охват. Это локальный контекст, не глобальные настройки приложения. Открытие account row сохраняет даты. Возврат из проверки восстанавливает тот же контекст.

Отсутствующие start/end допускают документированный дефолт. Частично заданные, повторённые, malformed, одинаковые или перевёрнутые даты — ошибка контекста, не тихая замена. Неизвестный/удалённый счёт и недопустимые scope/account сочетания не заменяются портфелем. Explicit dates, ставшие недоступными после reopen/delete/restore, остаются выбранными с объяснением, а не перескакивают на другой интервал.

`view=classes` использует поддержанный class scope; неподдержанный разрез объясняется как ограничение продукта, а не нехватка данных Owner. Разрешённые переходы задаются enum/параметрами; произвольный redirect URL из данных не выполняется.

Общие маршруты и навигация сохраняют выбранный контекст. Существующие PortfolioCoverageNote и смысл partial subtotal сохраняются.


<a id="p3-performance_ui_v2_contract-34-4-период-и-состав"></a>
#### 4. Период и состав

Дефолт: последний и предыдущий закрытые отчёты с различными однозначными snapshot dates, по порядку отчётных периодов; подпись «Между отчётами» с фактическими датами. При неоднозначности/нехронологичности нет поиска другой удобной пары: предложить ручной выбор. Меньше двух границ — объяснение, без запроса несуществующего интервала.

Ручной выбор двух подтверждённых дат обязателен. Не путать reporting month с snapshot date: снимок за июль может быть датирован августом.

Пресеты 1/3/12 месяцев отсчитываются от показанной конечной snapshot date календарным сдвигом назад: сохраняется номер дня, а для последнего дня месяца сохраняется конец целевого месяца; иначе день ограничивается длиной целевого месяца. «С начала года» требует снимок 31 декабря предыдущего года. «Вся история» выбирает самую раннюю закрытую границу, не первый успешный для solver интервал. Пресет доступен только при однозначном существовании обеих требуемых дат. Нельзя подменять отсутствующую дату соседней, интерполировать или сокращать период для получения available. Пропуск промежуточного месяца не заполняется: достаточность конкретного интервала определяет backend.

Все выбранные даты передаются в canonical API без клиентского пересчёта доходности. Каждая показанная метрика обязана соответствовать запрошенным scope/account/date/currency/units. XIRR annualized, TWRR не annualized. При интервале короче 365 дней рядом с XIRR: «Приведено к году по короткому периоду; это не прогноз». Это presentation warning, не изменение значения/availability.

Состав Performance — исторический, не список текущих active accounts и не весь капитал Home. В текущем availability **нет одного готового поля «вот эти счета исторически включены в расчёт»**. На portfolio scope `scope_membership.account_ids` — это все каталожные счета, для которых проверяется история участия; туда попадает и счёт с цельной историей `include_in_returns=false`. Поэтому этот список, в том числе после вычитания `missing_or_ambiguous_account_ids`, нельзя показывать как состав доходности. `missing_or_ambiguous_account_ids` означает только пробел/неоднозначность истории участия.

Для выбранного интервала текущий авторитетный список счетов, которым нужна **денежная** проверка Performance, — `cash_boundary_coverage.account_ids`: это счета, чья effective-dated history содержит `include_in_returns=true` на пересечении с интервалом. Отдельный `in_kind_boundary_coverage.account_ids` уже и означает только счета, для которых требуется **неденежная** проверка (brokerage/IIS либо счета с position history по принятому сервису). Эти списки нельзя взаимозаменять.

«Состав расчёта» поэтому показывает три разные вещи: (1) счета денежной проверки из `cash_boundary_coverage.account_ids`; (2) отдельный, при наличии, список счетов неденежной проверки из `in_kind_boundary_coverage.account_ids`; (3) состояние проверки истории участия, где `scope_membership.account_ids` — именно проверяемый каталог, а `missing_or_ambiguous_account_ids` — проблемные identity. До появления отдельного canonical included-set нельзя переименовывать membership `account_ids` в «включённые счета». Для названий допустим lookup всех accounts, но не реконструкция membership из имён/текущих флагов. Исчезнувшее название не разрешает подменить identity.

В таблице счетов rates не суммируются и не усредняются. У каждой строки свои final availability/quality при одинаковом запрошенном интервале; доступные отдельные счета не делают итог портфеля доступным. Отсутствие одного ответа не прячется за сообщением «все счета проверены».


<a id="p3-performance_ui_v2_contract-34-5-диагностика-и-приоритеты"></a>
#### 5. Диагностика и приоритеты

Источник причин — точные canonical reason codes плюс подтверждающие вложенные evidence fields. `code.includes("flow")` запрещён для нового mapping. Одному code могут соответствовать несколько подтверждённых причин; без нужных деталей выводится общее честное объяснение, не выдуманные счёт/дата/число операций.

Приоритет summary: (1) некорректный контекст/транспортный сбой, (2) исходные границы и membership, (3) cash/in-kind history/legacy/transfer, (4) наблюдения и валюта, (5) solver/unsupported. Приоритет не удаляет остальных причин из details и не блокирует независимо доступную метрику. Одинаковый blocker группируется между метриками с пометками XIRR/TWRR.

В следующей таблице `NC_` обозначает точный префикс `not_computable_`, а не поиск подстроки. Коды полностью определены в canonical domain/API; будущий неизвестный code получает нейтральный fallback.

| Code + подтверждающее evidence | Человеческий смысл / место проверки | Action и проверка результата |
| --- | --- | --- |
| `NC_opening_valuation_missing`, `NC_closing_valuation_missing`; соответствующая boundary | Нет однозначной подтверждённой оценки на выбранную дату. Не сообщать «месяц отсутствует», если причина может быть неоднозначностью. | Выбрать даты или открыть существующий month ID из boundary. Только после исправления/закрытия перечитать boundary и final metrics. |
| `NC_reporting_month_not_closed`, `NC_snapshot_date_missing`, `NC_unsupported_position_valuation`; component IDs, если есть | Отчёт ещё не закрыт, дата/оценка не подтверждена. | Проверить конкретный отчёт через поддержанный month editor/close. Не закрывать автоматически и не обещать, что одного close достаточно. |
| `NC_scope_membership_history_missing`; missing/ambiguous account IDs | Не подтверждён исторический состав за интервал. | Details показывают scope и счета. Использовать принятый finite membership writer C6; текущий include flag не является исправлением исторической записи. |
| `NC_scope_membership_changed` | Состав менялся; текущий контракт не подтверждает расчёт этого интервала. | Показать имеющееся evidence; допустим явный ручной выбор другого интервала. Не переписывать историю ради расчёта. |
| `NC_scope_cash_unclassified`, `NC_scope_coverage_incomplete`; boundary components | Не подтверждены принадлежность денег или компоненты выбранного scope. | Открыть нужный month/component только при подтверждённом ID; иначе section-level проверка. Не использовать capital-source coverage как замену Performance gate. |
| `NC_external_flows_incomplete` + cash coverage missing IDs | Нет подтверждения полноты истории денежных пересечений у указанных счетов. | #532: известные canonical операции → проверка Owner → явный POST/PATCH cash coverage → новые reads. Отсутствие строк не доказывает нулевую активность. |
| Тот же code + `legacy_unclassified_flow_ids` | Есть legacy операции, которые нельзя автоматически использовать в расчёте. | Показать именно эти записи и canonical crossings. Не удалять legacy evidence и не конвертировать gross/net эвристикой. Отсутствующий safe reconciliation path обозначить отдельно. |
| Тот же code без достаточной детализации | Полнота/классификация внешних потоков не подтверждена; точная причина не локализована. | Read-only details и общая проверка ledger. Не утверждать, что нужно добавить определённое пополнение или просто поставить complete. |
| `NC_transfer_identity_unresolved`, `NC_transfer_reconciliation_incomplete`; flow/link IDs | Перевод не связан/не сверён по существующим правилам. | Canonical accepted transfer-link/evidence path in C6. Общий broker snapshot не является его заменой; никаких residual fees. |
| `NC_transfer_in_transit_unvalued` | Нет принятой оценки денег в пути. | Показать ограничение и имеющиеся факты; не обещать «связать перевод» как гарантированное исправление стоимости в пути. |
| `NC_in_kind_boundary_coverage_unknown`; missing account IDs | Не проверена история неденежных перемещений. | #532: отдельная проверка/явное attestation через существующий in-kind coverage API; не выводить его из cash coverage. |
| `NC_in_kind_movement_unvalued`; known movements | Известно неденежное перемещение, но его стоимость для Performance не подтверждена. | Показать факт и ограничение. Ни complete, ни ввод cash-flow вместо бумаг не снимают его. Новая оценочная семантика вне #532. |
| `NC_valuation_boundary_missing`; flow/group/дата/PRE/POST из evidence | Нет полного подтверждённого наблюдения до/после операции; старое evidence также могло утратить пригодность. | #533 accepted capture: фактическое observation + provenance и current signature. Не утверждать «устарело», если API не отличает это от отсутствия. |
| `NC_valuation_boundary_order_unknown` | Порядок относительно потока/группы не подтверждён. | Только явная принятая relation/group; не сортировка по ID или условное начало дня. Для endpoint flows это может блокировать не только TWRR: следовать final metric reasons. |
| `NC_currency_conversion_incomplete` | Нет принятого перевода в валюту расчёта на нужную дату. | Сообщить неподдержанный historical FX path. Текущий курс/переименование валюты не исправление. |
| `NC_xirr_no_valid_root`, `NC_xirr_root_ambiguity`, `NC_xirr_convergence_failed` | Final XIRR не получен однозначно/надёжно даже при пройденных prerequisites. | Показать ограничение и данные расчёта. Не повторять запись/attestation; не подставлять 0 и не скрывать TWRR. |
| Любой иной final code, включая числовую проблему TWRR | Подтверждённый результат не получен; приложение не умеет подробнее объяснить эту причину. | Безопасные read-only details, raw code только в техническом раскрытии. Не угадывать новую формулу или mutation action. |
| Network/HTTP/DTO mismatch | Проверка не завершилась, это не доказательство неполноты финансов. | Retry чтения; никакой рекомендации править данные или менять scope автоматически. |

Для action различаются: `available` (действие реально реализовано), `requires_reopen`, `not_implemented`, `source_required`, `unsupported`. `source_required` означает, что нужен фактический источник; приложение не может доказать его отсутствие по пустой таблице. «Исторических наблюдений нет» допустимо как подтверждение Owner, а не автоматический диагноз.


<a id="p3-performance_ui_v2_contract-34-6-read-projection--граница-530"></a>
#### 6. Read projection — граница #530

Delivered read-only endpoint: GET `/api/performance/readiness` с теми же `start_date/end_date/scope/account_id`. Он возвращает `schema_version=1`, identity запроса, финальные XIRR/TWRR DTO, существующее evidence и список diagnostics/actions. Это композиция существующих services в одном coherent SQLite read, не второй calculator/availability engine. Сохранить старые endpoints совместимыми. Если Worker доказывает более узкую композицию с теми же guarantees, решение фиксируется Integrator до реализации.

Diagnostic item: стабильный UI diagnostic key, исходные canonical reason codes, affected metrics, только доказанные refs/даты, action kind/params/capability. UI diagnostics keys не становятся новыми финансовыми reason codes. Не включать private paths, raw provider payload, credentials или произвольный executable URL. Capability включается сервером только вместе с поддержанной операцией; frontend не выводит её из слов причины.

Successful prerequisites не заменяют final solver result. Top-level union availability не применяется как общий hide-switch. Финальный процент показывается только при available/exact, непустом value, правильных units/annualized и совпадающей identity. Несогласованный DTO — технический сбой, не вычисленный UI fallback.

Для запроса отдельного счёта не нужны все остальные account solver calls. Таблица допускает отдельные ленивые запросы, но не должна называться атомарной сверкой всего портфеля. Readiness DTO обязан сохранять различие между `membership_checked_account_ids` (источник: `scope_membership.account_ids`), `cash_required_account_ids` (источник: `cash_boundary_coverage.account_ids`) и `in_kind_required_account_ids` (источник: `in_kind_boundary_coverage.account_ids`) либо передавать исходные evidence blocks без переименования. Нельзя создавать `included_account_ids` простым `scope_membership.account_ids - missing_or_ambiguous`: это ошибочно включает исторически исключённые счета. Если #530 захочет добавить отдельный canonical included-set, его семантика должна переиспользовать effective-dated membership selection и получить отдельную contract/test фиксацию, а не выводиться во frontend.

После финансового изменения все затронутые results/diagnostics инвалидируются; новый ответ другой генерации не склеивается со старым. Не требуется новая persisted revision/schema только ради UI.


<a id="p3-performance_ui_v2_contract-34-7-поддержанный-путь-записи--532533"></a>
#### 7. Поддержанный путь записи — #532/#533

#532 сначала использует существующие canonical external flows, cash coverage, in-kind coverage и cash-account linkage, с явным Owner action и действующими guards. Ledger review и attestation раздельны; оба вида coverage нельзя подтвердить одним неявным действием. Кнопка подтверждения не выбрана по умолчанию. Указывать, что остаётся проверить после сохранения.

**Historical membership:** accepted finite interval editor/lifecycle and membership-aware identity are fully specified in C6/C4. Use those supported services and exact stale-state/overlap/CLOSED/atomic invalidation guards; never direct ORM insertion or historical backfill from the current include flag. Saving membership does not confirm cash/in-kind/PRE/POST evidence.

#533 расширяет только принятый capture service: сначала получить реальный target и его current material signature, затем сохранять observation с подписью, прочитанной при начале capture. Нельзя вычислить подпись на сервере только в момент POST и тем самым принять старую форму как новую. Согласовать узкий capture/read-target DTO до кодирования. PRE/POST должны относиться к одной актуальной версии. Частично сохранённая пара остаётся неполной; UI честно показывает, какая сторона сохранена, и не повторяет запись вслепую.

Никаких PRE+flow, интерполяций, копирования month totals как intra-day evidence, вывода completeness из quote refresh. Изменение amount/date/group требует свежих допустимых свидетельств. Старые unbound observations не становятся exact миграцией. #494 уже в базе; не портировать его повторно.

Reopen — отдельное явное действие в существующем owner lifecycle; исторический источник затем проверяется/исправляется и месяц закрывается владельцем заново. По одному клику «Проверить данные» нет reopen/close, provider calls или записи. После ambiguous write outcome — read-back и объяснение, не автоматический retry POST.


<a id="p3-performance_ui_v2_contract-34-8-проверяемые-acceptance-vectors"></a>
#### 8. Проверяемые acceptance vectors

Это specification vectors, **не выполненные runtime-тесты**. Конкретные synthetic fixtures строят Workers в существующих suites. Во всех сравнениях UI получает числа из backend, а не рассчитывает их.

| ID | Вход/действие | Ожидаемый результат |
| --- | --- | --- |
| V01 | Обе final metrics available/exact | Две цифры, XIRR годовых/TWRR за период, одинаковые identity и валюта. |
| V02 | XIRR available, TWRR missing PRE/POST | XIRR виден; одна конкретная TWRR причина и action согласно capability. |
| V03 | XIRR prerequisite available, final root ambiguous | XIRR недоступен с solver explanation; available TWRR сохранён. |
| V04 | Missing cash coverage + legacy IDs | Две доказанные причины, а не сообщение «добавьте одно пополнение». |
| V05 | Пустой ledger, cash coverage unknown | Не 0 flows complete; требуется отдельное явное attestation. |
| V06 | Cash coverage complete, in-kind coverage unknown | XIRR/TWRR не объявляются готовыми; показана независимая причина. |
| V07 | Known in-kind movement unvalued | Complete coverage не превращает движение в оценённое. |
| V08 | Portfolio содержит счёт с цельной историей `include_in_returns=false` и отдельный historical gap; текущий include flag меняется | Исторически исключённый счёт может присутствовать в `scope_membership.account_ids`, но не показывается участником расчёта; денежный состав берётся из `cash_boundary_coverage.account_ids`, gap остаётся отдельным blocker, текущий flag прошлое не лечит. |
| V09 | Нет snapshot на точную дату пресета / duplicate date | Пресет недоступен с объяснением, без соседней даты или shorter window. |
| V10 | Scope/период изменены, поздний старый ответ | Старая цифра не показана как текущая; back/refresh восстанавливает валидный URL. |
| V11 | Reopen/delete/restore затронули выбранную границу | Старый успех скрыт; explicit выбор не заменён последним периодом. |
| V12 | Нулевой/отрицательный backend result | Корректный 0%/знак убытка, не unavailable и не отсутствие текста. |
| V13 | Неизвестный reason / техошибка | Generic limitation либо retry чтения; никаких угаданных writes. |
| V14 | Linked transfer внутри портфеля, account drill-in | Классификация берётся для каждого scope, не переносится из portfolio в account. |
| V15 | PRE capture начат, flow изменён перед POST | Expected signature rejected; form не переподписывается автоматически. |
| V16 | Поддержанные данные проверены и явно сохранены | Read-back показывает оставшиеся blockers либо реальные final metrics; success save не равен success calculation. |
| V17 | Desktop/laptop, keyboard, 200% zoom, длинные названия/причины | Нет горизонтального page overflow; видны даты/units/основной action, раскрытие и возврат с управляемым focus. |
| V18 | Переход между #575 и Performance | Денежный месяц и интервал доходности не смешаны; один экран не подменяет другой. |

<a id="p4"></a>
## 4. Supported source families

The optional local check in the finance-statements skill reads one chosen
directory or the selected YYYY-MM folder under a user-specified root.
It reports statement coverage, gaps, duplicates and changes without moving
files or requiring a particular folder layout for import.

In «Месяц → Выплаты», «Сверить ожидаемые выплаты» opens a read-only comparison
for a draft or a closed month. Show the original forecast, the amount based
on entitlement and the comparable receipt per account and security. Expand
disputed rows first. A change in eligible quantity, a pending credit or
insufficient evidence alone does not indicate an underpayment. Neither the
folder check nor the comparison is a prerequisite for import or Close.

For Alfa coupons the comparison can use the date of record printed in the
accepted XML transfer. Show «Сумма зачисления совпала» when the posted amount
equals the coupon calculated for the eligible quantity and the broker reports
only the net credit. Label this amount «Зачислено» and keep tax verification
separate. Explain conflicting dates or unverified sections in the statement
for the month of record, which can precede the payment month.

Manual persisted facts remain explicit Owner inputs. MyBroker supports the bounded accepted XML family, frozen filename/range/account authority and versioned S1 receipts. H0 is discovery; H1 supplies exact accepted source endpoints; H2 records independently reviewed dated crossings/coverage. None automatically reconstructs a complete ledger.

Alfa PDF supports bounded historical realised payout events. It is not a generic portfolio/price/future-payout importer. Alfa Pro connectivity, current snapshot preview/apply, and reconciliation are retired by [#1036](https://github.com/LTstripes/hermes-finance/issues/1036). Previously accepted broker records remain readable through generic source handling; old snapshot/reconciliation URLs redirect to Data settings. T-Invest is the accepted market quote/future payout provider. MOEX identity/reference proof is bounded and explicit; official bond FACEUNIT proof is not a universal FX engine. C9 owns field-by-field authority, exact units, dates, revision and omission behavior.

Заметки к счёту и бумаге, название счёта и справочные поля можно менять в том
числе после закрытия месяца. Подтверждения операций и разделов сохраняются.
Перед изменением значимой привязки редактор показывает затронутые счета, даты
и виды операций. Правку можно отменить. Если прежнее подтверждение уже снято,
владелец видит причину, проверяет разделы исходной выписки и выбирает повторное
подтверждение той же операции через предпросмотр. Для финансовой правки закрытого
отчёта его нужно явно открыть. Повторного зачисления денег при сверке нет.

After preparing an Alfa depository income-payment PDF, the owner sees confirmed payouts and attention counts. Only exceptions are expanded. Future payouts and expectations outside confirmed coverage are listed separately. Following a successful import the same PDF is compared again without applying changes. A suggested match, including an identical amount on the expected date, remains visible until its full settlement is independently evidenced (C3).


<a id="p5"></a>
## 5. Goals, scenarios and exports

Keep actual, forecast and hypothetical values visibly separate. Passive-income goal progress uses actual C03 eligible CLOSED-month rolling average; forecast shocks do not rewrite it. Goal target dates are deadlines, not evidence of a future trajectory; unchanged current value cannot justify an invented future achievement date. C8 owns formulas, eligibility, support states and scenario matrices.

If C03 includes months after the selected snapshot, the passive-income card
identifies the later observations and avoids dating attainment to the snapshot.
Active capital and passive-income cards show the contribution needed by the
deadline. A trial monthly amount on a card shares the same scenario with its
calculator. Only a supplied amount can give a conditional date or difference
from the required payment. Without a deadline a trial date is still possible.
The inputs remain local to each card for the current report and reset on reload.
The single contribution plan for an active capital or passive-income goal opens
from its card or `/v2/income/goals?month=<report>&goal=<goal>`. It shows the selected-month base and
snapshot, monthly payment (blank differs from zero), first date and explicit
annual return assumption default 0%. Show conditional attainment, small trajectory
chart, deadline payment count, required regular/corrected last payment and difference.
Monthly table and base components are in details. Explain whole-base growth once;
partial base remains partial. Missing base, attained goal, past/absent deadline
and no attainment in 100 years have distinct displays. Actual progress stays separate.
For passive goals, the trial date is an estimate for reaching the required
capital at unchanged observed yield. The chart keeps the capital snapshot
date and labels the C03 history period independently, including later reports
when that history extends past the selected snapshot. The payment and annual
rate are temporary inputs. Unsupported estimates stay unavailable.
C8 owns independent read-only `goal_plan_v1`.

Goals, tax/IIS and scenarios use the Income and plans heading and its shared
month-preserving tabs. Goals show whole rubles and one decimal place for progress;
unsupported goals do not promise an achievement-date forecast. Tax/IIS leads with
the current marginal rate and distance to the next bracket, IIS contributions
and planned benefits for the selected tax year. The salary section retains income YTD.
The account card separates benefit statuses by year from all-time totals. A missing
status differs from an explicitly recorded zero. The control date is owner-entered.
«Годовая сверка» на той же странице открывается отдельно от зарплатного среза.
Владелец выбирает год и конкретный брокерский счёт или ИИС, читает строки
с источниками обоих значений и раскрывает историю версий.
Вычеты здесь показаны за налоговый год, дата поступления указана отдельно.
Годовой отчёт Альфы в XML и справка о доходах Альфы в PDF открываются
для проверки до записи. Владелец подтверждает договор для отчёта ИИС.
Сводный XML по обычным договорам и общая справка Альфы хранятся на
выбранном брокерском счёте. Суммы по агенту не относятся к одному счёту.
Выписки нескольких архивных договоров можно приложить отдельно. Эти счета
остаются вне портфеля. Повтор того же документа не меняет суммы.
Когда совпадает только общий итог, сверка показывает ограничение детализации.
Исчисленный налог в карточке ИИС сам по себе не подтверждает долг.
Ошибочную привязку можно отозвать. Предыдущие версии остаются в истории.
Зачисление вычета сверяется с карточкой ИИС и существующим денежным потоком.
Сверка не создаёт доход, не определяет налог к уплате и не участвует в закрытии.
Если формы документа нет среди поддержанных, владелец вводит реквизит,
источник с номером, строку, период и охват. Для удержания по отдельной выплате
он выбирает подтверждённую PDF или XML выплату и указывает её дату. Ошибку можно исправить или
отозвать с сохранением истории. Из истории можно восстановить строку новой версией. Для смены счёта, года, источника, строки либо
вида факта нужно отозвать ошибочную строку и внести верную.
Расхождение сообщает о разных значениях источников. Сверка не рассчитывает
налог, не подтверждает право на льготу и не исправляет финансовые записи.

Scenario parameters use four radio cards, preset values and a custom input.
Calculation remains explicit; invalid inputs receive an inline error. The result
leads with a server-owned base/scenario pair and any supplied change, followed by
the largest row changes with expansion. Inflation names the future month of its
nominal/real cash-flow comparison. Assumptions and calculation identifiers are
collapsed, and the unchanged JSON export appears only with a current result.
Capital allocation uses the Capital heading and tabs, expands its main sections
initially and omits supported-status badges while retaining material limitations.

Scenario Lab freezes its base and supports only the accepted single-shock families and explicit applicability evidence. Currency tags alone do not authorize FX translation; issuer exposure cannot be guessed from names. Account WHAT-IF uses finite named assumptions under C7. Instrument WHAT-IF is the supported fixed-holding stock scenario; editing prose does not enable bonds or changing-quantity total return.

<a id="p-ai-files"></a>
### Как выбрать отчёт в «Экспорте и копиях»

Сначала сравни дату финансового снимка и период расходов над кнопками.
Приложение предупредит, если они заканчиваются в разные месяцы. При ошибке
чтения выбери «Повторить чтение».

| Что нужно узнать | Что скачать |
| --- | --- |
| Сколько получено, сколько доступно для бюджета, как изменились расходы и капитал | **Ежемесячный анализ**. Итоги, состав портфеля, сверка потоков, обзор облигаций, крупные траты и ограничения. |
| Из каких операций сложился итог, когда куплена бумага и чем подтверждена оценка | **Подробная сверка**. Дополнительно доступны дневник, сделки, партии покупок и справочник с датами проверки полей. |

Для анализа используй два JSON из одного ZIP. Они формируются за одно чтение.
Оба режима учитывают порог проверки облигаций. В обоих можно включить
сравнение с индексом. Если приложение предупреждает, что отчёт скачан без
сравнения, повтори расчёт в «Доходности» и скачай архив снова.
Если доступна только одна часть, скачай её JSON отдельно. Отчёт одного месяца
в Markdown или JSON выбирается независимо от архивов. Перед отправкой файлов
проверь их состав. [Правила сверки полей в паре](ARCHITECTURE_AND_CONTRACTS.md#c10-review-pair).

По каждой позиции видны период результата, выплаты и комиссии с учётом охвата.
В обеих парах неизвестные показатели остаются пустыми с причиной.
«Сохранить жильё» показывает разницу ликвидного капитала и подтверждённого
остатка ипотеки. «Продать по записанной оценке» отдельно показывает цену за
вычетом ипотеки. Точность записи не подтверждает рыночную стоимость.
Обе оценки относятся к одной дате и не учитывают расходы на сделку и налоги. Результат
покупок раскрывает состав результата бумаги, повторно его не прибавляют.

Скачивание не передаёт данные модели. В обоих файлах должны совпадать
номер пары и время формирования. Сравнивай только месяцы из
`pair_scope.comparable_months`, отдельно учитывая охват счетов. В каждом JSON архива есть общая памятка в `pair_scope.guide`. Она указывает число сопоставимых месяцев и выбранный режим истории покупок. Правила чтения финансов находятся в `reading_notes.guide`, а расходов в `notes`. В полной паре
дневник раскрывает суммы, категории и способ оплаты по каждой учтённой
строке и показывает, какие суммы отчёта заменены платежами. Отдельная
выгрузка дневника содержит помесячные итоги и перечень крупных покупок.
Сверка выплат работодателя служит проверкой на стороне расходов. Она не
добавляется к доходу отчёта. В обоих вариантах видны интервалы по банкам.

В аналитике расходов можно уточнить категорию, регулярность, событие и роль
платежа, в том числе за закрытый месяц. Выбор для отдельной строки имеет
приоритет. Для групп и названий выгрузки доступен предпросмотр. Суммы и исходная квитанция
отчёта сохраняются. Принимая дневник нового месяца, пользователь проверяет
неоднозначные совпадения отдельно от классификации. Ипотеку учитывают один
раз с явным различием между платежом и погашением тела кредита.

В очереди крупных и неразобранных трат видны доля разобранной суммы,
остаток, число операций и уже известная стоимость обычной жизни. Можно
начать с покупок, сильнее всего влияющих на остаток. Для нескольких покупок
владелец выбирает одну регулярность, проверяет состав, сумму и будущий
остаток, исключает лишние строки и подтверждает выбор. Разметка добровольна.
Неизвестные траты по-прежнему ограничивают сравнение обычных расходов.

В результате бумаги разделены уже поставленная часть и ожидающая сделка.
Если оплата и поставка пересекли границу периода в разное время, пользователь
видит причину ограничения. Доказанное закрытие позиции означает нулевую
стоимость на соответствующую дату. Для одной бумаги на разных счетах
складываются только сопоставимые денежные суммы.

У оценки золота видны дата цены и период подтверждённой истории. Для акций
стоимость единицы, рассчитанная из позиции, подписана отдельно. У облигации
показаны причины, по которым нельзя рассчитать доходность к погашению или
оферте. Досрочное напоминание о проверке рейтинга при снижении сопоставимой
цены можно включить по выбранному порогу. Справочник обновляет владелец.
Карточка и обе пары используют выбор в текущем браузере. Они различают
выключенный и недоступный порог, пропуск проверки, снижение ниже порога и
повод сверить рейтинг. Прогноз относится к тому же выпуску или эмитенту,
что и рейтинг. Срок агентства и квартальную проверку владелец видит отдельно.

В обеих парах можно сверить выплаты банка с записями о кэшбэке в обе стороны.
Возвраты покупок исключаются из кандидатов. Расшифровка денег по брокерским
счетам объясняет состав внешнего потока и комиссии. При совпадении счетов,
дат и оценок видна связь результата по выпискам с остатком сверки капитала.
Краткая пара отдельно показывает покупки, продажи, поставки и доказанные
закрытия за месяц. Срок расчёта за историю сохраняется рядом с результатом.
Эти пояснения не добавляют условий импорта или закрытия месяца.

For the optional bond rating reminder, compare two explicit current prices
from Alfa investment reports when the standard comparison lacks a dated price.
On the files page the owner may check an original investment PDF against the
already saved XML for a closed month and confirm the evidence. A price gap
leaves the reminder unavailable. No new evidence is required to import or
close a month. The comparison changes neither holdings nor investment results.

The financial report uses format `3.32.0` or `3.33.0` with a selected benchmark.
Both [ZIP modes](#p-ai-files) use the same financial calculations. The full
version includes FIFO lots and the detailed reference. The separate financial
JSON endpoint remains available when the diary is absent.
Report size depends on the history and may exceed a model's context.
Its optional `instrument_reference_data` section reuses saved reference cards
for instruments found in the report's historical position snapshots, including
sold instruments. It carries provider observation and save dates separately
from the financial period, preserves per-group, per-field and whole-event
freshness, event coverage and limitations, and omits provider UIDs. It never
refreshes T‑Invest. Previous v3.4.0 files remain valid under their unchanged schema.
The separate `capital_flow_twrr` section provides the existing exact period return for the
portfolio and each catalogue account between the selected and previous closed snapshots.
Both AI pairs include Portfolio's statement calendar by linked account and together.
Year-to-date, quarterly and monthly rows distinguish estimated daily TWRR, period
XIRR and Modified Dietz. A separate exact TWRR column appears for a linked
account or the full set of selected brokerage accounts and IIS when every
participant has verified continuous, flow-free intervals. Combine their
observed RUB endpoints. Require every constituent month and every join per
account. The calendar lets the owner review a continuous interval once, inspect
XML and PDF differences, choose the settlement basis and withdraw the decision.
The monthly page shows statement performance alongside the liquid portfolio's
own historical membership, coverage and preparation actions. A statement
decision changes neither the historical scope nor any closed month.
Available results remain visible when an intermediate
price is missing. The monthly stock and bond price contributions identify whether
they reconcile with the market step or are available only for comparison.
Accounts frozen or closed later retain their historical period result.
Each value includes its availability, dates via the shared window, currency and
percentage-point unit. Missing evidence has its own explanation for each scope.
The monthly capital bridge uses the same comparison as «Капитал». Actual
passive income is shown for reference beside the bridge. The returns summary
lists the known result per source account, annual XIRR and the selected
closed-month TWRR with their own units and dates.
The report lists observed executions by execution date, including securities
fully sold during the month. Position changes compare consecutive month-end
snapshots. The concentration ranking adds valuations of the exact same
instrument across accounts and uses liquid assets before debt as its denominator.
Total net worth adds supported property equity to net liquid capital for the
same date, subject to evidence that mortgage and liquid liabilities are disjoint.
Security names and account types (ИИС / Брокерский) accompany file-local refs;
unmapped accounts are labelled explicitly without exposing account numbers.
Closed positions, dated actual coupons/dividends/redemptions and gold histories
and saved snapshots remain visible independently of current holdings. The ISIN
summary projects ready backend metrics for a single source account, retaining
each account's own dates. Missing combined purchases, sales, current value,
redemptions, payouts and total result remain unknown with their per-account
values. Source analyses are read in account batches, without loading every
instrument card during export.
Purchase percentages identify the simple price result on purchase cost, their
dates and nonannualized basis. Position Modified Dietz is omitted; position simple
return and XIRR are copied from the backend, and an unproved realized/unrealized
split is not inferred. A proved closed
position with a supported result carries its realized result. Unknown portfolio
cost basis stays unknown, while an explicit zero stays zero.
[C7](ARCHITECTURE_AND_CONTRACTS.md#c7) owns the source-return meaning and
[C10](ARCHITECTURE_AND_CONTRACTS.md#c10-ai_financial_review-1) owns the export contract.

By the Owner decision of 2026-11-08, Finance UI is the sole API consumer; external
clients and scripts do not use these AI exports. Older financial-review generation
and its unsuffixed GET are retired. AI Analysis Bundle serves as an internal data source.
Its annual, trailing twelve-month and all-history income summaries are available
under income_summary in both financial reviews. No separate download is offered.
Schemas and v2 reference expansion remain available to read and validate already
saved files; historical file compatibility does not enable old-format generation.

Portfolio Review Package is an internal source for AI Financial Review. It has
no standalone preview, profile selector, download or public API. Saved packages
remain readable under their original schema.

Monthly reports, AI Analysis Bundle, AI Financial Review and saved portfolio packages retain decimal precision, units, nullable values, coverage, reason codes and independent format versions. AI analysis bundle format is `1.5.0`, independent of app release version. Consumer limitations travel with the values; an export incapable of representing partial coverage must not assert complete capital or exact returns. C10 contains the full human-readable contracts; the retained machine schemas/examples remain at their existing paths.

<a id="p6"></a>
## 6. Desktop UX

The primary interface is `/` (UI v2); `/v2` is a valid alias. Retired `/v1` and legacy routes redirect to their native `/v2` workspaces, and no previous-interface link or fallback remains. Failed lazy loading offers a page reload to retry. Preserve period/scope context, browser Back, selected account identity, visible keyboard focus and Russian number/date formatting. Use desktop widths appropriate to the acceptance contract (normally about 1280–1440 px), practical zoom and keyboard coverage; phone widths are not an Owner UAT requirement.

Every read has explicit loading/error/empty/partial states. Failed or stale refresh hides the previous success/export. A mutation cannot erase input typed while the request was in flight. ACK is not saved-state proof; independent GET must agree with the intended create/update/delete, exact entity/month and current dependency identity. Dirty form navigation warns; CLOSED is clearly read-only until explicit Reopen. Restore invalidates stale pre-restore selection and pending confirmations. D3 owns implementation mechanics and C1 the native editor protocol.

<a id="p6-master_spec-1152"></a>
### Desktop formatting and states

<a id="p6-master_spec-1152-12-uxui-требования"></a>
#### 12. UX/UI требования


<a id="p6-master_spec-1152-121-визуальный-стиль"></a>
#### 12.1. Визуальный стиль

- чистый современный дашборд;
- светлая тема по умолчанию;
- нейтральная палитра;
- один акцентный цвет;
- красный только для отрицательных значений и предупреждений;
- зелёный только для положительной динамики;
- крупные числа с понятными подписями;
- графики в меру;
- без визуального стиля торгового терминала.


<a id="p6-master_spec-1152-122-форматирование"></a>
#### 12.2. Форматирование

- рубли: `1 234 567 ₽`;
- проценты для отображения: один знак после запятой, без пробела перед `%`, HALF_UP; доходность может иметь знак, ненулевая доля меньше 0,1% — `<0,1%`. Ставки, введённые владельцем, сохраняют до двух знаков;
- даты: `ДД.ММ.ГГГГ`;
- месяц: `Июль 2026`;
- отрицательные значения — заметно, но без кричащего интерфейса;
- известный ноль показываем числом, например `0 ₽`. Прочерк в суммах означает отсутствие данных. Если показатель к позиции не относится, пишем «Не применимо».


<a id="p6-master_spec-1152-123-состояния-интерфейса"></a>
#### 12.3. Состояния интерфейса

Обязательны:

- загрузка;
- пустой список;
- ошибка;
- несохранённые изменения;
- подтверждение удаления;
- предупреждение о неполных данных;
- предупреждение, что точная доходность пока недоступна.

[DataStatus](../frontend/src/ui-v2/DataStatus.tsx) собирает пояснения к блоку
в одну раскрываемую строку. В таблицах результата `*` отмечает известную часть,
`≈` — оценку с допущениями. Оба признака могут относиться к одной сумме,
включая нулевую. Обозначения и причины читаются без различения цветов.
Раскрыть строку можно клавишами Enter и Пробел, щелчком или касанием.
На экране налогов совпадающие ограничения показываются один раз. В сценарии
различаем нулевое изменение при отсутствии подходящих позиций, неизвестную
валюту и невозможность пересчёта.


<a id="p6-master_spec-1152-124-навигация"></a>
#### 12.4. Навигация

[UiV2Shell](../frontend/src/ui-v2/UiV2Shell.tsx) определяет активный раздел по адресу.
Внутри разделов до замены каждого экрана доступен действующий сценарий.

| Раздел | Адреса и переходы |
| --- | --- |
| Обзор | `/` и `/v2` открывают сводку последнего закрытого месяца. Выбор графика, периода, месяца разбора и инструмента сохраняется в адресе. |
| Портфель | «Состав» на `/v2/capital`, «Изменение» на `/v2/capital#capital-change-title`. Детали распределения доступны на `/v2/capital/allocation`. Параметр `month` задаёт идентификатор отчёта. |
| Портфель → Доходность | `/v2/returns` или `/v2/returns?view=results&month=91&months=12`. Параметр `months` принимает 1, 3 или 12. Позицию задаёт `instrument`, фильтры задают `account` и `asset_class`. Сохранены `view=overview`, `view=portfolio`, история `/v2/returns/account`, прежние прямые входы по месяцу и счёту и возврат из `/v2/returns/instrument/:isin`. |
| Доходы | `/v2/income` и его подразделы сохраняют планы, цели, ИИС и сценарии. Выплаты остаются на `/v2/data/payouts`. |
| Расходы | «Месяц» в `/v2/spending` и «Разбор» в `/v2/spending/analysis` сохраняют календарный период. Подушка и импорт доступны по прежним адресам. |
| Настройки | `/v2/data/overview` и страницы данных в `/v2/data`, включая источники, справочники, файлы, копии и приложение. Старая ссылка `/v2/spending/rules` открывает `/v2/data/rules` с теми же параметрами и якорем. |

Под меню отдельно доступны рабочий месяц (`/v2/close`), «Все месяцы» (`/v2/reports`),
обновление и переключение темы. Ссылки на отчёт `/v2/reports/:monthId` и редактор
`/v2/data/months` сохраняют выбранный месяц. Переход с несохранёнными изменениями
проходит через защиту редактора. Обновление применяет правила текущего экрана.
На экране с собственным управлением загрузкой «Обновить месяц» перечитывает только плашку.

Рабочий месяц — новейший черновик после последнего закрытого отчёта, иначе этот
отчёт. [UiV2MonthPlate](../frontend/src/ui-v2/UiV2MonthPlate.tsx) берёт состояние
и оба числа прогресса из `GET /api/months/working-status` или проверенного чек-листа
рабочего месяца в редакторе. Закрытый месяц показывает дату снимка. Шаг засчитан
при состоянии «заполнено», комментарий учитывается по заполненности, шаг закрытия
исключён. Условия закрытия проверяются отдельно. В разделе «Обзор» кнопка «Продолжить» ведёт
к рекомендованному сервером шагу только при совпадении черновика и снимка.
При отсутствии достоверного ответа остаётся вход в месяц без вымышленного прогресса.

Если выбор месяца относится ко всей странице, его место справа от заголовка
в [ReportHeader](../frontend/src/ui-v2/ReportMonthSelect.tsx). Каждый экран
передаёт доступные даты и правила перехода в `ReportMonthSelect`. Черновик
доступен только на тех экранах, где он допускается. Длинный список
прокручивается в пределах окна. У разбивки дохода, экспорта и загрузки
расходов свой месяц рядом с соответствующим действием. Выбор периода
сохраняет рабочий месяц в боковой панели. Кнопка «Наверх» занимает отдельное
место под меню и возвращает фокус в основную область.

[ClosedReportTitle](../frontend/src/ui-v2/ClosedReportTitle.tsx) получает последний
подтверждённый закрытый месяц для Обзора и планирования доходов. Показывает
месяц, состояние и дату снимка. Плашка черновика эти данные не меняет. Свой период
выбирают фактическая разбивка дохода, портфель, распределение и архив.
[UiV2Tabs](../frontend/src/ui-v2/UiV2Tabs.tsx) принимает адрес и активность каждой
вкладки. Внутри раздела переносит `month` со всеми значениями. Для точной ссылки
с собственными параметрами и якорем передают `inheritMonth={false}`. Контекст
счёта, периода, ISIN и обратный адрес формирует исходный экран.

[Segmented](../frontend/src/ui-v2/SelectionIndicator.tsx) принимает обычные кнопки
с `aria-pressed`. Выбором и запросами управляет страница. Подсветка реагирует за
145 мс, индикатор вкладки или периода и появление содержимого — за 220 мс.
[ChartSelection](../frontend/src/components/charts/ChartSelection.tsx) получает
отметки со стабильным ключом, подписью, содержимым подсказки и деталями.
Для собственных кнопок графика доступны `useChartSelection` и `ChartTip`.
Наведение и стрелки обновляют значение сразу. Подсветка столбца, приглушение
соседних значений и появление подсказки занимают 145 мс. Подсказка движется за 400 мс
с `ease`. Повтор меняет цель перехода. Просмотр не меняет шкалу, среднее, выбор
или данные и не запускает запрос. Пропуски отличаются от нулей. Enter и касание
открывают детали или выбирают период разбивки.
[SidePanel](../frontend/src/components/ui/SidePanel.tsx) принимает `title`, `open`
и `onClose`, открывается за 245 мс и закрывается за 155 мс. Escape закрывает
подсказку или панель, после панели восстанавливаются фокус и прокрутка.
При `prefers-reduced-motion: reduce` все действия доступны без движения.
Светлая и тёмная темы используют общие стили. До выбора пользователя действует
тема системы. Знак суммы и неполнота различимы по тексту.

Страница «Месяц» без открытого раздела — итог и чек-лист. Сверху четыре факта
месяца: ликвидный капитал, пассивный доход, обязательные расходы и покрытие
расходов, все из backend. Ниже разделы месяца в порядке работы: личные данные,
выписки перед зависящими от них позициями и выплатами, комментарий. У раздела есть
состояние («заполнено», «требует решения», «не заполнено», «необязательно») и
ключевая цифра; пустой раздел показывает прочерк, а не ноль. «Требует решения»
значит, что к разделу относится предупреждение или блокер готовности закрытия.
В черновике фильтр «Только незавершённые» оставляет в этом же списке шаги
со статусами «не заполнено» и «требует решения». Переход к итоговой проверке
остаётся доступен. Пока читаются файлы, число ещё не показывается.
При частичном охвате капитала или его изменения в черновике не показывать
неполную разницу как итог месяца. Известная сумма и пассивный доход сохраняются.
Справа список обязательных расходов, его итог равен показателю сверху; прочие
расходы названы отдельно. Закрытие — единственное главное действие, оно ведёт в
итоговую проверку. Открытый раздел показывает компактную полосу всех разделов.
Данные приходят из блока `checklist` ответа `close-workflow` на этой странице.
Счёт «Готово N из 9» в нём считается по тому же правилу, что и на плашке.

Открытый месяц с состоянием «не заполнено» у шага «Брокерские выписки»
показывает неполный черновик: капитал без дельты и с подписью «неполный · без
брокерских счетов», пассивный доход и покрытие расходов — прочерком до загрузки
выписок. Это же условие действует в итоговой проверке и скрывает показатели
покрытия в панели долгов. Состояние «требует решения» и отсутствие чек-листа
не заменяют условие пустого шага. Карточка закрытия и начало итоговой проверки
объясняют неполноту капитала; действие закрытия вторичное, с прежними проверками
и подтверждением. Полоса готовности использует счёт «Готово N из 9».
Справа на открытом обзоре сначала идут шаги, требующие решения, затем пустые;
показываются первые три, а ссылка «и ещё N» ведёт к чек-листу. Замечания о позициях доступны в самой панели
из того же источника, что и в итоговой проверке. «Открыть заново» доступно для
закрытого месяца в меню «⋯» шапки.

В закрытом месяце обзор не показывает прогресс закрытия и замечания у каждого
шага. Отметка ✓ остаётся только у разделов со статусом «Готово»; замечание получает
нейтральную отметку, пустой раздел — без отметки. Если файлы выписок сохранены,
но финансовые данные ещё не приняты в месяц, обзор объясняет это отдельно и не
называет выписки незагруженными. Счётчики блокеров и предупреждений
используют точные дедуплицированные списки чек-листа. Единственный счётчик
«Закрыт с замечаниями: N» внизу использует тот же список замечаний, что «Итоги»,
со ссылкой «Итоги и замечания». Суммы обзора —
целые рубли, точные копейки доступны в подсказках; малая ненулевая сумма не
округляется в ноль. Колонки позиций определяются отдельно для каждого счёта:
группа без цен и результата показывает инструмент, количество, стоимость и
долю. Источник назван у группы; тикер и ISIN — в подсказке имени. Закрытый месяц
не показывает предпросмотр котировок. Скрыть как пустой можно только вклад
с нулевыми остатком, прогнозом и полученными процентами. Фактические проценты
при погашении всегда видны. Итоги внизу таблицы включают и свёрнутые строки.

Зарплата в месяце, отчёте, доходах и налоговом плане различает записанные
начисление, удержание и сумму на руки, фактические зачисления и расчёт налога.
Совпадение с банком подтверждает сумму на руки. Расхождение остальных полей
видно рядом с оценкой. Исправление других доходов сохраняет прежнее удержание.

На «Обзоре» три показателя переключают общий график. «Ликвидный капитал»
показывает итог последнего закрытого отчёта и изменение в рублях и процентах
к предыдущему закрытому отчёту. «Доход в месяц» показывает среднее и долю
пассивного дохода, «Пассивный доход» — среднее и факт за последний месяц.
Средние за 12 календарных месяцев приходят из C8 с фактическим числом месяцев
наблюдений для каждого показателя. Пропуски не считаются нулями.
Период графика выбирается независимо — 3 месяца, 12 месяцев или вся история.
У графика капитала пропуски разрывают линию. Нажатие на точку или выбор с
клавиатуры меняет месяц в строке накоплений, вклада активов и необъяснённого
остатка. Для разбивки нужны снимки на конец двух соседних месяцев.

«Разбор» открывает начальный и конечный капитал, обязательства при их наличии,
сверку и переходы к счетам. Для последнего изменения доступны классы активов
и связанные пары. При наличии сверки с дневником можно переключиться между
«По отчёту» и «С дневником». По умолчанию показан отчёт. С дневником
меняются объяснение накоплений, потока месяца и остатка. Капитал на обе даты,
пассивный доход и закрытый отчёт сохраняются. Разница оценки показана отдельно.
Неполные и оценочные суммы сопровождаются пояснениями.

«Результат инвестиций» показывает известную часть результата по инструментам
за последний закрытый месяц или 12 месяцев. Итог, выплаты и изменение цены
раскрываются за один и тот же период. «Вклад по классам» показывает суммы
по бумагам, процентам по вкладам и золоту с точностью до копейки. Выплаты уже
учтены. Признаки неполноты, оценки и пропусков объясняются вместе.

В «Доходности» таблица, ставки и помесячный график сохраняют выбранные счёт,
период и классы активов. При переходе из «Состава» уже полученные суммы
видны, пока догружается график. При смене выбора запоздавший ответ по
предыдущему счёту не подменяет текущие данные. Годовая ставка бумаги
относится к её сроку владения на конкретном счёте.

Если изменение цены недоступно, «Обзор» и «Портфель» называют известную
сумму выплатами за доступные даты. Частичный итог с известной переоценкой
помечается отдельно. В разборе видны суммы купонов и дивидендов по выпискам,
подтверждённые зачисления и проценты из закрытых отчётов по вкладам.
Для каждого источника указаны границы записей и число месяцев с записями.
У одной бумаги доступны даты, суммы и подтверждения по счетам. В карточке
за историю владения счётчик и сумма выплат соответствуют показанным строкам.
Разница с расчётом за историю видна до копейки.

Счётчики над рейтингом открывают в «Портфеле» строки за тот же отчёт и период
по знаку известной суммы, включая ноль, либо строки без оценки. Единица
подсчёта совпадает с таблицей «Доходность». Для одной бумаги доступны её
счета. Переход из разбора бумаги в «Портфель» сохраняет выбранный инструмент
и период. API отдаёт до двух сопоставимых положительных и двух отрицательных
вкладов наибольшей величины и сумму остальных известных строк. Если рейтинг
пуст, «Показать известные суммы» открывает все известные строки, включая
частичные, оценочные и нулевые. При отсутствии оценок такой ссылки нет.
Возврат восстанавливает выбор и позицию на странице. У вклада активов в
изменение капитала и у результата инвестиций разный охват. Складывать их нельзя.

Справа видны фактическая зарплата, премии и выплаты месяца в составе денежного
дохода без подстановок, распределения премий и переоценки активов. Прочие
поступления показаны отдельно в подробностях C8. Расходы сравниваются со средним
только при сопоставимости. Доступны переходы в расходы, календарь, план
и к целям по капиталу и пассивному доходу. Страница не загружает календарь выплат.
Обзорные суммы округлены до рублей, точные значения доступны в подсказках
и подробностях.

---

<a id="p6-030-55"></a>
### Action hierarchy, progressive disclosure and fact/forecast states

В «Обзоре» и «Доходах» среднее в месяц, средний пассивный доход и его доля
читаются из общего окна `rolling_12` последнего закрытого отчёта. Для каждого
среднего указан фактический охват календарного окна, например «4 из 12 мес.».
Из «Обзора» можно перейти к разбору доходов за тот же отчётный месяц.

На основном графике «Доходов» показаны фактическая зарплата, полученная премия
и пассивный доход. Разбор месяца сохраняет фактический итог и отдельно прочие
поступления. Пропуски не заменяются нулями. Для обязательных расходов и целей
действует C03, до 12 подходящих закрытых отчётов. При пропусках этот период
может быть длиннее 12 календарных месяцев.

В раскрываемом расчёте среднего доступны календарный год, 12 месяцев и вся
история. При совпадении итогов с начала года и за 12 месяцев сумма показана
один раз. Штриховка, легенда и текст подсказки различают фактическую зарплату,
оценку и распределённую премию. Среднее обозначено пунктиром. Текущий уровень
и пояснения к выбранному окну остаются под графиком. Суммы, средние и доли
приходят из API общего дохода. Норма сбережений в этот расчёт не входит.

<a id="p6-030-55-1-ux-contract-03"></a>
#### UX principles


<a id="p6-030-55-11-основной-принцип"></a>
#### 1.1 Основной принцип

По умолчанию интерфейс показывает:

1. результат;
2. контекст, необходимый для правильной интерпретации результата;
3. одно главное следующее действие.

Методология, API/backend terminology, диагностические поля и редкие действия не должны постоянно занимать первый уровень интерфейса.


<a id="p6-030-55-12-action-hierarchy"></a>
#### 1.2 Action hierarchy

- В одной визуальной области должна быть не более одной явной primary action.
- Secondary actions остаются видимыми только когда используются регулярно.
- Редкие действия уходят в `…` / overflow menu.
- Destructive actions по умолчанию не конкурируют с primary; они живут в overflow/menu/dialog и требуют confirm там, где действие необратимо.
- `Обновить` не является визуальной primary action, если данные обычно загружаются автоматически.
- Calculated/read-only value не маскируется под editable input без необходимости.


<a id="p6-030-55-13-progressive-disclosure"></a>
#### 1.3 Progressive disclosure

Три уровня пояснений:

- **всегда видно** — только информация, без которой пользователь может неверно понять цифру или выполнить опасное действие;
- **`ⓘ` tooltip/popover** — короткое объяснение метрики, неполного окна, причины недоступного прогноза, lock-state;
- **`Подробнее` / `<details>`** — длинная методология, composition rules, технические подробности.

User-facing основной поток не должен содержать ссылки вида `MASTER_SPEC §...`, endpoint names (`/api/...`), storage names (`income_type=...`) и слова `backend` как объяснение поведения. Такие детали допустимы только в Diagnostics/technical details.

Тексты reason codes и ссылки на доступное исправление берутся из единого frontend-словаря `lib/reasonCopy.ts` с контекстом месяца, счёта и инструмента. Неизвестная причина отображается как «Значение сейчас недоступно»; сырой код остаётся только в диагностике/«Подробностях». «Исправить» показывается лишь при доступном действии. Перевод не меняет доступность расчёта и серьёзность причины.


<a id="p6-030-55-14-fact--forecast--goal"></a>
#### 1.4 Fact / Forecast / Goal

Единый визуальный язык по всему приложению:

- **Fact / Факт** — solid и самый контрастный data series/state;
- **Forecast / Прогноз** — визуально вторичный, dashed/amber или эквивалентный стиль, никогда не выглядит как уже полученный результат;
- **Goal / Цель** — reference/target marker, не data series факта;
- **incomplete history** — muted indicator + help, а не большой warning, если действие пользователя не требуется.

Цель passive income показывает current value только по принятому контракту 0.2: rolling average фактического net passive income по CLOSED месяцам. Forecast остаётся отдельной метрикой.


<a id="p6-030-55-15-state-model"></a>
#### 1.5 State model

| State | Presentation |
|---|---|
| Error, операция невозможна | persistent red alert + recovery action, если есть |
| Warning, требуется решение пользователя | persistent amber alert |
| Неполные данные, но интерфейс корректен | muted badge / `ⓘ` / concise note |
| Empty | короткое объяснение + максимум один основной CTA |
| Closed / locked | статус в sticky header + read-only presentation; длинное постоянное объяснение не требуется |
| Success | короткий transient feedback/toast там, где это возможно |
| Technical diagnostics | Settings → Diagnostics / раскрываемые technical details |

<a id="p6-030-owner-review-2026-08-12-24"></a>
### Desktop density and formatting rules

<a id="p6-030-owner-review-2026-08-12-24-r03-14a--единое-форматирование-чисел"></a>
#### Formatting consistency

- Use the shared formatter for displayed money and quantities; group digits with non-breaking spaces.
- Do not leave user-facing raw values such as `123456` where `123 456` is expected. Editable inputs stay raw and parseable.
- Apply the same conventions to Home, Capital, months/editor, goals, accounts, settings, badges, totals, table cells, tooltips and chart labels.
- Presentation only: no frontend financial arithmetic.

<a id="p6-030-owner-review-2026-08-12-24-r03-14b--month--positions-densityaction-hierarchy"></a>
#### Month positions density

- Keep `price_date` in the data contract; default new and edited positions to the month snapshot date.
- On the first table level, hide a price date equal to the snapshot date; keep a differing date and the price source in secondary detail, except where the source/deviation is genuinely important for interpretation and must stay prominent.
- Label average cost as the average acquisition price per unit: a saved input snapshot, not a reconstructed trade average.
- Market value, cost and unrealized result remain backend-calculated.
- Keep one visible row action, `Изменить`; destructive `Удалить` belongs in overflow with confirmation.
- Keep NKD and price metadata available without widening every row. Use a dialog/drawer or compact edit form where that reads better.

<a id="p6-030-owner-review-2026-08-12-24-r03-14c--month--debtsproperty-density"></a>
#### Month debts and property density

- Keep only the columns needed for quick reading; show `В ликвидном капитале` as compact state/detail unless the value is non-standard.
- Move destructive delete out of permanent visual competition into overflow/compact actions.
- Property value, mortgage and payment must read without colliding with actions.
- Do not change debt/property formulas or include semantics.

<a id="p6-030-owner-review-2026-08-12-24-r03-14d--goals-card-width"></a>
#### Goals card width

- Active secondary goal cards should use available width rather than staying artificially narrow; prefer full-width/adaptive cards or a grid with a sensible minimum width.
- Keep `Сейчас / Цель / Осталось` on one readable line where the viewport allows, without aggressive wrapping of monetary values.
- Preserve the main/secondary visual hierarchy.

Desktop acceptance for these rules: readable at 1366/1024, a clean 760 fallback, keyboard/focus/menu behavior preserved, formatter and key presentation paths keep their regression tests, 760 remains single-column, and no financial calculation changes.


<a id="p-statement-returns"></a>
### Подтверждённые вводы, выводы и точная доходность выбранного состава (#1431, #1432)

**Какой показатель смотреть.** Для брокерского счёта и ИИС за один месяц выбери
«Общий портфель» и нужные даты. В блоке «Брокерские счета и ИИС по выпискам»
перейди в календарь по ссылке «Сверить счета по выпискам в календаре».
Дневная TWRR оценивает доходность за выбранный период по ценам закрытия.
Для проверки точной ставки без внешних движений сверь участие и границы
каждого счёта. Если оценки XML и PDF различаются, проверь поставку и основание
выбора XML. При сомнении оставь период без подтверждения.

Перевод между своими счетами пересекает границы обоих счетов. Для проверки
отсутствия движений по выпискам это важно даже при неизменной общей сумме.
В блоке «Ликвидный капитал по составу за период» роль перевода зависит
от того, какие счета участвовали на дату движения. Подтверждение по выпискам не меняет
исторический состав портфеля.

Сверка в подробностях доходности работает по сохранённым документам. За каждый календарный
месяц она показывает принятые операции, другую сторону возможного перевода, неподтверждённые
строки, пробелы в документах и расхождения денежного остатка. Выписка подтверждает зачисление
на счёт. Для портфеля дополнительно нужны состав на дату перевода и подтверждённая роль второй
стороны. Совпадение сумм, направление денег на инвестиции в бюджете и брокерский бонус не
подтверждают новый капитал владельца. Внутренний перевод меняет остатки отдельных счетов.

Владелец выбирает интервал между снимками и видит историю всех счетов, включая скрытые.
Общее подтверждение состава заполняет только пробелы за указанные даты. Смена состава,
пересечение подтверждений или конфликт требуют проверки отдельного счёта. Денежная
полнота, отсутствие вводов и выводов, неденежные перемещения подтверждаются отдельно.
Неизвестная сумма остаётся прочерком. Подготовка доступна независимо от импорта и закрытия.

При отсутствии наблюдений вокруг группы внешних движений точная TWRR остаётся неизвестной.
На дату следующего движения владелец может сохранить фактическую стоимость всего выбранного
состава до и после группы с указанием источника. Независимая XIRR остаётся доступной при
достаточности её данных. Можно выбрать самый длинный период с подтверждённой TWRR.

При переходе из доходности портфеля в «Год по выпискам» показать период
от начала года до конца выбранного отчётного месяца. Можно переключаться
между связанными брокерскими счетами, ИИС и их общим итогом, сравнить
завершённые месяцы и кварталы. Для неполного квартала показать фактические
месяцы. В таблице отдельно видны собственные взносы за вычетом выводов,
подтверждённые подарки и денежный результат после комиссий. Сопоставлять
дневную TWRR с XIRR и модифицированным Дитцем за один и тот же период.
Объяснить допущение о движениях в конце дня и показать доступные результаты
даже при нехватке промежуточной цены. Владелец может запросить недостающие
цены в Т‑Инвестициях. Это действие не меняет выписки и закрытие месяцев.

### Разбор расходов и сопоставимость месяцев

В «Расходах → Разбор» прогресс измеряется суммой и её долей. Остаток
виден в рублях и количестве строк. При нулевой базе процент не вычисляется.
В списке доступны фильтры по регулярности, категории, группе и событию,
поиск и очередь крупных и неразобранных покупок. Для выбранных покупок
до подтверждения видны количество, сумма и влияние пометок на остаток.
После записи обновляются итоги. Последнюю групповую разметку можно отменить
с подтверждением, пока открыт разбор, доступна квитанция и данные совпадают
с сохранённой версией. Восстанавливаются только прежние пометки регулярности
выбранных строк. Закрытый отчёт и его принятые суммы остаются прежними.
После потери ответа отдельная проверка читает результат без повторной записи.

«Сверка месяца» свёрнута. Расхождение дневника с отчётом видно сразу
со знаком. Неполный охват отмечается и при совпадении известных сумм.
В подробностях можно выбрать два месяца. Дневник показывает
учтённые суммы рядом с расходами отчёта, интервалы выписок, пробелы по счетам
и ручные дополнения. Если состав источников различается, отдельно доступны
суммы по общим счетам за полные месяцы. Появление счёта в выписке не
определяет дату его открытия. Полнота истории остальных счетов неизвестна.

Зарплата разделена на начисление, удержание, сумму на руки по отчёту
и выплаты по дате получения. Выписка и расчёт по годовой налоговой базе
помогают проверить цифры. Пропуск, неподтверждённый исторический ноль,
явно сохранённый ноль и неполная сумма показаны отдельно.

В этом же разделе видны платёж по договору, списание, учтённый ручной
платёж и остаток ипотеки. При пропуске отдельно показывается ориентир
по договору. На расходах и долге это предположение не отражается.
В карточке жилья черновика можно явно подтвердить неизменившийся остаток.
У перенесённой суммы остаётся дата последней известной сверки.

В разборе можно раскрыть все известные расходы, регулярную часть без
событий, сами события, прочие разовые покупки и пока не разобранные строки.
Подписки входят в регулярные расходы. График оплаты или явная повторяемость
записи отчёта учитываются автоматически. По сходству покупок приложение
только предлагает проверить повтор. Название события объединяет записи
в разных месяцах. Связанный возврат следует разметке покупки и уменьшает
факт в месяце получения. Показатель обычных расходов сравнивается лишь
после разбора всех строк сопоставимых месяцев.

Для возврата без связи редактор предлагает до трёх покупок, показывает
причину совпадения и доступный остаток. Можно выбрать другую покупку
вручную. До сохранения виден остаток после возврата. Автоматической связи нет.

У крупной покупки видны дата, исходная сумма, связанные возвраты и итоговая стоимость.
Начальный порог до возврата — 25 000 ₽. Его можно изменить для всей
истории. Назначить группу можно одной операции или категории выбранного
источника. До объединения видны состав и влияние на сумму группы. Правило
можно отменить. Все пометки добровольны и не меняют закрытый отчёт.

### Security card and monthly investment evidence (#1443, #1444, #1446)

The instrument card opens with the individual accounts. Each keeps its own
dates, transaction history and applicable rates. «Итого по всем счетам»
expands the same ISIN across accounts without changing the selected period,
account or operation filter. The expansion shows the valuation date, period,
net coupons, net dividends, net payments and cash result including payments.
A single unavailable component must leave independent values visible. Show
the confirmed part of an incomplete amount, identify the omitted accounts and
explain gaps. Never combine percentages across accounts in this expansion.

«Сверить исполнения и остаток за месяц» compares the opening balance plus
delivered buys less delivered sales plus signed non-trading changes with the
closing balance. Show execution, cash settlement and delivery separately.
Distinguish an observed snapshot from a valuation usable for calculating
return. A sale to zero requires evidence. A missing snapshot does not close a
holding. The history dates and last accounted purchase help locate an
omission even when two missing trades offset each other in units.

Both financial review depths explain the same operations and balances. A
repeated document cannot create a second execution. Distinct executions can
have identical prices, timestamps and amounts. Separate pending and fulfilled
orders, reported value, unit quote, remaining cost, average cost and
unrealized result. Missing evidence leaves the affected figure unknown.
A net credit enters payments only once. The clean result follows #1089 and
the booked income check follows #1430. Neither the ISIN summary nor its
payments add a new amount to capital or income. Keep catalogue entries with
ambiguous identity separate and surface them for review. These checks are
read-only and require no new data entry, import action or reopening of a month.


### Распределение полученного пассивного дохода (#1440)

В месячной разбивке дохода владелец задаёт для выбранных брокерских счетов и ИИС дату,
с которой полученные после удержаний купоны и дивиденды предназначены для реинвестирования.
Следующая дата меняет состав или отключает правило. Проценты, возврат основного долга,
бонусы и взносы не подпадают под правило. Действие правила учитывается автоматически.

Назначение выплаты и подтверждённое исполнение показываются отдельно. Связь с покупкой
требует явного выбора владельца и действующего списания за покупку на том же счёте после
поступления в этом месяце. Возможно разовое распределение частей выплаты на карту, расход,
доступную сумму, капитализацию процентов или неизвестное назначение. Перевод на свой
счёт повторно в доход не попадает. Подтверждённая покупка из средств по правилу входит
в его сумму. Доступный резерв на дату отображается отдельно с учётом ограничений и
обязательств. Распределение денег не меняет финансовые операции, закрытие или доходность.

### Условия сбережений, облигации и выгрузка для анализа

В изменении капитала сверка по счетам показывает движение активов и долгов.
Личный резерв внутри уже учтённых денег можно исключить из долгов. Его
исчезновение не создаёт дохода. У брокерского счёта видны пополнения,
подарки, комиссии и разница между оценками отчёта и выписки. Уже учтённые
в доходах выплаты исключаются из этой части изменения капитала. Встречные
необъяснённые движения можно увидеть и при нулевой общей разнице.

При смене договора сохрани историю прежнего счёта. У нового счёта может
быть прежнее название. Для сверки используй его собственный идентификатор.
При переносе денег учитывай отдельно возврат основной суммы и проценты.
Даже если новый договор открыт в том же месяце, у каждого договора остаётся
своя выплата. Сведения о переносе не создают повторного дохода.

На экране «Доходность» результат по золоту с начала истории относится к дате
оценки. Период подтверждённых операций и дата снимка могут отличаться от неё.
Если вес остался прежним, можно проверить продление истории без операций,
посмотреть новый итог и отдельно подтвердить сохранение. Сверка себестоимости
по сделкам и по снимку сохраняет обе суммы. Вклад золота за выбранный период
учитывает покупки и продажи только внутри него.

Для брокерского счёта и ИИС календарь показывает итог после списаний.
Если из расчёта за всю историю исключали комиссии, рядом с ним видна сумма
поправки. Это пояснение не меняет ранее принятых решений.

Если у бумаги нет ISIN, сначала проверь выпуск по идентификатору источника,
типу и валюте. Единственную подтверждённую карточку можно дополнить
в справочнике. Похожие названия сами по себе не связывают две записи.
Архивная карточка без ISIN и связей остаётся в справочнике, но не попадает
в список инструментов и подсказки о похожих бумагах в выгрузке.
Снимки, сделки и выплаты сохраняют ссылки на исходные карточки.

В редакторе вклада можно сохранить, для чего нужны деньги, как быстро их
можно получить и когда заканчивается договор. Для бессрочного счёта
выбери «Без срока», для неизвестного срока оставь поле без подтверждения.
Дата окончания не требует даты начала. Проверь условия при продлении,
погашении или открытии нового договора. По наступлению даты программа
не переносит деньги. Возврат тела, проценты и новые деньги сверяются
отдельно. Сумма резерва с ограниченным доступом показывается отдельно
от свободных денег. Назначение счёта само по себе не создаёт дохода.

Перед выгрузкой посмотри, по каким выпускам недостаточно сведений.
В разделе файлов можно проверить подготовленный JSON, увидеть разницу
и подтвердить сохранение. Для каждого выпуска важны ISIN, эмитент, группа,
источник и даты проверки. Для рейтинга указываются агентство, объект
рейтинга, значение и дата. Квартальная проверка помогает планировать
обновление рейтингов. Цены и НКД сверяются на дату оценки. Существенные
изменения условий можно сохранить сразу. Нет карточки или рейтинга —
доступные отчёты всё равно формируются.

На выбранную дату каждый ISIN занимает одну строку. Выпуски можно сравнить
и отсортировать по купону, доходности, сроку и изменению чистой цены.
Неизвестные значения идут последними. Различия и частичный охват видны
по счетам без усреднения ставок. В карточке из списка или со страницы
инструмента отдельно показаны результаты к погашению и к оферте, рейтинги
выпуска и эмитента, их источники и ограничения. Календарь плановых выплат
на одну бумагу раскрывается отдельно от истории проверок.

Если в выписке не определён порядок учёта НКД, досрочную проверку рейтинга
можно предложить по двум сопоставимым котировкам справочника. Видны
основание сравнения и направление изменения. Сигнал не меняет оценку
позиции или результат портфеля. При ежемесячном разборе выписок помощник
сверяет условия, котировки и доступность расчётов по всем выпускам.
Недостающие сведения не мешают закрыть месяц.

Цена всей позиции, цена одной облигации и доходность к погашению
или оферте решают разные задачи. Для расчёта доходности нужен
подтверждённый остаточный график и полная цена с НКД. Расчёт до налогов
и комиссий относится к дате расчёта по бумаге. Фактический доход
владельца учитывается отдельно.

Обычная выгрузка объединяет повторяющиеся даты и предупреждения.
Подробности справочника и история покупок включаются независимо.
Файлы содержат личные финансовые сведения. Перед передачей проверь
пользовательские названия, категории, комментарии и состав крупных покупок.


### Перепроверка назначений и связей (#1431, #1432, #1440)

Назначение банковской операции должно соответствовать типу счёта. Для зачисления
из Сбера с явным указанием вывода с брокерского счёта или ИИС сначала требуется решение
«Не расход» в дневнике. В открытом месяце можно снять связь с банком, даже если исходное
поступление уже отозвано или счёт выбыл из состава. После этого банковскую строку можно
связать с другим движением. Снятие связи не восстанавливает поступление.

Переименование счёта сохраняет правило и распределение выплат. Смена типа счёта требует
заново выбрать его для правила. Подтверждение капитализации при закрытии месяца сохраняет
явное распределение тех же процентов и предлагает его сверить. Изменившаяся сумма выплаты
или утратившая силу связь с покупкой оставляет назначение неизвестным до новой сверки.


Список «Без пары» исключает только подтверждённые связи с банковскими операциями.
Учитываются движения за пять дней по обе стороны границы месяца. Если назначение выплаты
требует новой сверки, ранее связанную долю покупки можно освободить отдельным действием.
До снятия связи эта доля недоступна для распределения по другим выплатам.
