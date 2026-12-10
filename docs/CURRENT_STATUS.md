# Finance — версия, проверка и ближайшие действия

Обновлено 10 декабря 2026 года.

<a id="s1"></a>
## 1. Code, release, installation and UAT

Canonical main: `92e6aba2c5a9f368c61ecf0c29c31184f8d701a5`. PR [#1330](https://github.com/LTstripes/hermes-finance/pull/1330) объединён; опубликованный [Finance 1.30.1](https://github.com/LTstripes/hermes-finance/releases/tag/v1.30.1) (`v1.30.1`) указывает на этот exact SHA. Полный push CI exact-main успешен: [CI #48621428420](https://github.com/LTstripes/hermes-finance/actions/runs/48621428420). Guarded публикация завершилась успешно: [run #48625345189](https://github.com/LTstripes/hermes-finance/actions/runs/48625345189).

Доработки #1320/#1328 с миграцией `0081`, #1321/#1329, #1322/#1326 и #1323/#1327 прошли PR CI и код-ревью; для #1321 выполнено независимое ревью, для #1320 — браузерная проверка на тестовых данных. Это код-ревью и автотесты, не пользовательская UAT.

Выполнен O4 на опубликованном SHA `92e6aba2c5a9f368c61ecf0c29c31184f8d701a5`: свежая управляемая точка со схемы `0080` восстановлена в новый изолированный профиль и успешно обновлена (forward-upgrade) до `0081_broker_money_occurrence_reupload_index`. Source остался неизменным, Validate и readiness прошли. Успешный receipt сохранён локально в Owner.

Stable работает на `127.0.0.1:8000`, версия `1.30.1`, схема `0081`. Предварительный backup-first OPS02 и его SQLite readback (`integrity_check=ok`, FK violations=0, ревизия `0080`) завершены до переключения.

Test работает на `127.0.0.1:18869`, версия `1.30.1`, схема `0081`, exact SHA `92e6aba2c5a9f368c61ecf0c29c31184f8d701a5`; read-only UI smoke в браузере прошёл без ошибок и мутаций.

Read-only readback обеих текущих БД (Stable и Test): `integrity_check=ok`, FK violations=0, revision `0081_broker_money_occurrence_reupload_index`. `/api/health` и `/api/months` отвечают `200` и `version=1.30.1` в обоих окружениях.

Владелец планирует личную пользовательскую проверку Test и Stable 11 декабря 2026 года. UAT остаётся pending и не заявляется как PASS.

<a id="s2"></a>
## 2. Integrated code and limitations

- [#1320](https://github.com/LTstripes/hermes-finance/issues/1320) / [#1328](https://github.com/LTstripes/hermes-finance/pull/1328) — исправление жизненного цикла удаления и повторной загрузки брокерских выписок (миграция `0081`), честные статусы и доступность действия «Удалить», стабилизация блока «Общий результат» в доходности без изменения финансовой семантики.
- [#1321](https://github.com/LTstripes/hermes-finance/issues/1321) / [#1329](https://github.com/LTstripes/hermes-finance/pull/1329) — чистый JSON-вывод `update-stable.ps1 -PreflightOnly`, снятие `.GetNewClosure()` в `prepare-preview-lib.ps1` для запуска Test из чистого процесса, дочерние тесты и запуск `test-stable-update-guided.ps1` в CI (`release-safety` с `setup-uv`).
- [#1322](https://github.com/LTstripes/hermes-finance/issues/1322) / [#1326](https://github.com/LTstripes/hermes-finance/pull/1326) и [#1323](https://github.com/LTstripes/hermes-finance/issues/1323) / [#1327](https://github.com/LTstripes/hermes-finance/pull/1327) — упрощение правил разработки (`AGENTS.md`, `DEVELOPMENT.md`), оптимизация шардирования и кеширования в CI.
- [Заметки 1.30.1](release-notes-1.30.1.md). Предыдущие заметки [1.30.0](release-notes-1.30.0.md) сохранены.

<a id="s3"></a>
## 3. Next actions

1. Провести и зафиксировать пользовательскую UAT владельца в Test (`127.0.0.1:18869`) и Stable (`127.0.0.1:8000`); статус остаётся pending.
2. Завершить сквозную полировку интерфейса ([#1325](https://github.com/LTstripes/hermes-finance/issues/1325)) и выпустить отдельным релизом.
3. Завести и исправить два выявленных при выкладке 1.30.1 дефекта ops-скриптов: `recovery-rehearsal.ps1` при `-RecoveryStageRoot` и regex имён ревизий Alembic в `update-stable-guided.ps1`.
4. Сверить месяц дневника с полной CSV-выпиской Альфы и ручными записями при наличии ([#1227](https://github.com/LTstripes/hermes-finance/issues/1227#issuecomment-7059910834)); при закрытии месяца сверять остатки накопительных счетов с банком. Цели ([#1129](https://github.com/LTstripes/hermes-finance/issues/1129)) и ИИС ([#1130](https://github.com/LTstripes/hermes-finance/issues/1130)) остаются отдельным бэклогом.

<a id="s4"></a>
## 4. Evidence boundaries and operational notes

Личные выписки, суммы, имена счетов, физические пути, backup ID и recovery-хеши остаются локально; Stable и Test используют раздельные базы.

Оба дефекта из 1.30.0 (хвостовой текст `-PreflightOnly` и closure scope в Test) устранены и подтверждены на живом запуске: `prepare-preview.ps1` и `start-local.ps1 -PreviewPort 18869` запускались из свежего процесса без ручных обходов.

При выкладке 1.30.1 зафиксированы два новых дефекта ops-скриптов, обойдённые штатными документированными командами без ослабления проверок:

1. `recovery-rehearsal.ps1` при переданном `-RecoveryStageRoot` передаёт 40-символьный Git SHA вместо 64-символьного SHA256 артефакта в `New-HermesRecoverySourceStage`. Подготовка источника выполнена штатным `recovery-source-stage-runner.ps1` с последующей очисткой временной папки.
2. `update-stable-guided.ps1` при проверке receipt отклоняет описательные ID ревизий Alembic с подчёркиваниями (`0080_...`, `0081_...`) из-за hex-шаблона `^[0-9a-f]{4,40}$`. После независимой проверки `-PreflightOnly` и O4 receipt/sidecar использованы документированный прямой `update-stable.ps1` и отдельный `start-local.ps1`.

[Более ранняя история](archive/current-status-through-2026-11-05.md).
