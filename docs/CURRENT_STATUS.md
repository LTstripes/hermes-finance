# Finance — версия, проверка и ближайшие действия

Обновлено 12 декабря 2026 года.

<a id="s1"></a>
## 1. Code, release, installation and UAT

Canonical main: `1af96e7f22de6e4163ed10283d1e018ddee56cbf`. PR [#1341](https://github.com/LTstripes/hermes-finance/pull/1341) объединён; опубликованный [Finance 1.31.0](https://github.com/LTstripes/hermes-finance/releases/tag/v1.31.0) (`v1.31.0`) указывает на этот exact SHA. Полный push CI exact-main прошёл: [CI #49002136099](https://github.com/LTstripes/hermes-finance/actions/runs/49002136099). Guarded-релиз завершился успешно: [run #49003758087](https://github.com/LTstripes/hermes-finance/actions/runs/49003758087).

PR [#1333](https://github.com/LTstripes/hermes-finance/pull/1333) (`#1332` и backend-часть `#1334`), [#1337](https://github.com/LTstripes/hermes-finance/pull/1337) (`AGENTS.md` и `DEVELOPMENT.md`), [#1340](https://github.com/LTstripes/hermes-finance/pull/1340) (`#1325` и UI-часть `#1334`) и [#1341](https://github.com/LTstripes/hermes-finance/pull/1341) прошли PR CI. Независимое ревью кода моделью `gpt-6.3-astra` и браузерные проходы на синтетических данных и тестовых копиях также прошли. Это результаты инженерного ревью, CI и браузерных проверок, а не Owner UAT.

В `1.31.0` нет новых Alembic-миграций; актуальной остаётся `0081_broker_money_occurrence_reupload_index`. Отдельная репетиция O4 для миграции не требовалась.

Stable работает на `127.0.0.1:8000`, версия `1.31.0`, схема `0081`. Backup-first OPS02 и его read-only SQLite readback (`integrity_check=ok`, FK violations=0, revision `0081_broker_money_occurrence_reupload_index`) завершены до переключения.

Test работает на `127.0.0.1:18869`, версия `1.31.0`, схема `0081`, exact SHA `1af96e7f22de6e4163ed10283d1e018ddee56cbf`. Read-only UI smoke в браузере прошёл: 0 ошибок консоли, 0 HTTP 4xx/5xx, без мутаций.

Read-only readback обеих текущих БД (Stable и Test): `integrity_check=ok`, FK violations=0, revision `0081_broker_money_occurrence_reupload_index`. `/api/health` и `/api/months` отвечают `200` и `version=1.31.0` в обоих окружениях.

Owner UAT остаётся `pending`; личная проверка запланирована отдельно на Test и Stable. Успешные инженерные проверки её не заменяют.

<a id="s2"></a>
## 2. Integrated code and limitations

- [#1332](https://github.com/LTstripes/hermes-finance/issues/1332) / [#1333](https://github.com/LTstripes/hermes-finance/pull/1333) — разбор спорных выплат и пополнений прямо из результата загрузки; распознавание эмитента `ОАО`, атомарная привязка рублёвых облигаций, подтверждение внешнего источника пополнения и сверка с PDF-отчётом.
- [#1334](https://github.com/LTstripes/hermes-finance/issues/1334) / [#1333](https://github.com/LTstripes/hermes-finance/pull/1333) / [#1340](https://github.com/LTstripes/hermes-finance/pull/1340) — защита от повторного учёта отклонённой операции из пересекающихся выписок, разделение статусов выплат и пополнений/переводов, единое подтверждение внешнего пополнения с фактической датой зачисления.
- [#1325](https://github.com/LTstripes/hermes-finance/issues/1325) / [#1340](https://github.com/LTstripes/hermes-finance/pull/1340) — единая точка загрузки брокерских выписок за месяц, согласованные счётчики C1–C5, сортировка разделов по приоритету и корректные состояния закрытого месяца; также улучшены подтверждение замены выписки и тексты смежных экранов.
- [#1337](https://github.com/LTstripes/hermes-finance/pull/1337) — актуализированы инструкции для агентов и разработчиков (`AGENTS.md`, `docs/DEVELOPMENT.md`).
- [Заметки 1.31.0](release-notes-1.31.0.md). Предыдущие заметки [1.30.1](release-notes-1.30.1.md) сохранены.

<a id="s3"></a>
## 3. Next actions

1. Провести и зафиксировать Owner UAT в Test (`127.0.0.1:18869`) и Stable (`127.0.0.1:8000`); статус остаётся `pending`.
2. Продолжить отложенные доработки из `1.31.0`: [#1335](https://github.com/LTstripes/hermes-finance/issues/1335) — UI для просмотра и исправления привязок ISIN; [#1336](https://github.com/LTstripes/hermes-finance/issues/1336) — восстановление бэкапов при `#` в пути; [#1338](https://github.com/LTstripes/hermes-finance/issues/1338) — P2-доработки состояний ошибок и E2E; [#1339](https://github.com/LTstripes/hermes-finance/issues/1339) — визуальная полировка таблиц и вёрстки на 1280px/1440px.
3. Разобрать существующие дефекты ops-скриптов после `1.30.1`: `recovery-rehearsal.ps1` с `-RecoveryStageRoot` и regex ревизии Alembic в `update-stable-guided.ps1`. Продолжить существующие напоминания по дневнику и закрытию месяца: [#1227](https://github.com/LTstripes/hermes-finance/issues/1227), [#1129](https://github.com/LTstripes/hermes-finance/issues/1129), [#1130](https://github.com/LTstripes/hermes-finance/issues/1130).

<a id="s4"></a>
## 4. Evidence boundaries and operational notes

В документе не приводятся частные финансовые данные, локальные физические пути, идентификаторы резервных копий или recovery-хеши. Stable и Test используют раздельные базы.

Два дефекта `1.30.0` (лишний текст в `-PreflightOnly` и проблема области видимости closure при запуске Test) устранены и подтверждены на живом запуске из свежего процесса.

При выкладке `1.30.1` выявлены дефекты `recovery-rehearsal.ps1` с `-RecoveryStageRoot` и проверки формата имён ревизий Alembic в `update-stable-guided.ps1`. Для выкладки применены документированные обходные команды без ослабления проверок; исправления остаются в следующем плане работ.

[Более ранняя история](archive/current-status-through-2026-11-05.md).
