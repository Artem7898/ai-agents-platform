# Аудит: Recovery Safety + Independent Evidence + Human-Centered UX

[English](recovery-evidence-ux.md) · Русский

База повторной проверки — `main` после [PR #17](https://github.com/Artem7898/ai-agents-platform/pull/17), коммит `e1c614d54b2699700d577142b75bcef866b51c60`. Исходный текст аудита имеет SHA-256 `d1066dbd0fb3db011e2f6383054f462eec0380e2fcc6b169389e17fb62742a23`. Это идентификатор входного документа, а не подтверждение его утверждений.

К моменту этой проверки значительная часть предложенного плана уже находилась в `main`: отдельный реестр внешних операций, `outcome_unknown`, строгая политика, сверка провайдера, версионированная проверка человеком и независимый HTTP-приёмник. Поэтому повторная работа исправляет конкретные пробелы и дополняет доказательства и интерфейс. Старый outbox не заменяется.

По решению пользователя остаётся локальный провайдер. Настоящий email-пилот, его аккаунты и принимающий ящик не подключаются в этой версии.

Результат этой реализации: **1426 Python-тестов и 40 frontend-тестов прошли**, включая браузерные сценарии; новый пакет пяти аварийных проверок собран с чистого коммита и проверен автономным CLI. [Пакет проверки](../evidence/recovery-audit/README-ru.md) содержит точный SHA, JUnit, журнал переходов, независимые счётчики и закреплённый digest manifest. Это проверка локального контракта, не внешняя аттестация и не настоящая email-доставка.

## Что уже было и что добавлено

| Пункт исходного аудита | Уже было в `main` | Результат повторной работы |
| --- | --- | --- |
| 0 / P0: семантика неизвестного результата | [ADR](../adr/side-effect-outcome-uncertainty-ru.md), типизированные finding/state/policy, чистые тесты инвариантов | Сохраняется: UNKNOWN отличается от FAILED; отсутствие записи не доказывает непринятие |
| 1 / P0: отдельное логическое намерение | `ExternalOperation`, `ExternalAttempt`, уникальный ключ, неизменяемые hash/identity, привязка провайдера, миграция `0001` | Дополнительный append-only журнал переходов фиксирует версии, состояния и причины; новая миграция дополняет схему |
| 1 / P0: конкурентность и конфликт данных | Уникальность намерения, row lock/CAS, конфликт другого payload, проверка frozen run/node | Эти границы остаются обязательными регрессионными проверками |
| 2 / P0: crash → UNKNOWN → сверка | Отдельный coordinator, fencing, heartbeat, ограниченная HTTP-сверка, настоящий SIGKILL | Исправлен финальный guard после нового наблюдения между claim и send; исчерпавшая бюджет операция больше не удерживает начало очереди |
| 2 / P0: полнота подтверждения | Пустой/задержанный журнал возвращает UNKNOWN; авторитетный отрицательный ответ требует точной области намерения | Дополнительные проверки не превращают ожидание, grace period или отсутствие delivery в разрешение на отправку |
| 3 / P1: проверка человеком | Owner/RBAC, CSRF, expected version, 409, append-only решения, повторная проверка полномочий перед send | В интерфейсе подтверждается конкретный результат конкретного решения; обоснование сохраняется, прежнее действие показывается, после конфликта нужен новый явный выбор |
| 3 / P1: позднее подтверждение | Acceptance отменяет ожидающий retry; существующий тест показывает оставшуюся гонку после локального guard | Журнал переходов и новые proof-артефакты сохраняют этот порядок; универсальное exactly-once не заявляется |
| 3 / P1: доступность и понятность экрана | Отдельная SSR-страница, маскирование получателя, raw-коды, desktop/mobile браузерный тест | Добавлены вход из основной консоли при включённом флаге, понятные состояния/следующие действия, явная свежесть и обновление страницы |
| 4 / P1: наблюдаемость | Количества состояний, возраст неизвестного результата и число сверок | Добавлены порог просрочки, локальные alert/metrics-представления, доли текущего разрешения/неопределённости, заявленные scope evidence и распределение времени до первого acceptance для полных новых историй |
| 5 / P2: независимые наблюдения | Реальный HTTP-приёмник с SQLite вне PostgreSQL приложения; запросы, квитанции и отрицательный контроль | Сохраняется независимость хранилища; новые артефакты содержат проверяемую последовательность времени и хеш worker log |
| 5 / P2: воспроизводимый пакет | Английский README, статический JSON/JUnit/manifest из PR #17 | Добавлены сборщик свежего прогона и автономный verifier: проверяются файлы, идентичности, счётчики, история и порядок crash/lease/restart |
| P2: исследование KumoMTA | Было обозначено как отдельный spike | [Исследование официального исходного кода](../research/kumomta-evidence-completeness-ru.md) фиксирует смысл событий и ограничения полноты без запуска настоящего SMTP |
| Реальный email-провайдер и ящик | Не реализованы | Отложены по решению пользователя; локальный прогон не подменяет эту проверку |
| Внешний инженер / design partner | Не выполнялось | Остаётся отдельной внешней проверкой; комментарии сообщества и лайки не считаются результатом внедрения |
| Реальные деньги / платежные эффекты | Новый слой их не выполняет | В эту работу не добавлены; прежний учёт подписок/биллинга сохраняется |

## Источники проверки в коде

- [Модели](https://github.com/Artem7898/ai-agents-platform/blob/main/src/side_effects/models.py) и [транзакционные сервисы](https://github.com/Artem7898/ai-agents-platform/blob/main/src/side_effects/services.py): неизменяемое намерение, попытки, доказательства, решения и история переходов.
- [Машина состояний](https://github.com/Artem7898/ai-agents-platform/blob/main/src/side_effects/state_machine.py) и [координатор](https://github.com/Artem7898/ai-agents-platform/blob/main/src/side_effects/worker.py): UNKNOWN, ограниченная сверка, финальная проверка права отправки.
- [Адаптер локального провайдера](https://github.com/Artem7898/ai-agents-platform/blob/main/src/side_effects/providers/fake_email.py): операторский URL, ограниченные ответы, проверка исходного ключа/hash, отсутствие неявного отрицательного finding.
- [API](https://github.com/Artem7898/ai-agents-platform/blob/main/src/side_effects/api.py), [SSR-страница](https://github.com/Artem7898/ai-agents-platform/blob/main/src/side_effects/views.py) и [шаблон](https://github.com/Artem7898/ai-agents-platform/blob/main/src/side_effects/templates/side_effects/review.html): разграничение владельцев, безопасные проекции и версионированные действия.
- [Регрессии сервисов](https://github.com/Artem7898/ai-agents-platform/blob/main/tests/integration/test_side_effect_services.py), [координатора](https://github.com/Artem7898/ai-agents-platform/blob/main/tests/integration/test_side_effect_worker.py), [API](https://github.com/Artem7898/ai-agents-platform/blob/main/tests/integration/test_side_effects_api.py) и [браузера](https://github.com/Artem7898/ai-agents-platform/blob/main/tests/integration/test_side_effects_browser.py).
- [Независимый crash harness](https://github.com/Artem7898/ai-agents-platform/blob/main/tests/integration/test_side_effects_crash.py): запросы и приём у отдельного провайдера, а не только состояния ORM.
- [Дополнительные recovery-регрессии](https://github.com/Artem7898/ai-agents-platform/blob/main/tests/integration/test_recovery_safety_audit.py): наблюдение после claim, лимит сверки без starvation и append-only переходы.
- [Проверки мониторинга](https://github.com/Artem7898/ai-agents-platform/blob/main/tests/integration/test_recovery_monitoring.py) и [автономного verifier](https://github.com/Artem7898/ai-agents-platform/blob/main/tests/unit/test_effects_evidence_verifier.py): сигналы без отправки и отказ повреждённым/противоречивым пакетам.

## Матрица обязательных проверок

Названия из исходного документа выражают требования; конкретные тесты могут называться иначе.

| Требование | Где проверяется |
| --- | --- |
| Два создания одного намерения дают одну операцию | `test_duplicate_intent_concurrency_creates_one_row` |
| Другой payload под тем же ключом не отправляется | `test_same_intent_different_payload_rejected_before_attempt` |
| Сбой после принятия не запускает слепой повтор | `test_provider_accepted_then_sigkill_reconciles_without_resending` |
| Задержка журнала не становится отрицательным доказательством | `test_delayed_provider_lookup_never_becomes_permission_to_resend` |
| Авторитетное непринятие разрешает только проверенный повтор | `test_authoritative_non_acceptance_allows_only_the_reviewed_retry` |
| Позднее принятие отменяет ожидающий retry | `test_late_acceptance_before_final_guard_prevents_an_extra_send` |
| Гонка после последнего guard требует гарантии провайдера | `test_acceptance_after_final_local_guard_needs_provider_idempotency` |
| Двойной клик и два проверяющих не создают две авторизации | `test_double_click_and_two_reviewers_queue_one_authorization` |
| Старый worker не завершает новый claim | `test_old_worker_cannot_finish_or_heartbeat_expired_claim` |
| Публичные результаты не включают payload/секреты | `test_no_payload_or_recipient_in_audit_evidence`, `test_read_redacts_payload_recipient_and_worker_fence` |
| Счётчик провайдера действительно видит дубли | `test_independent_provider_negative_control_observes_two_simulated_deliveries` |

Новые проверки дополняют эту матрицу: изменение сведений после retry claim, отсутствие starvation после исчерпания сверки, append-only история и честный backfill, проверка повреждённых пакетов, достоверный PRG-баннер, сохранение формы и доступность страницы из консоли.

| Закрытый пробел повторного аудита | Проверка |
| --- | --- |
| Наблюдение после claim отменяет основание для retry | `test_evidence_invalidated_after_retry_claim_stops_the_final_send`, `test_invalidated_retry_does_not_reach_the_provider_transport` |
| Исчерпавшая лимит сверки операция не мешает новому намерению | `test_automatic_budget_exhaustion_after_crash_does_not_starve_new_intents` |
| Переходы сохраняются вместе с состоянием и не переписываются | `test_every_state_version_has_one_ordered_transition_without_payload`, `test_transition_failure_rolls_back_state_and_dispatch_attempt`, `test_transition_history_is_append_only_and_unique_per_version` |
| Миграция не придумывает старую историю | `test_migration_imports_one_honest_baseline_without_inventing_earlier_history` |
| Просрочка не меняет состояние и не запускает отправку | `test_sla_boundary_is_advisory_and_preserves_operation`, `test_command_can_fail_health_gate_without_dispatching` |
| Совпадающие hashes не скрывают противоречивые значения | `test_self_consistent_hashes_cannot_hide_false_semantic_claims` |
| Verifier можно запустить без Django вне checkout | `test_offline_script_runs_outside_checkout_without_django_configuration` |

## Границы доказательства

Существующий [пакет PR #17](../evidence/side-effects/README-ru.md) — исторический результат конкретной версии, а не новый прогон этой ветки. Свежий пакет собирается и проверяется по [воспроизводимой инструкции](../recovery-evidence-demo-ru.md). Итог тестов этой ревизии нужно читать вместе с её SHA и CI.

Независимым является хранилище тестового приёмника. Хеши и verifier проверяют целостность и согласованность пакета, но не устанавливают личность автора и не заменяют внешнюю аттестацию. Злоумышленник может изменить данные и пересчитать неподписанный manifest; доверенный извне digest фиксирует конкретные байты, но не доказывает реальную email-доставку.

Для старых операций новая миграция фиксирует только точку начала доступной истории. Она не придумывает события, произошедшие до установки журнала. В интерфейсе и экспорте неполнота предыдущей истории должна оставаться явной.

Включение наблюдаемости, истечение порога проверки, нажатие «повтор» и отсутствие записи не являются доказательством непринятия. Реальный провайдер потребует собственного договора идемпотентности, account/tenant/region binding, независимого принимающего ящика и отдельного допуска к пилоту.

Метрики остаются измерениями текущего scope, а не договором доступности: проценты имеют явный знаменатель, старые baseline исключены из измеряемых длительностей, а completeness scope сам по себе не подтверждает полноту журнала. Пороги и внешние каналы оповещений должны быть согласованы оператором; эта версия не отправляет уведомлений и не обещает бизнес-SLA.
