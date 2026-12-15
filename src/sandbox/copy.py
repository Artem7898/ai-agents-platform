"""Interface copy for the isolated workflow sandbox."""

_LOCALES = {"en": 0, "es": 1, "ru": 2}

_TEXT = {
    "page_title": (
        "External operation sandbox",
        "Entorno de pruebas de operaciones externas",
        "Стенд внешних операций",
    ),
    "skip": ("Skip to content", "Ir al contenido", "Перейти к содержанию"),
    "languages": ("Language", "Idioma", "Язык"),
    "environment": ("Isolated test stand", "Entorno de pruebas aislado", "Изолированный стенд"),
    "intro": (
        "Follow a synthetic notification through a lost response and see how the retry guard "
        "prevents a duplicate dispatch.",
        "Sigue una notificación sintética tras la pérdida de una respuesta y comprueba cómo "
        "la protección de reintentos evita un envío duplicado.",
        "Проследите, что происходит с тестовым уведомлением после потери ответа и как "
        "проверка повтора предотвращает повторную отправку.",
    ),
    "scope": (
        "Synthetic data only. No mail, external requests or production access.",
        "Solo datos sintéticos. Sin correo, solicitudes externas ni acceso a producción.",
        "Только синтетические данные. Без писем, внешних запросов и доступа к рабочей среде.",
    ),
    "scenario": ("Test scenario", "Escenario de prueba", "Сценарий проверки"),
    "steps": ("Scenario steps", "Pasos del escenario", "Шаги сценария"),
    "step_account": ("Test account", "Cuenta de prueba", "Тестовая учётная запись"),
    "step_run": ("Record intent", "Registrar intención", "Запись намерения"),
    "step_fault": ("Lose response", "Perder respuesta", "Потеря ответа"),
    "step_retry": ("Check retry", "Comprobar reintento", "Проверка повтора"),
    "register": (
        "Create test account",
        "Crear cuenta de prueba",
        "Создать тестовую учётную запись",
    ),
    "register_title": (
        "Start an isolated session",
        "Inicia una sesión aislada",
        "Начните изолированный сеанс",
    ),
    "register_description": (
        "Create a temporary tester identity for this scenario. The session lasts up to "
        "one hour and needs no password, email address or API key.",
        "Crea una identidad de prueba temporal para este escenario. La sesión dura hasta "
        "una hora y no requiere contraseña, correo electrónico ni clave de API.",
        "Создайте временную тестовую учётную запись для этого сценария. Сеанс длится до "
        "часа. Пароль, адрес электронной почты и ключ API не нужны.",
    ),
    "run": (
        "Run synthetic workflow",
        "Ejecutar flujo de trabajo sintético",
        "Запустить синтетический сценарий",
    ),
    "run_title": (
        "Record a notification intent",
        "Registra una intención de notificación",
        "Запишите намерение отправить уведомление",
    ),
    "run_description": (
        "Run the fixed workflow to record one synthetic notification intent. The operation "
        "gets its own identity and journal.",
        "Ejecuta el flujo predefinido para registrar una intención de notificación sintética. "
        "La operación recibe su propio identificador y registro.",
        "Запустите готовый сценарий для записи одного тестового уведомления. У операции "
        "будут собственный идентификатор и журнал.",
    ),
    "fault": (
        "Simulate lost response",
        "Simular pérdida de respuesta",
        "Имитировать потерю ответа",
    ),
    "fault_title": (
        "Let the dispatch lease expire",
        "Deja vencer el permiso temporal de envío",
        "Дождитесь истечения срока разрешения на отправку",
    ),
    "fault_description": (
        "Start a simulated dispatch and let its three-second lease expire without a response. "
        "The journal will show that the delivery outcome is unknown.",
        "Inicia un envío simulado y deja que su permiso temporal de tres segundos venza sin "
        "respuesta. El registro mostrará que se desconoce el resultado de la entrega.",
        "Начните имитацию отправки. Через три секунды разрешение на неё истечёт. Если ответ "
        "так и не записан, журнал покажет, что исход доставки неизвестен.",
    ),
    "retry": (
        "Check retry safety",
        "Comprobar seguridad del reintento",
        "Проверить безопасность повтора",
    ),
    "retry_title": (
        "Check whether dispatch can be repeated",
        "Comprueba si se puede repetir el envío",
        "Проверьте, можно ли повторить отправку",
    ),
    "retry_description": (
        "Ask the simulated provider about the first dispatch. Strict policy allows another "
        "attempt only when evidence shows the original was not accepted.",
        "Consulta al proveedor simulado sobre el primer envío. La política estricta permite "
        "otro intento únicamente si hay pruebas de que el primero no fue aceptado.",
        "Запросите сведения о первой отправке у имитатора провайдера. Строгая политика "
        "разрешает новый вызов только при наличии доказательств, что первый не приняли.",
    ),
    "denied_title": ("Retry blocked", "Reintento bloqueado", "Повтор заблокирован"),
    "denied_description": (
        "The provider returned an unknown outcome. Strict policy blocked another dispatch, "
        "so the dispatch attempt count stayed the same.",
        "El proveedor devolvió un resultado desconocido. La política estricta bloqueó otro "
        "envío y el número de intentos se mantuvo igual.",
        "Имитатор провайдера вернул неизвестный исход. Строгая политика заблокировала "
        "повторную отправку, поэтому число попыток осталось прежним.",
    ),
    "reset": ("Reset session", "Restablecer sesión", "Сбросить сеанс"),
    "reset_hint": (
        "To repeat the scenario, reset this session and create another test account.",
        "Para repetir el escenario, restablece la sesión y crea otra cuenta de prueba.",
        "Чтобы повторить сценарий, сбросьте сеанс и создайте новую тестовую учётную запись.",
    ),
    "paused_title": (
        "The scenario needs a fresh session",
        "El escenario necesita una sesión nueva",
        "Для сценария нужен новый сеанс",
    ),
    "state_title": ("Recorded state", "Estado registrado", "Состояние по журналу"),
    "tester_label": ("Tester", "Identidad de prueba", "Тестовая учётная запись"),
    "guest": ("Guest", "Invitado", "Гость"),
    "workflow": ("Workflow run", "Ejecución del flujo", "Запуск сценария"),
    "run_id": ("Run ID", "ID de ejecución", "ID запуска"),
    "operation": ("External operation", "Operación externa", "Внешняя операция"),
    "operation_id": ("Operation ID", "ID de operación", "ID операции"),
    "workflow_explanation": (
        "Workflow completion confirms that the intent was saved. Delivery has a separate "
        "state and requires its own evidence.",
        "La finalización del flujo confirma que se guardó la intención. La entrega tiene "
        "un estado propio y requiere sus propias pruebas.",
        "Завершение сценария подтверждает запись намерения. Состояние доставки "
        "учитывается отдельно и требует собственных подтверждений.",
    ),
    "not_created": ("Not created", "Sin crear", "Не создано"),
    "policy": ("Retry policy", "Política de reintentos", "Политика повторов"),
    "attempts": ("Dispatch attempts", "Intentos de envío", "Попытки отправки"),
    "checks": ("Reconciliation checks", "Comprobaciones", "Проверки исхода"),
    "journal": ("Operation journal", "Registro de la operación", "Журнал операции"),
    "journal_description": (
        "Each entry is a versioned record of a local decision or state change.",
        "Cada entrada registra una versión de una decisión local o un cambio de estado.",
        "Каждая запись фиксирует версию локального решения или изменения состояния.",
    ),
    "journal_empty": (
        "The first entry appears after the workflow records a notification intent.",
        "La primera entrada aparece cuando el flujo registra una intención de notificación.",
        "Первая запись появится, когда сценарий зафиксирует намерение отправить уведомление.",
    ),
    "journal_version": ("Version", "Versión", "Версия"),
    "journal_state": ("State", "Estado", "Состояние"),
    "journal_reason": ("Reason", "Motivo", "Причина"),
    "journal_time": ("Time · UTC", "Hora · UTC", "Время · UTC"),
    "journal_generic": (
        "The operation journal recorded this state change.",
        "El registro de la operación guardó este cambio de estado.",
        "Журнал операции зафиксировал это изменение состояния.",
    ),
    "build": ("Build details", "Datos de compilación", "Сведения о сборке"),
    "build_version": ("App version", "Versión de la aplicación", "Версия приложения"),
    "build_commit": ("Git revision", "Revisión de Git", "Ревизия Git"),
    "build_deployed": ("Deployed · UTC", "Despliegue · UTC", "Развёртывание · UTC"),
    "build_unknown": ("Unavailable", "Sin datos", "Нет данных"),
}

_RUN_STATES = {
    "pending": ("Pending", "Pendiente", "В очереди"),
    "running": ("Running", "En ejecución", "Выполняется"),
    "waiting_human": ("Waiting for review", "Pendiente de revisión", "Ожидает проверки"),
    "waiting_access": ("Waiting for access", "Pendiente de acceso", "Ожидает доступа"),
    "completed": ("Completed", "Completado", "Завершён"),
    "failed": ("Failed", "Fallido", "Завершился с ошибкой"),
    "cancelled": ("Cancelled", "Cancelado", "Отменён"),
}

_OPERATION_STATES = {
    "intent_recorded": ("Intent recorded", "Intención registrada", "Намерение записано"),
    "dispatching": ("Dispatching", "Enviando", "Отправка"),
    "accepted": ("Accepted", "Aceptada", "Принята"),
    "outcome_unknown": ("Outcome unknown", "Resultado desconocido", "Исход неизвестен"),
    "reconciling": ("Checking outcome", "Comprobando resultado", "Проверка исхода"),
    "not_accepted_proven": (
        "Non-acceptance confirmed",
        "No aceptación confirmada",
        "Непринятие подтверждено",
    ),
    "retry_authorized": ("Retry authorized", "Reintento autorizado", "Повтор разрешён"),
    "review_required": ("Review required", "Revisión necesaria", "Требуется проверка"),
    "held": ("On hold", "En espera", "Приостановлена"),
}

_REASONS = {
    "intent_recorded": (
        "The workflow saved one synthetic notification intent.",
        "El flujo guardó una intención de notificación sintética.",
        "Сценарий записал одно намерение отправить тестовое уведомление.",
    ),
    "dispatch_claimed": (
        "The simulator acquired a short lease for one dispatch attempt.",
        "El simulador obtuvo un permiso temporal para un intento de envío.",
        "Имитатор получил временное разрешение на одну попытку отправки.",
    ),
    "lease_expired": (
        "The dispatch lease expired before a response was recorded. Delivery remains unknown.",
        "El permiso temporal de envío venció antes de registrar una respuesta. Se desconoce "
        "si se entregó la notificación.",
        "Срок разрешения на отправку истёк до записи ответа. Исход доставки неизвестен.",
    ),
    "review_queued": (
        "The tester requested a safety check. Dispatch is still on hold pending evidence.",
        "Se solicitó una comprobación de seguridad. El envío sigue en pausa a la espera de pruebas.",
        "Запрошена проверка безопасности повтора. Отправка приостановлена до получения сведений.",
    ),
    "reconciliation_claimed": (
        "The system started checking the outcome of the original dispatch.",
        "El sistema empezó a comprobar el resultado del envío original.",
        "Система начала проверять исход первой отправки.",
    ),
    "reconciliation_observed": (
        "The simulated provider returned its finding about the first dispatch.",
        "El proveedor simulado devolvió su conclusión sobre el primer envío.",
        "Имитатор провайдера вернул результат проверки первой отправки.",
    ),
    "dispatch_observed": (
        "The system recorded the simulated dispatch result.",
        "El sistema guardó el resultado del envío simulado.",
        "Система записала результат имитации отправки.",
    ),
    "provider_evidence_observed": (
        "The system recorded the simulated provider's finding.",
        "El sistema guardó el resultado de la consulta al proveedor simulado.",
        "Система записала результат запроса к имитатору провайдера.",
    ),
    "retry_denied": (
        "Strict policy blocked a duplicate attempt while the original outcome was uncertain.",
        "La política estricta bloqueó otro intento mientras se desconocía el resultado original.",
        "Строгая политика заблокировала повтор, поскольку исход первой попытки неизвестен.",
    ),
}

_ERRORS = {
    "conflict": (
        "The scenario changed before this action completed. Review the current state and try again.",
        "El escenario cambió antes de que terminara la acción. Revisa el estado actual y vuelve "
        "a intentarlo.",
        "Сценарий изменился до завершения действия. Проверьте текущее состояние и повторите "
        "попытку.",
    ),
    "unavailable": (
        "The sandbox could not complete this action. Try again later.",
        "El entorno de pruebas no pudo completar la acción. Inténtalo más tarde.",
        "Стенд не смог завершить действие. Повторите попытку позже.",
    ),
    "throttle": (
        "Too many sandbox requests. Wait a moment before trying again.",
        "Demasiadas solicitudes al entorno de pruebas. Espera un momento antes de reintentar.",
        "Слишком много запросов к стенду. Подождите немного и повторите попытку.",
    ),
}


def page_copy(locale: str) -> dict[str, str | dict[str, str]]:
    """Select a supported UI language, with English as the default."""
    index = _LOCALES.get(locale, 0)
    return {
        **{key: text[index] for key, text in _TEXT.items()},
        "run_states": {key: text[index] for key, text in _RUN_STATES.items()},
        "operation_states": {key: text[index] for key, text in _OPERATION_STATES.items()},
        "reasons": {key: text[index] for key, text in _REASONS.items()},
        "errors": {key: text[index] for key, text in _ERRORS.items()},
    }
