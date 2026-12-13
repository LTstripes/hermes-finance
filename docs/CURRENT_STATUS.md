# Finance — версия, проверка и ближайшие действия

Обновлено 13 декабря 2026 года.

<a id="s1"></a>
## 1. Code, release, installation and UAT

Актуальная опубликованная и установленная версия — `1.31.0`. Релиз `v1.31.0` создан из SHA `1af96e7f22de6e4163ed10283d1e018ddee56cbf` после объединения PR [#1341](https://github.com/LTstripes/hermes-finance/pull/1341). Полный push CI на точном SHA прошёл: [CI #49002136099](https://github.com/LTstripes/hermes-finance/actions/runs/49002136099). Guarded-релиз завершился успешно: [run #49003758087](https://github.com/LTstripes/hermes-finance/actions/runs/49003758087).

Последняя зафиксированная read-only проверка Stable и Test выполнена 12 декабря. Обе среды работали на `1.31.0` со схемой `0081`. Проверка обеих БД дала `integrity_check=ok`, FK violations=0 и revision `0081_broker_money_occurrence_reupload_index`. `/api/health` и `/api/months` возвращали `200` и `version=1.31.0`. Stable использует `127.0.0.1:8000`, Test — `127.0.0.1:18869`.

Owner UAT остаётся `pending`. Личная проверка на Test и Stable не заменяется инженерными результатами.

<a id="s2"></a>
## 2. Integrated code and limitations

- Пакет `1.31.1` включает [#1343](https://github.com/LTstripes/hermes-finance/issues/1343). Итог обработки показывается в строке каждого XML/PDF-файла. Решения расположены сразу под файлами. Сводка по счетам и ручной технический разбор убраны в два сворачиваемых раздела.
- [#1344](https://github.com/LTstripes/hermes-finance/issues/1344) расширяет вкладки месяца до доступной ширины, выравнивает таблицы и сохраняет ограниченную ширину форм с одиночными полями.
- [#1345](https://github.com/LTstripes/hermes-finance/issues/1345) использует подтверждённый госрегистрационный номер выпуска из T-Invest `GetAssetBy` для предварительной привязки купонов и дивидендов. Ручной маппинг имеет приоритет. Предложение по эмитенту требует явного выбора. Ручной выбор бумаги требует подтверждения. Однозначные операции сохраняют прежнее обычное принятие при загрузке. Обновление справочника не проводит выплаты. Предварительная связь не меняет финансовые записи закрытого месяца.
- [#1346](https://github.com/LTstripes/hermes-finance/issues/1346) включает подготовку версии и заметок в последний продуктовый PR пакета. Полный CI обязателен на PR и на точном SHA `main` перед публикацией.
- [#1347](https://github.com/LTstripes/hermes-finance/issues/1347) запускает связанные проверки месяца локально одной командой. За проверками PR можно следить через `gh pr checks --watch --fail-fast` до первого сбоя.
- [#1350](https://github.com/LTstripes/hermes-finance/issues/1350) позволяет отдельным правкам экрана месяца и брокерских выписок в обычных PR не запускать проверки выпуска и восстановления. Windows smoke, продуктовые тесты и полный CI точного SHA релиза на `main` сохраняются.
- Изменения пользовательских сценариев #1343–#1345 не добавляют миграций БД.
- [Заметки 1.31.1](release-notes-1.31.1.md). Заметки [1.31.0](release-notes-1.31.0.md) и более ранние сохранены.

<a id="s3"></a>
## 3. Next actions

1. Провести личный Owner UAT `1.31.1` в Test (`127.0.0.1:18869`) и Stable (`127.0.0.1:8000`) отдельно от инженерных проверок.
2. Продолжить отложенные доработки: [#1335](https://github.com/LTstripes/hermes-finance/issues/1335) — просмотр и исправление привязок ISIN; [#1336](https://github.com/LTstripes/hermes-finance/issues/1336) — восстановление бэкапов при `#` в пути; [#1338](https://github.com/LTstripes/hermes-finance/issues/1338) — состояния ошибок и E2E; [#1339](https://github.com/LTstripes/hermes-finance/issues/1339) — визуальная полировка таблиц и вёрстки.
3. Разобрать [#1348](https://github.com/LTstripes/hermes-finance/issues/1348) — поведение госномера при частичном обновлении справочника и подтверждённой очистке.
4. Два известных дефекта ops-скриптов и применённые для выкладки обходные команды описаны в S4 ниже. Также остаются [#1227](https://github.com/LTstripes/hermes-finance/issues/1227), [#1129](https://github.com/LTstripes/hermes-finance/issues/1129) и [#1130](https://github.com/LTstripes/hermes-finance/issues/1130).

<a id="s4"></a>
## 4. Evidence boundaries and operational notes

В документе не приводятся частные финансовые данные, локальные физические пути, идентификаторы резервных копий или recovery-хеши. Stable и Test используют раздельные базы.

Два дефекта `1.30.0` (лишний текст в `-PreflightOnly` и проблема области видимости closure при запуске Test) устранены и подтверждены на живом запуске из свежего процесса.

При выкладке `1.30.1` выявлены дефекты `recovery-rehearsal.ps1` с `-RecoveryStageRoot` и проверки формата имён ревизий Alembic в `update-stable-guided.ps1`. Для выкладки применены документированные обходные команды без ослабления проверок; исправления остаются в следующем плане работ.

[Более ранняя история](archive/current-status-through-2026-11-05.md).
