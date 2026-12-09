# Finance — версия, проверка и ближайшие действия

Обновлено 9 декабря 2026 года.

<a id="s1"></a>
## 1. Code, release, installation and UAT

Canonical main: `aa1aad65a1caae275d466b6d4e544b262ab421a6`. PR [#1319](https://github.com/LTstripes/hermes-finance/pull/1319) объединён; опубликованный [Finance 1.30.0](https://github.com/LTstripes/hermes-finance/releases/tag/v1.30.0) (`v1.30.0`) указывает на этот же exact SHA. Полный push CI и synthetic visual audit exact-main успешны: [CI #48237091869](https://github.com/LTstripes/hermes-finance/actions/runs/48237091869). Guarded публикация завершилась успешно: [run #48239761463](https://github.com/LTstripes/hermes-finance/actions/runs/48239761463).

Независимое scoped review финансовых изменений и миграций завершилось GO для интеграционного кандидата `dafe248c15a6dd33c6463a6a0ee287d2fb0437ea`; запись закреплена в [комментарии PR #1319](https://github.com/LTstripes/hermes-finance/pull/1319#issuecomment-7541424578). Ревью охватило #1318/#1317, #1276 и #1316; для источников и миграций 0077–0080 блокирующих замечаний нет. Это ревью кода, не пользовательская UAT.

Выполнен O4 на опубликованном SHA `aa1aad65a1caae275d466b6d4e544b262ab421a6`: managed source 0076 успешно восстановлен в новый изолированный профиль и forward-upgraded до 0080; source остался неизменным, Validate и readiness прошли. Успешный receipt сохранён локально в Owner.

Stable работает на `127.0.0.1:8000`, версия 1.30.0, схема 0080. Backup-first OPS02 завершился; созданная до обновления копия прошла SQLite integrity и FK checks. Test работает на `127.0.0.1:18869`, OPS03 закрепил тот же опубликованный SHA. Обе среды работают одновременно на одном exact SHA с разными базами; read-only readback обеих БД: `integrity_check=ok`, FK violations=0, revision 0080. `/api/health`, `/api/months` и UI readiness успешны в обоих окружениях.

Владелец запланировал личную проверку Test на вечер 9 декабря 2026 года. UAT остаётся pending; её результат не заявляется как PASS.

<a id="s2"></a>
## 2. Integrated code and limitations

- [#1318](https://github.com/LTstripes/hermes-finance/pull/1318) — единая загрузка брокерских выписок, восстановление результата после Reload, решения по конкретным операциям, адресное удаление/замена источника в DRAFT. Миграции 0077–0080; сохранность ручных и независимых фактов и защита CLOSED. Интегрировано и покрыто независимым scoped review, указанным выше.
- [#1276](https://github.com/LTstripes/hermes-finance/pull/1276) — ускорение доходности и загрузки календаря выплат с сохранением контрактов значений.
- [#1316](https://github.com/LTstripes/hermes-finance/pull/1316) — безопасное определение свободного порта и доказательство владения занятым портом.
- [Заметки 1.30.0](release-notes-1.30.0.md).

<a id="s3"></a>
## 3. Next actions

1. Провести и записать отдельную пользовательскую UAT владельца в Test; пока результат pending.
2. Сверить месяц дневника с полной CSV-выпиской Альфы и ручными записями при наличии. [Задача дневника](https://github.com/LTstripes/hermes-finance/issues/1227#issuecomment-7059910834).
3. При закрытии месяца сверять остатки накопительных счетов с банком на дату снимка. [Цели](https://github.com/LTstripes/hermes-finance/issues/1129) и [ИИС](https://github.com/LTstripes/hermes-finance/issues/1130) остаются отдельным бэклогом.

<a id="s4"></a>
## 4. Evidence boundaries and operational notes

Личные выписки, суммы, имена счетов, физические пути, backup и recovery artifact hashes остаются локально. Stable и Test используют раздельные базы; перенос данных между ними не выполнялся.

Во время выпуска обнаружен дефект разбора вывода `update-stable-guided.ps1`: валидный JSON read-only OPS02 preflight сопровождался текстовой строкой о том, что Start/migration не выполнялись, из-за чего wrapper отверг результат до любых изменений. Был использован документированный прямой `update-stable.ps1` после exact preflight и отдельной проверки тех же O4 receipt/sidecar инвариантов; backup-first OPS02 и отдельный Start прошли. Код helper в рамках этого выпуска не менялся.

Обычный отдельный Start Test из нового процесса не разрешил Preview helper из closure scope. Test успешно запущен штатным `start-local.ps1 -PreviewPort 18869` после загрузки `prepare-preview-lib.ps1` из того же exact checkout в session scope. Это отмечено для будущего исправления стартового контракта; текущие процессы готовы, UAT может продолжаться.

[Более ранняя история](archive/current-status-through-2026-11-05.md).
