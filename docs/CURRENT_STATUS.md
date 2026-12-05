# Finance — версия, проверка и ближайшие действия

Обновлено 3 декабря 2026 года.

<a id="s1"></a>
## 1. Code, release, installation and UAT

2 декабря локальная Stable ответила версией 1.28.1 и статусом ok. Эта историческая проверка предшествовала текущему rollout.

Канонический main `8c8aa3119d15be47f5819d2b01dd30791298be1d` включает подготовку 1.29.1 по [PR #1300](https://github.com/LTstripes/hermes-finance/pull/1300), в которую вошёл принятый [PR #1299](https://github.com/LTstripes/hermes-finance/pull/1299). На точном кандидате #1299 `bc10a37b221921db9a9a786843d91557ae142772` CI прошёл ([run 47077065067](https://github.com/LTstripes/hermes-finance/actions/runs/47077065067)); интегратор подтвердил независимое ревью. Миграция схемы не требуется.

Release identity suite завершился с результатом 25 passed, 1 skipped (symlinks недоступны в Windows). На точном кандидате #1300 `a7baabdea8169dc55dccf3715af27591855f923b` полный CI и UI comparison прошли ([CI 47084164801](https://github.com/LTstripes/hermes-finance/actions/runs/47084164801), [UI 47084164910](https://github.com/LTstripes/hermes-finance/actions/runs/47084164910)). Полный push CI канонического main также прошёл ([run 47086881934](https://github.com/LTstripes/hermes-finance/actions/runs/47086881934)).

3 декабря опубликованный тег 1.29.1 проверен интегратором и установлен в Stable штатным OPS02. Backup-first update подготовил и проверил commit `8c8aa3119d15be47f5819d2b01dd30791298be1d`; резервная копия `finance_backup_20261203T112026143091Z.sqlite3` создана до обновления. После отдельного Start `/api/health` вернул `status=ok`, `version=1.29.1`. Новая миграция не запускалась.

3 декабря опубликованный [релиз 1.29.2](https://github.com/LTstripes/hermes-finance/releases/tag/v1.29.2) установлен в Stable через OPS02. Тег и канонический main указывают на `8c6344d86a76dcb5339c718e0286e72807368614`. [Push CI](https://github.com/LTstripes/hermes-finance/actions/runs/47117241134) прошёл. До переключения создан backup `finance_backup_20261203T141945814237Z.sqlite3`. Prepare и Validate прошли. После отдельного Start `/api/health` вернул `status=ok`, `version=1.29.2`. Новых миграций не запускали.

После Start штатный Money API сохранил одно согласованное пополнение с H2-A1 v3. Независимый GET подтвердил одну действующую запись, повтор Apply вернул `duplicate=true`. Все 20 прежних Money-подтверждений действуют, идентификаторы позиций и сделок совпадают с состоянием до обновления. Ноябрь 2026 остаётся DRAFT. `close-readiness` вернул `can_close=true`, жёстких блокеров нет.

Штатный refresh прогноза Т-Инвест ответил HTTP 200. Результат — 0 обновлений, 20 позиций требуют проверки, GET подтвердил отсутствие изменений. Для прогноза остаются `actual_settlement_missing`, `commission_basis_unresolved`, `endpoint_unsettled`, `pending_not_cash` и `settlement_cash_missing_or_ambiguous`.

<a id="s2"></a>
## 2. Integrated code and limitations

Изменения 1.29.0 описаны в [заметках выпуска](release-notes-1.29.0.md), а подготовка 1.29.1 по #1299 — в [заметках версии](release-notes-1.29.1.md). История выпусков приведена в [журнале изменений](../CHANGELOG.md). Release preparation не запускала миграции или финансовые операции; последующий OPS02 отдельно установил опубликованную версию.

<a id="s3"></a>
## 3. Next actions

1. Для прогноза выплат разобрать оставшиеся причины недоступности позиций. Ноябрьский DRAFT готов к закрытию по Close readiness.
2. Сверить один месяц дневника с полной CSV-выпиской Альфы. [Задача дневника](https://github.com/LTstripes/hermes-finance/issues/1227#issuecomment-7059910834)

<a id="s4"></a>
## 4. Evidence boundaries

Stable 1.29.2 подтверждена локальным health/version readback. Money Apply выполнен после установки. Закрытие месяца не выполнялось. [Более ранняя история](archive/current-status-through-2026-11-05.md)
