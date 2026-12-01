# Finance 1.28.1

UAT-PENDING — кандидат подготовлен для review; выпуск не опубликован и не установлен в Stable.

## Изменение

Исправлена загрузка месячной MyBroker XML-выписки, когда у незавершённой сделки в `trade_no1` записана подтверждённая пара идентификаторов, а второй ID содержит ASCII-минус и цифры. Знак остаётся частью identity и связывания pending → settled. Прежние числовые ID и завершённые REPO B-ID сохраняют совместимость; неподтверждённые формы по-прежнему отклоняются. Объём изменения — #1288; схема БД не менялась.

## Проверки

- Исправление принято и включено в main через [PR #1289](https://github.com/LTstripes/hermes-finance/pull/1289).
- На принятом коде целевые parser, custody recovery, legacy ID guard, tamper/ABA и semantic-pin тесты: 15 passed. CI run 46616548597 на exact candidate PR #1289 завершился success: 32 успешных job, 3 ожидаемых skip.
- Межверсионный synthetic recovery fixture использует точные v1.28.0 custody code tuples. Он проверяет checksum identity и не смешивает компоненты разных tuple.
- Версии backend/frontend и release notes сверены независимыми release identity tests для этого кандидата; проверки публикации и установки не выполнялись.

## Ограничения

Две исходные выписки ранее проходили локальный read-only preflight вместе и отдельно с инвестиционным PDF. Найденные `source_control_mismatch` и `source_sections_not_financially_accepted`, а также предупреждения PDF о CFF-шрифте и ссылках объектов не доказывают полную финансовую сверку. Они сами по себе не блокируют обычную XML-загрузку или месячный Close, но источник может оставить source-based returns/performance неполными. Реальный financial Apply, owner recovery и Close не выполнялись; оригиналы остаются вне репозитория и CI.
