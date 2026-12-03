# Finance — версия, проверка и ближайшие действия

Обновлено 3 декабря 2026 года.

<a id="s1"></a>
## 1. Code, release, installation and UAT

2 декабря локальная Stable ответила версией 1.28.1 и статусом ok. Эта историческая проверка предшествовала текущему rollout.

Канонический main `8c8aa3119d15be47f5819d2b01dd30791298be1d` включает подготовку 1.29.1 по [PR #1300](https://github.com/LTstripes/hermes-finance/pull/1300), в которую вошёл принятый [PR #1299](https://github.com/LTstripes/hermes-finance/pull/1299). На точном кандидате #1299 `bc10a37b221921db9a9a786843d91557ae142772` CI прошёл ([run 47077065067](https://github.com/LTstripes/hermes-finance/actions/runs/47077065067)); интегратор подтвердил независимое ревью. Миграция схемы не требуется.

Release identity suite завершился с результатом 25 passed, 1 skipped (symlinks недоступны в Windows). На точном кандидате #1300 `a7baabdea8169dc55dccf3715af27591855f923b` полный CI и UI comparison прошли ([CI 47084164801](https://github.com/LTstripes/hermes-finance/actions/runs/47084164801), [UI 47084164910](https://github.com/LTstripes/hermes-finance/actions/runs/47084164910)). Полный push CI канонического main также прошёл ([run 47086881934](https://github.com/LTstripes/hermes-finance/actions/runs/47086881934)).

3 декабря опубликованный тег 1.29.1 проверен интегратором и установлен в Stable штатным OPS02. Backup-first update подготовил и проверил commit `8c8aa3119d15be47f5819d2b01dd30791298be1d`; резервная копия `finance_backup_20261203T112026143091Z.sqlite3` создана до обновления. После отдельного Start `/api/health` вернул `status=ok`, `version=1.29.1`. Новая миграция не запускалась.

Ноябрь 2026 оставлен DRAFT. Live `can_close=false`: готово 9 из 10 шагов; оставшиеся блокеры — незавершённая сверка брокерского счёта и ИИС. Денежный взнос не применён. Прогноз Т‑Инвест не обновлён: штатная кнопка отключена, пока не сохранены позиции из брокерских выписок. Личные XML и суммы в эти release notes не включаются.

<a id="s2"></a>
## 2. Integrated code and limitations

Изменения 1.29.0 описаны в [заметках выпуска](release-notes-1.29.0.md), а подготовка 1.29.1 по #1299 — в [заметках версии](release-notes-1.29.1.md). История выпусков приведена в [журнале изменений](../CHANGELOG.md). Release preparation не запускала миграции или финансовые операции; последующий OPS02 отдельно установил опубликованную версию.

<a id="s3"></a>
## 3. Next actions

1. Завершить сверку двух ноябрьских брокерских источников на исходных полных XML; затем проверить сохранение позиций.
2. Через штатный preview подтвердить согласованное пополнение с полным Owner claim и применить его только после проверки источника, полей claim и readback.
3. После сохранения позиций проверить доступность и результат обновления прогноза Т‑Инвест. Повторно проверить `can_close`; месяц оставить DRAFT, пока отдельно не будет принято решение о закрытии.
4. Сверить один месяц дневника с полной CSV-выпиской Альфы. [Задача дневника](https://github.com/LTstripes/hermes-finance/issues/1227#issuecomment-7059910834)

<a id="s4"></a>
## 4. Evidence boundaries

Stable 1.29.1 подтверждена локальным health/version readback. November DRAFT и финансовые записи не изменялись в рамках OPS02. Закрытие месяца не выполнялось; forecast refresh и Owner cash-flow Apply не выполнялись. Результат установки отделён от незавершённой пользовательской сверки. [Более ранняя история](archive/current-status-through-2026-11-05.md)
