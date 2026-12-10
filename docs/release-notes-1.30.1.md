# Finance 1.30.1

## Брокерские выписки и доходность

- Исправлен цикл удаления и повторной загрузки брокерских выписок: восстановление и пересчёт выполняются корректно, независимые и ручные факты сохраняются. Добавлена миграция `0081_broker_money_occurrence_reupload_index.py`. [#1320](https://github.com/LTstripes/hermes-finance/issues/1320), [#1328](https://github.com/LTstripes/hermes-finance/pull/1328).
- Исправлены статусы источников и доступность действия «Удалить» в интерфейсе.
- Стабилизировано отображение блока «Общий результат» на экране доходности без изменения финансовой методологии и контрактов значений.

## Скрипты обновления Stable и запуска Test

- В `scripts/update-stable.ps1 -PreflightOnly` убран лишний `Write-Host`, чтобы `update-stable-guided.ps1` корректно разбирал JSON результата preflight.
- В `scripts/prepare-preview-lib.ps1` убран `.GetNewClosure()`: `start-local.ps1 -PreviewPort` и `prepare-preview.ps1` работают из нового процесса PowerShell без ручной загрузки модуля в сессию.
- Добавлены регрессионные проверки дочерних процессов в `scripts/tests/test-stable-update-guided.ps1` и `scripts/tests/test-preview-uat.ps1`; `test-stable-update-guided.ps1` запускается в CI job `release-safety` с `setup-uv`. [#1321](https://github.com/LTstripes/hermes-finance/issues/1321), [#1329](https://github.com/LTstripes/hermes-finance/pull/1329).

## Процесс разработки и CI

- Упрощены правила разработки в `AGENTS.md` и `docs/DEVELOPMENT.md`. [#1322](https://github.com/LTstripes/hermes-finance/issues/1322), [#1326](https://github.com/LTstripes/hermes-finance/pull/1326).
- Упрощены шардирование, кэширование и маршрутизация проверок в CI. [#1323](https://github.com/LTstripes/hermes-finance/issues/1323), [#1327](https://github.com/LTstripes/hermes-finance/pull/1327).

## Проверка и приёмка

- PR-проверки, ревью кода и проверка пользовательских сценариев в браузере на синтетических и тестовых данных пройдены.
- Ссылка на полный push CI по `main` будет добавлена в `docs/CURRENT_STATUS.md` после публикации.
- Личная пользовательская приёмка владельца в Test запланирована отдельно; её результат здесь не заявляется как пройденный.