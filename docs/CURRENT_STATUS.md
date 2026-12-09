# Finance — версия, проверка и ближайшие действия

Обновлено 9 декабря 2026 года.

<a id="s1"></a>
## 1. Code, release, installation and UAT

Canonical main: `4ed1fa434645e681b2dd5016a8e86af837d341c0`, последний опубликованный [1.29.5](https://github.com/LTstripes/hermes-finance/releases/tag/v1.29.5). По последнему локальному отчёту установки 5 декабря Stable 1.29.5, схема 0076, health OK; это историческое подтверждение, не live readback от 9 декабря. Ноябрь DRAFT по тому же отчёту. [#1312](https://github.com/LTstripes/hermes-finance/pull/1312).

Подготовка 1.30.0: все три среза объединены в `integration/1.30.0` (кодовый merge `186fa00f20489e701cbfad1a650ed4136d45a4f1`, дерево идентично кандидату `aec88c47f8170a7515bbe73fdd5be25de7a07fd2`). [CI](https://github.com/LTstripes/hermes-finance/actions/runs/48228796927) и [UI CI](https://github.com/LTstripes/hermes-finance/actions/runs/48228796881) успешны на последнем SHA кандидата. По локальному отчёту 9 декабря Test работает на этом checkout, schema 0080, integrity_check=ok, экран открыт; version ещё 1.29.5. Отдельной проверки live health интегратором не было.

Владелец 9 декабря разрешил подготовку, публикацию и установку 1.30.0, с пользовательской проверкой вечером вместо предварительного прохода. UAT-PENDING, не PASS. Обязательные инженерные проверки, защита базы и независимое ревью сохраняются. На момент этой записи 1.30.0 не опубликован и не установлен.

<a id="s2"></a>
## 2. Integrated code and limitations

- [#1318](https://github.com/LTstripes/hermes-finance/pull/1318) — единая загрузка выписок, восстановление результата, решения по конкретным операциям, удаление/замена источника в DRAFT. Миграции 0077–0080; сохранность ручных и независимых фактов, CLOSED protection. В PR сохранены проверки и ограничения; требуется закрепить точный охват независимого финансового ревью и миграций.
- [#1276](https://github.com/LTstripes/hermes-finance/pull/1276) — ускорение доходности и загрузки календаря выплат с сохранением контрактов значений.
- [#1316](https://github.com/LTstripes/hermes-finance/pull/1316) — свободный порт проверяется без обязательной CIM-диагностики; владение занятым портом по-прежнему доказывается.
- [Заметки 1.30.0](release-notes-1.30.0.md).

<a id="s3"></a>
## 3. Next actions

1. Подготовить version/lock identities штатным helper, точный aggregate PR и обязательные проверки; закрепить независимое review с охватом финансовых изменений и миграций. После допустимого решения по UAT и exact-head gates — guarded merge и full push CI на exact main, публикация 1.30.0 через [#124](https://github.com/LTstripes/hermes-finance/issues/124).
2. Для Stable 0076→0080: O4 на точном целевом SHA, backup-first OPS02 и отдельный Start; сверить health/version/schema/integrity/FK и сохранность данных. При блокировке не обходить gate и не повторять без диагностики.
3. Сохранить постоянный Test с отдельной БД через OPS03/Start на 18869; Stable на 8000. Обновить оба на опубликованный SHA и подтвердить одновременный health/readiness, не подменяя базу Test базой Stable. Вечерняя пользовательская проверка владельца отдельно; последующие улучшения отдельными задачами.
4. Сверить месяц дневника с полной CSV-выпиской Альфы и ручными записями при наличии. [Задача дневника](https://github.com/LTstripes/hermes-finance/issues/1227#issuecomment-7059910834).
5. При закрытии месяца сверять остатки накопительных счетов с банком на дату снимка. [Цели](https://github.com/LTstripes/hermes-finance/issues/1129) и [ИИС](https://github.com/LTstripes/hermes-finance/issues/1130) остаются отдельным бэклогом.

<a id="s4"></a>
## 4. Evidence boundaries

Личные выписки, суммы и идентификаторы остаются локально. Последний подтверждённый релиз — 1.29.5; публикация 1.30.0, точный финальный CI, O4, установка и UAT ещё не подтверждены. [Более ранняя история](archive/current-status-through-2026-11-05.md).
