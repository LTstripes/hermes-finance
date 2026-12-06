# Finance — версия, проверка и ближайшие действия

Обновлено 5 декабря 2026 года.

<a id="s1"></a>
## 1. Code, release, installation and UAT

Последний опубликованный [релиз 1.29.4](https://github.com/LTstripes/hermes-finance/releases/tag/v1.29.4) указывает на `7394694142d55e6ec77611740b03306702adb927`; его точный full push CI прошёл. Последняя подтверждённая запись Stable от 3 декабря — 1.29.2 после backup-first OPS02, отдельного Prepare/Validate и Start; тогда health/version вернул `ok`, ноябрь был подтверждён закрытым, схема — 0075. Это историческая запись: интегратор не получил успешный live health/version ответ при текущей read-only проверке. Квитанции и отчёт сохранены в [#1301](https://github.com/LTstripes/hermes-finance/pull/1301).

После установки 1.29.2 локальный Money API сохранил согласованное пополнение по H2-A1 v3, независимый GET подтвердил запись, повтор не создал дубль; прежние Money-подтверждения и идентификаторы позиций/сделок сохранились. Затем владелец подтвердил успешное закрытие ноября 3 декабря ([комментарии #1301](https://github.com/LTstripes/hermes-finance/pull/1301), [#1298](https://github.com/LTstripes/hermes-finance/issues/1298)). Интегратор не выполнял независимый локальный GET после Close. Прежний нулевой результат refresh Т-Инвест относится к 1.29.2 до исправления прогноза.

Объединённый код 1.29.3 в main `4f5aa1facd7cf6c13bc8cd40373403c494b8b4a3`: [#1304](https://github.com/LTstripes/hermes-finance/pull/1304), [#1306](https://github.com/LTstripes/hermes-finance/pull/1306), [#1307](https://github.com/LTstripes/hermes-finance/pull/1307), [#1308](https://github.com/LTstripes/hermes-finance/pull/1308). [Полный push CI](https://github.com/LTstripes/hermes-finance/actions/runs/47428469677) завершился успешно; позже выпуск 1.29.4 включил этот код и опубликован на указанном выше SHA.

<a id="s2"></a>
## 2. Integrated code and limitations

Следующий общий выпуск объединяет #1310 (узкий CI fast path только для одного проверяемого release-notes-only файла; полный `main` gate остаётся) и #1311 (guided backup-first Stable update, безопасные диагностики и условный O4 gate). Для обоих используется существующий [PR #1312](https://github.com/LTstripes/hermes-finance/pull/1312); промежуточный выпуск не создаётся. Подготовлена версия 1.29.5, публикация и установка не подтверждены.

<a id="s3"></a>
## 3. Next actions

1. Завершить независимый review и exact-head PR CI для aggregate #1310/#1311, затем проверить полный push CI на точном SHA `main`. При успешных обязательных gates опубликовать один 1.29.5 через guarded #124; опубликованные теги не менять.
2. Перед Stable 1.29.5 выполнить свежую O4 rehearsal на exact release SHA, поскольку подтверждённая схема Stable — 0075 и цель включает 0076. Затем backup-first OPS02, отдельный Start и проверки health/version, schema 0076, integrity/FK и сохранности закрытого ноября. При любой блокировке сохранить Stable без изменений.
3. Подготовить существующий постоянный Test на целевой версии через OPS03 с явным PreviewPort 18869. Его зафиксированное исходное состояние — schema 0068, октябрь DRAFT, ноябрь отсутствует. Проверить обычную readiness октября; закрыть только штатным путём при `can_close=true`, не подставлять SQL или недостающие суммы. Ноябрьские выписки загрузит владелец после готовности стенда.
4. Сверить месяц дневника с полной CSV-выпиской Альфы и ручными записями при наличии. [Задача дневника](https://github.com/LTstripes/hermes-finance/issues/1227#issuecomment-7059910834)
5. При закрытии месяца сверять остатки накопительных счетов с банком на дату снимка. [Цели](https://github.com/LTstripes/hermes-finance/issues/1129) и [ИИС](https://github.com/LTstripes/hermes-finance/issues/1130) остаются отдельным бэклогом.

<a id="s4"></a>
## 4. Evidence boundaries

Личные выписки, суммы и идентификаторы остаются локально. Последняя подтверждённая установка — 1.29.2 по локальному отчёту от 3 декабря; текущие runtime/readiness, schema migration 0075→0076, публикация 1.29.5, OPS02, Start и Test migration пока не выполнены. [Более ранняя история](archive/current-status-through-2026-11-05.md).