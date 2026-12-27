"""Localized copy for the native external-operation console."""

LOCALE_COOKIE = "agentops_locale"
LANGUAGE_OPTIONS = (("en", "English"), ("es", "Español"), ("ru", "Русский"))
_LOCALE_INDEX = {code: index for index, (code, _) in enumerate(LANGUAGE_OPTIONS)}
DEFAULT_LOCALE = "en"


_PAGE_COPY = {
    "page_title": ("External operations", "Operaciones externas", "Внешние операции"),
    "skip": ("Skip to content", "Ir al contenido", "Перейти к содержимому"),
    "subtitle": (
        "Review outcomes and retry permissions",
        "Revisión de resultados y permisos de reintento",
        "Проверка результата и разрешений на повтор",
    ),
    "back": ("Back to console", "Volver a la consola", "Вернуться в консоль"),
    "signed_out_title": ("Sign-in required", "Debes iniciar sesión", "Требуется вход"),
    "signed_out_text": (
        "Sign in to AgentOps with your account and reopen this page.",
        "Inicia sesión en AgentOps con tu cuenta y vuelve a abrir esta página.",
        "Войдите в AgentOps своей учётной записью и откройте эту страницу снова.",
    ),
    "signed_out_link": (
        "Open AgentOps console",
        "Abrir la consola de AgentOps",
        "Открыть консоль AgentOps",
    ),
    "provider_title": ("Test provider.", "Proveedor de prueba.", "Тестовый провайдер."),
    "provider_scope": (
        "This provider sends no real emails. ACCEPTED confirms that the test provider "
        "accepted the request. It does not confirm delivery to an inbox or that anyone "
        "read the message.",
        "Este proveedor no envía correos reales. ACCEPTED confirma que el proveedor de "
        "prueba aceptó la solicitud. No confirma la entrega en un buzón ni que alguien "
        "haya leído el mensaje.",
        "Реальные письма не отправляются. ACCEPTED подтверждает приём тестовым "
        "провайдером; это не доставка в почтовый ящик и не прочтение.",
    ),
    "snapshot": ("Status snapshot", "Estado al momento de la consulta", "Снимок состояния"),
    "snapshot_help": (
        "The data stays the same while you fill out the form.",
        "Los datos se mantienen mientras completas el formulario.",
        "Данные не обновляются во время заполнения формы.",
    ),
    "refresh": ("Refresh status", "Actualizar estado", "Обновить состояние"),
    "operations": ("Operations", "Operaciones", "Операций"),
    "unknown": ("Unknown outcome", "Resultado desconocido", "Неизвестный результат"),
    "require_review": ("Require review", "Requieren revisión", "Требуют проверки"),
    "oldest_unknown": (
        "Age of oldest unknown outcome, s",
        "Antigüedad del resultado desconocido más antiguo, s",
        "Возраст старейшего неизвестного, с",
    ),
    "reconciliations": ("Reconciliations", "Conciliaciones", "Сверок"),
    "past_due": ("Past review deadline", "Fuera del plazo de revisión", "Дольше срока проверки"),
    "threshold": ("Threshold", "Umbral", "Порог"),
    "seconds": ("s", "s", "с"),
    "mine": ("My operations", "Mis operaciones", "Мои операции"),
    "due_review": ("Timely review required", "Revisión urgente", "Нужна своевременная проверка"),
    "empty_list": (
        "No operations yet. A new workflow with the test tool enabled will record an intent.",
        "Aún no hay operaciones. Un nuevo flujo de trabajo con la herramienta de prueba "
        "habilitada registrará una intención.",
        "Операций пока нет. Новый workflow с включённым тестовым инструментом создаст намерение.",
    ),
    "list_truncated": (
        "Showing the latest 100 operations. Use the API to view more pages.",
        "Se muestran las 100 operaciones más recientes. Usa la API para consultar más páginas.",
        "Показаны последние 100 операций. API поддерживает постраничный просмотр.",
    ),
    "version": ("version", "versión", "версия"),
    "version_title": ("Version", "Versión", "Версия"),
    "expired_lease": (
        "Processing may have been interrupted. Reconcile the outcome before making a new decision.",
        "Es posible que el procesamiento se haya interrumpido. Concilia el resultado "
        "antes de tomar otra decisión.",
        "Обработка могла прерваться. Сверка должна установить результат перед новым решением.",
    ),
    "overdue_prefix": (
        "The outcome has been unknown for more than",
        "El resultado lleva sin conocerse más de",
        "Результат остаётся неизвестным дольше",
    ),
    "overdue_help": (
        "Review is required. Waiting does not authorize a retry.",
        "Se requiere una revisión. La espera no autoriza un reintento.",
        "Требуется проверка; срок ожидания сам по себе не разрешает повтор.",
    ),
    "operation": ("Operation", "Operación", "Операция"),
    "approval": ("Approval ID", "ID de aprobación", "ID одобрения"),
    "initial_approval": (
        "First dispatch requires approval",
        "El primer envío requiere aprobación",
        "Для первой отправки требуется одобрение",
    ),
    "revoke": ("Revoke approval", "Revocar aprobación", "Отозвать одобрение"),
    "revoke_available": ("Can revoke", "Revocación disponible", "Можно отозвать"),
    "revoked": ("Approval revoked", "Aprobación revocada", "Одобрение отозвано"),
    "revoke_help": (
        "This applies only to the approval shown here. The worker can still receive a "
        "response if dispatch was already authorized. Revoking does not recall a request.",
        "Solo se revoca la aprobación indicada. El proceso aún puede recibir una respuesta "
        "si el envío ya se autorizó. La revocación no anula una solicitud enviada.",
        "Отзыв относится только к указанному одобрению. Если отправка уже разрешена, "
        "воркер может получить ответ. Отзыв не отменяет отправленный запрос.",
    ),
    "reason_code": ("Reason for revoking", "Motivo de revocación", "Причина отзыва"),
    "choose_reason": ("Choose a reason", "Elige un motivo", "Выберите причину"),
    "changed_mind": ("Changed my mind", "Cambié de opinión", "Изменил решение"),
    "incorrect_content": ("Incorrect content", "Contenido incorrecto", "Ошибка в содержимом"),
    "incorrect_recipient": ("Wrong recipient", "Destinatario incorrecto", "Неверный получатель"),
    "other": ("Other", "Otro", "Другое"),
    "notice_blocked": (
        "Approval revoked. Dispatch under this approval was prevented.",
        "Aprobación revocada. Se impidió el envío con esta aprobación.",
        "Одобрение отозвано. Отправка по этому одобрению остановлена.",
    ),
    "notice_prior_unknown": (
        "The outcome of a previous attempt is still unknown.",
        "El resultado de un intento anterior aún se desconoce.",
        "Результат предыдущей попытки остаётся неизвестным.",
    ),
    "notice_unknown": (
        "Revocation recorded. The request may have reached the provider. The outcome is unknown.",
        "Revocación registrada. La solicitud pudo llegar al proveedor. El resultado se desconoce.",
        "Отзыв зарегистрирован. Запрос мог уйти провайдеру. Результат пока неизвестен.",
    ),
    "notice_rejected": (
        "The provider confirmed non-acceptance. A retry requires fresh approval.",
        "El proveedor confirmó que no aceptó la solicitud. El reintento requiere otra aprobación.",
        "Провайдер подтвердил, что запрос не принят. Для повтора нужно новое одобрение.",
    ),
    "notice_accepted": (
        "Revocation recorded. The provider confirmed acceptance. Delivery is unconfirmed.",
        "Revocación registrada. El proveedor confirmó la aceptación. La entrega no está confirmada.",
        "Отзыв зарегистрирован. Провайдер подтвердил приём запроса. Доставка не подтверждена.",
    ),
    "notice_previous": (
        "A previous approval was revoked. See the history for details.",
        "Se revocó una aprobación anterior. Consulta el historial para ver los detalles.",
        "Предыдущее одобрение отозвано. Подробности доступны в истории.",
    ),
    "error_revocation": (
        "Could not revoke this approval. Refresh the page and explicitly choose the action again.",
        "No se pudo revocar esta aprobación. Actualiza la página y vuelve a elegir la acción.",
        "Не удалось отозвать это одобрение. Обновите страницу и выберите действие заново.",
    ),
    "revocations": ("Revocation history", "Historial de revocaciones", "История отзывов"),
    "revocation_pages": (
        "View all revocations in the API",
        "Consultar todas las revocaciones en la API",
        "Все отзывы с постраничной загрузкой в API",
    ),
    "reviewer": ("Reviewer ID", "ID del revisor", "ID проверяющего"),
    "attempt_id": ("Attempt ID", "ID del intento", "ID попытки"),
    "phase": ("Phase at revocation", "Fase al revocar", "Фаза при отзыве"),
    "local_effect": ("Local effect", "Efecto local", "Локальный результат"),
    "blocked_before_dispatch": (
        "Blocked before dispatch",
        "Bloqueado antes del envío",
        "Заблокировано до отправки",
    ),
    "revoked_after_dispatch": (
        "Revoked after local authorization",
        "Revocada después de la autorización local",
        "Отозвано после локального разрешения отправки",
    ),
    "already_accepted": (
        "Acceptance already confirmed",
        "Aceptación ya confirmada",
        "Приём уже был подтверждён",
    ),
    "prior_outcome_uncertain": (
        "Prior outcome uncertain",
        "Resultado anterior incierto",
        "Предыдущий исход неизвестен",
    ),
    "dispatch_authorized": (
        "Dispatch authorized locally",
        "Envío autorizado localmente",
        "Отправка разрешена локально",
    ),
    "timing_help": (
        "Local timestamps do not establish when the provider received a request. "
        "Earlier attempts may lack timestamps for these phases.",
        "Las horas locales no indican cuándo recibió el proveedor la solicitud. "
        "Los intentos anteriores pueden carecer de estas marcas de tiempo.",
        "Локальное время не устанавливает момент приёма запроса провайдером. "
        "Для старых попыток время этих фаз может быть неизвестно.",
    ),
    "run_node": ("Run / node", "Ejecución / nodo", "Запуск / узел"),
    "key": ("Key", "Clave", "Ключ"),
    "recipient": ("Recipient", "Destinatario", "Получатель"),
    "policy_version": ("Policy / version", "Política / versión", "Политика / версия"),
    "idempotency": (
        "Provider idempotency",
        "Idempotencia del proveedor",
        "Идемпотентность провайдера",
    ),
    "declared": ("declared,not declared", "declarada,no declarada", "заявлена,не заявлена"),
    "window_expiry": (
        "Retry window expiration",
        "Vencimiento del plazo de reintento",
        "Истечение окна повтора",
    ),
    "window_closed": ("Window closed", "Plazo cerrado", "Окно не открыто"),
    "payload_hash": ("Payload hash", "Hash de los datos", "Хэш данных"),
    "provider_confirmation": (
        "Provider confirmation",
        "Confirmación del proveedor",
        "Подтверждение провайдера",
    ),
    "none_yet": ("None yet", "Aún no disponible", "Пока нет"),
    "last_observation": ("Last observation", "Última observación", "Последнее наблюдение"),
    "last_authoritative": (
        "Last authoritative confirmation",
        "Última confirmación autoritativa",
        "Последнее авторитетное подтверждение",
    ),
    "age": ("age", "antigüedad", "возраст"),
    "strict_help": (
        "A missing provider record does not prove the request was never sent. Under the "
        "strict policy, an unknown outcome prevents retrying without evidence.",
        "La falta de un registro del proveedor no demuestra que la solicitud no se haya "
        "enviado. La política estricta impide reintentar un resultado desconocido sin "
        "pruebas.",
        "Отсутствие записи у провайдера не доказывает, что отправки не было. В строгом "
        "режиме неизвестный результат не разрешает слепой повтор.",
    ),
    "operator": ("Operator decision", "Decisión del operador", "Решение оператора"),
    "decision_version": (
        "This decision applies to version",
        "Esta decisión corresponde a la versión",
        "Решение относится к версии",
    ),
    "decision_version_help": (
        "If the state changes, the server will reject the stale command. "
        "Permission to retry does not prove the provider rejected the original "
        "request.",
        "Si cambia el estado, el servidor rechazará la orden desactualizada. El "
        "permiso para reintentar no prueba que el proveedor haya rechazado la "
        "solicitud original.",
        "При изменении состояния сервер отклонит устаревшую команду. Разрешение "
        "на повтор не является доказательством непринятия.",
    ),
    "previous_decision": (
        "Your previous selection",
        "Tu selección anterior",
        "Ваш предыдущий выбор",
    ),
    "previous_help": (
        "If the state has changed, choose the action again.",
        "Si ha cambiado el estado, vuelve a elegir la acción.",
        "При изменении состояния выберите действие заново.",
    ),
    "action": ("Action", "Acción", "Действие"),
    "choose_action": (
        "Choose an action after reviewing the data",
        "Elige una acción después de revisar los datos",
        "Выберите действие после проверки данных",
    ),
    "unavailable": ("currently unavailable", "no disponible por el momento", "пока недоступно"),
    "options_help": (
        "These actions are available for this snapshot. The worker will recheck "
        "permissions, evidence and the idempotency window.",
        "Estas acciones corresponden al estado consultado. El proceso de trabajo volverá "
        "a verificar los permisos, las pruebas y el plazo de idempotencia.",
        "Доступность показана для этого снимка. Окончательные права, доказательства и "
        "срок идемпотентности повторно проверит worker.",
    ),
    "reason": (
        "Reason without personal data or secrets",
        "Motivo sin datos personales ni secretos",
        "Обоснование без персональных данных и секретов",
    ),
    "submit": ("Record decision", "Registrar decisión", "Записать решение"),
    "permissions": (
        "You can view the history. To record decisions, ask an administrator for the "
        "reviewer role.",
        "Puedes consultar el historial. Para registrar decisiones, solicita el rol de "
        "revisor a un administrador.",
        "Вы можете просматривать историю. Для решений попросите администратора назначить "
        "роль проверяющего.",
    ),
    "attempts": ("Dispatch attempts", "Intentos de envío", "Попытки отправки"),
    "attempts_region": (
        "Attempts table with horizontal scrolling",
        "Tabla de intentos con desplazamiento horizontal",
        "Таблица попыток с горизонтальной прокруткой",
    ),
    "attempt_number": ("No.", "N.º", "№"),
    "attempt_start": ("Attempt claimed", "Intento reservado", "Захват попытки"),
    "response": ("Response", "Respuesta", "Ответ"),
    "transport": ("Transport outcome", "Resultado del transporte", "Результат транспорта"),
    "provider_reference": ("Provider reference", "Referencia del proveedor", "Ссылка провайдера"),
    "no_attempts": ("No attempts yet.", "Aún no ha habido intentos.", "Попыток ещё не было."),
    "attempts_truncated": (
        "Showing the latest 200 attempts.",
        "Se muestran los 200 intentos más recientes.",
        "Показаны последние 200 попыток.",
    ),
    "evidence": ("Provider evidence", "Pruebas del proveedor", "Доказательства провайдера"),
    "received": ("Received", "Recibido", "Получено"),
    "provider_time": ("provider time", "hora del proveedor", "время провайдера"),
    "unspecified": ("unspecified", "sin especificar", "не указано"),
    "authoritative": ("Authoritative", "Autoritativa", "Авторитетное"),
    "yesno": ("yes,no", "sí,no", "да,нет"),
    "completeness_scope": ("completeness scope", "alcance de la cobertura", "область полноты"),
    "no_evidence": (
        "No evidence yet. A lack of evidence does not mean the provider refused the request.",
        "Aún no hay pruebas. La falta de pruebas no implica que el proveedor haya "
        "rechazado la solicitud.",
        "Пока нет доказательств. Отсутствие не означает отказ.",
    ),
    "evidence_truncated": (
        "Showing the latest 200 pieces of evidence.",
        "Se muestran las 200 pruebas más recientes.",
        "Показаны последние 200 доказательств.",
    ),
    "transitions": ("Transition history", "Historial de transiciones", "История переходов"),
    "history_incomplete": (
        "History before the journal started is incomplete. The imported baseline "
        "does not confirm any earlier actions.",
        "El historial anterior al inicio del registro está incompleto. El estado "
        "inicial importado no confirma acciones anteriores.",
        "История до начала журнала неполная. Импортированная исходная точка не "
        "подтверждает прошлые действия.",
    ),
    "initial": ("start", "inicio", "начало"),
    "no_transitions": (
        "No transitions recorded yet.",
        "Aún no se han registrado transiciones.",
        "Переходы ещё не зарегистрированы.",
    ),
    "transitions_truncated": (
        "Showing the latest 200 transitions. Earlier entries are omitted here.",
        "Se muestran las 200 transiciones más recientes. Aquí se omiten las entradas anteriores.",
        "Показаны последние 200 переходов. Это неполная история.",
    ),
    "history_api": (
        "View paginated journal in the API",
        "Consultar el registro paginado en la API",
        "Просмотреть журнал с постраничной загрузкой в API",
    ),
    "decision_audit": ("Decision audit", "Auditoría de decisiones", "Аудит решений"),
    "expected_version": ("expected version", "versión esperada", "ожидаемая версия"),
    "no_decisions": ("No decisions yet.", "Aún no hay decisiones.", "Решений ещё не было."),
    "decisions_truncated": (
        "Showing the latest 200 decisions.",
        "Se muestran las 200 decisiones más recientes.",
        "Показаны последние 200 решений.",
    ),
    "choose_operation": ("Choose an operation", "Elige una operación", "Выберите операцию"),
    "choose_operation_help": (
        "Its status, attempts and provider confirmations will appear here.",
        "Aquí aparecerán su estado, sus intentos y las confirmaciones del proveedor.",
        "Здесь появятся её состояние, попытки и подтверждения провайдера.",
    ),
    "locale": ("Language", "Idioma", "Язык"),
    "apply_locale": ("Apply language", "Aplicar idioma", "Применить язык"),
    "invalid_locale": (
        "Choose an available language.",
        "Elige un idioma disponible.",
        "Выберите один из доступных языков.",
    ),
    "decision_held": (
        "Hold recorded. The platform pauses new attempts while the operation is on "
        "hold. The external outcome may still be unknown.",
        "Pausa registrada. La plataforma detiene los nuevos intentos mientras la "
        "operación permanece pausada. El resultado externo todavía puede ser "
        "desconocido.",
        "Удержание сохранено. Новые попытки платформы остановлены, пока операция "
        "удерживается. Внешний результат может оставаться неизвестным.",
    ),
    "decision_queued": (
        "Decision recorded and awaiting worker validation. The button only records your decision.",
        "La decisión se ha registrado y está pendiente de verificación por el proceso "
        "de trabajo. El botón solo registra tu decisión.",
        "Решение записано и ожидает проверки worker. Нажатие кнопки само по себе не "
        "отправляет письмо.",
    ),
    "decision_denied": (
        "The current policy or permissions prevented the retry.",
        "La política o los permisos actuales impidieron el reintento.",
        "Решение обработано: повтор не разрешён текущей политикой или полномочиями.",
    ),
    "decision_superseded": (
        "New evidence or a more recent decision superseded this decision.",
        "Nuevas pruebas o una decisión más reciente sustituyeron esta decisión.",
        "Решение заменено новыми доказательствами или более поздним решением.",
    ),
    "decision_stale": (
        "The decision referred to an earlier state version and was not applied.",
        "La decisión hacía referencia a una versión anterior del estado y no se aplicó.",
        "Решение не применено: его версия состояния устарела.",
    ),
    "decision_saved": (
        "Decision recorded. Check the operation's current state below.",
        "Decisión registrada. Consulta el estado actual de la operación abajo.",
        "Решение сохранено. Проверьте актуальное состояние операции ниже.",
    ),
    "error_denied": (
        "The current policy or operation state rejected the decision.",
        "La política o el estado actual de la operación impidieron aplicar la decisión.",
        "Решение отклонено текущей политикой или состоянием операции.",
    ),
    "error_invalid": (
        "Check the command and state version. Your text is still in the form.",
        "Revisa la orden y la versión del estado. Tu texto sigue en el formulario.",
        "Проверьте команду и версию состояния. Введённый текст сохранён в форме.",
    ),
    "error_permission": (
        "Recording decisions requires the reviewer role. Contact an administrator.",
        "Para registrar decisiones se necesita el rol de revisor. Ponte en contacto "
        "con un administrador.",
        "Для решений требуется роль проверяющего. Обратитесь к администратору.",
    ),
    "error_stale": (
        "The state changed. Review the latest data below and choose an action again. Your "
        "text is still in the form.",
        "El estado cambió. Revisa los datos actualizados abajo y vuelve a elegir una "
        "acción. Tu texto sigue en el formulario.",
        "Состояние изменилось. Ниже показаны свежие данные. Проверьте их и явно выберите "
        "действие ещё раз; введённый текст сохранён.",
    ),
    "error_rejected": (
        "The command was rejected. Your text is still in the form.",
        "Se rechazó la orden. Tu texto sigue en el formulario.",
        "Команда не принята. Введённый текст сохранён в форме.",
    ),
}

# The API retains its existing copy. Translate only display labels from its
# serialized rows when rendering the native console.
_OPERATION_LABELS = {
    "Ожидается одобрение": ("Awaiting approval", "En espera de aprobación", "Ожидается одобрение"),
    "Для первой отправки требуется одобрение.": (
        "First dispatch requires approval.",
        "El primer envío requiere aprobación.",
        "Для первой отправки требуется одобрение.",
    ),
    "Одобрить первую отправку": (
        "Approve first dispatch",
        "Aprobar primer envío",
        "Одобрить первую отправку",
    ),
    "Воркер повторно проверит разрешение перед отправкой.": (
        "The worker will verify your approval again before dispatch.",
        "El proceso volverá a comprobar la aprobación antes de enviar.",
        "Воркер повторно проверит разрешение перед отправкой.",
    ),
    "После отзыва повтор требует доказанного непринятия и нового решения.": (
        "After revocation, a retry needs proof of non-acceptance and a new decision.",
        "Tras revocar, el reintento requiere una prueba de no aceptación y una nueva decisión.",
        "После отзыва повтор требует доказанного непринятия и нового решения.",
    ),
    "Попытка подготовлена": ("Attempt claimed", "Intento reservado", "Попытка подготовлена"),
    "Воркер получил задачу. Пока отправка не разрешена, отзыв может остановить попытку.": (
        "The worker claimed this attempt. Revoking before dispatch authorization can stop it.",
        "El proceso reservó el intento. Revocar antes de autorizar el envío puede detenerlo.",
        "Воркер получил задачу. Пока отправка не разрешена, отзыв может остановить попытку.",
    ),
    "Локальное разрешение на отправку записано": (
        "Local dispatch authorization recorded",
        "Autorización de envío local registrada",
        "Локальное разрешение на отправку записано",
    ),
    "Отзыв одобрения зарегистрирован": (
        "Approval revocation recorded",
        "Revocación de la aprobación registrada",
        "Отзыв одобрения зарегистрирован",
    ),
    "Намерение записано": ("Intent recorded", "Intención registrada", "Намерение записано"),
    "Дождитесь обработки отдельным worker или установите удержание.": (
        "Wait for a worker to process the intent or place it on hold.",
        "Espera a que el proceso de trabajo tramite la intención o ponla en pausa.",
        "Дождитесь обработки отдельным worker или установите удержание.",
    ),
    "Запрос выполняется": ("Request in progress", "Solicitud en curso", "Запрос выполняется"),
    "Дождитесь результата. Повторный запрос сейчас не требуется.": (
        "Wait for the outcome before issuing another request.",
        "Espera el resultado antes de emitir otra solicitud.",
        "Дождитесь результата. Повторный запрос сейчас не требуется.",
    ),
    "Приём подтверждён": ("Acceptance confirmed", "Aceptación confirmada", "Приём подтверждён"),
    "Повтор не требуется. Приём не подтверждает доставку или прочтение.": (
        "No retry is required. "
        "Acceptance confirms "
        "receipt by the provider "
        "only. It does not "
        "establish delivery or "
        "that anyone read the "
        "message.",
        "No hace falta reintentar. "
        "La aceptación solo "
        "confirma que el proveedor "
        "recibió la solicitud. No "
        "demuestra la entrega ni "
        "la lectura.",
        "Повтор не требуется. Приём не подтверждает доставку или прочтение.",
    ),
    "Результат неизвестен": ("Outcome unknown", "Resultado desconocido", "Результат неизвестен"),
    "Запросите сверку. Отсутствие записи не доказывает непринятие.": (
        "Request reconciliation. A "
        "missing record does not prove "
        "that the provider declined to "
        "accept the request.",
        "Solicita una conciliación. La "
        "falta de un registro no prueba "
        "que el proveedor haya "
        "rechazado la solicitud.",
        "Запросите сверку. Отсутствие записи не доказывает непринятие.",
    ),
    "Идёт сверка": ("Reconciliation in progress", "Conciliación en curso", "Идёт сверка"),
    "Дождитесь нового наблюдения и обновите состояние.": (
        "Wait for a new observation and refresh the state.",
        "Espera una nueva observación y actualiza el estado.",
        "Дождитесь нового наблюдения и обновите состояние.",
    ),
    "Непринятие подтверждено": (
        "Non-acceptance confirmed",
        "Falta de aceptación confirmada",
        "Непринятие подтверждено",
    ),
    "Проверьте доступность повтора. Перед отправкой worker снова сверит результат.": (
        "Check retry availability. The worker will recheck the evidence before sending.",
        "Consulta si es posible reintentar. El proceso verificará las pruebas antes del envío.",
        "Проверьте доступность повтора. Перед отправкой worker снова сверит результат.",
    ),
    "Нужна проверка": ("Review required", "Revisión necesaria", "Нужна проверка"),
    "Изучите наблюдения и запросите сверку либо установите удержание.": (
        "Review the observations and request reconciliation or place the operation on hold.",
        "Revisa las observaciones y solicita una conciliación o pon la operación en pausa.",
        "Изучите наблюдения и запросите сверку либо установите удержание.",
    ),
    "Решение ожидает проверки": (
        "Decision awaiting review",
        "Decisión pendiente de revisión",
        "Решение ожидает проверки",
    ),
    "Worker сверит результат перед действием. Нажатие кнопки не отправляет запрос.": (
        "The worker will verify the outcome before acting. The button only records your decision.",
        "El proceso de "
        "trabajo "
        "verificará el "
        "resultado "
        "antes de "
        "actuar. El "
        "botón solo "
        "registra tu "
        "decisión.",
        "Worker сверит результат перед действием. Нажатие кнопки не отправляет запрос.",
    ),
    "Удерживается": ("On hold", "En pausa", "Удерживается"),
    "Новые попытки остановлены. Внешний результат может оставаться неизвестным.": (
        "New attempts are paused. The external outcome may still be unknown.",
        "Los nuevos intentos se han pausado. El resultado externo todavía puede ser desconocido.",
        "Новые попытки остановлены. Внешний результат может оставаться неизвестным.",
    ),
    "Текущее состояние не разрешает новый запрос решения.": (
        "The current state prevents a new decision request.",
        "El estado actual impide solicitar otra decisión.",
        "Текущее состояние не разрешает новый запрос решения.",
    ),
    "Решение уже ожидает обработки. Обновите состояние или установите удержание.": (
        "A decision is already pending. Refresh the state or place the operation on hold.",
        "Ya hay una decisión pendiente. Actualiza el estado o pon la operación en pausa.",
        "Решение уже ожидает обработки. Обновите состояние или установите удержание.",
    ),
    "Подтверждённой попытки ещё нет. Повтор не требуется.": (
        "No confirmed attempt has been made yet. A retry is unnecessary.",
        "Aún no hay ningún intento confirmado. No hace falta reintentar.",
        "Подтверждённой попытки ещё нет. Повтор не требуется.",
    ),
    "Сначала запросите сверку: непринятие пока не подтверждено.": (
        "Request reconciliation first. Non-acceptance remains unconfirmed.",
        "Solicita primero una "
        "conciliación. Aún queda por "
        "confirmar que el proveedor no "
        "aceptó la solicitud.",
        "Сначала запросите сверку: непринятие пока не подтверждено.",
    ),
    "Действующее окно идемпотентности не подтверждено. Сначала запросите сверку.": (
        "An active idempotency window has not been confirmed. Request reconciliation first.",
        "Aún queda por "
        "confirmar que el "
        "plazo de "
        "idempotencia "
        "siga vigente. "
        "Solicita primero "
        "una "
        "conciliación.",
        "Действующее окно идемпотентности не подтверждено. Сначала запросите сверку.",
    ),
    "Запросить сверку": ("Request reconciliation", "Solicitar conciliación", "Запросить сверку"),
    "Только проверить результат у провайдера; это не повторная отправка.": (
        "Check the outcome with the provider without sending a new request.",
        "Consulta el resultado con el proveedor sin volver a enviar la solicitud.",
        "Только проверить результат у провайдера; это не повторная отправка.",
    ),
    "Удерживать": ("Place on hold", "Poner en pausa", "Удерживать"),
    "Остановить новые попытки, сохранив наблюдения и историю.": (
        "Pause new attempts and keep observations and history.",
        "Pausa los nuevos intentos y conserva las observaciones y el historial.",
        "Остановить новые попытки, сохранив наблюдения и историю.",
    ),
    "Удержание уже установлено либо текущий запрос ещё выполняется.": (
        "The operation is already on hold or the current request is still in progress.",
        "La operación ya está en pausa o la solicitud actual sigue en curso.",
        "Удержание уже установлено либо текущий запрос ещё выполняется.",
    ),
    "Запросить выполнение после восстановления доступа": (
        "Request execution after access is restored",
        "Solicitar la ejecución tras recuperar el acceso",
        "Запросить выполнение после восстановления доступа",
    ),
    "Возобновить отправку после новой сверки": (
        "Resume sending after a fresh check",
        "Reanudar el envío tras una nueva conciliación",
        "Возобновить отправку после новой сверки",
    ),
    "Запросить повтор с новой проверкой": (
        "Request retry with a fresh check",
        "Solicitar reintento con una nueva verificación",
        "Запросить повтор с новой проверкой",
    ),
    "Worker заново проверит доказательства, права и окно повтора перед действием.": (
        "The worker will recheck evidence, permissions and the retry window before acting.",
        "El proceso de "
        "trabajo volverá "
        "a verificar las "
        "pruebas, los "
        "permisos y el "
        "plazo de "
        "reintento antes "
        "de actuar.",
        "Worker заново проверит доказательства, права и окно повтора перед действием.",
    ),
    "Обновите состояние.": ("Refresh the state.", "Actualiza el estado.", "Обновите состояние."),
    "Импортирована исходная точка": (
        "Baseline imported",
        "Estado inicial importado",
        "Импортирована исходная точка",
    ),
    "Срок владения worker истёк": (
        "Worker lease expired",
        "Caducó la reserva del proceso de trabajo",
        "Срок владения worker истёк",
    ),
    "Изменилась привязка к провайдеру": (
        "Provider binding changed",
        "Cambió la vinculación con el proveedor",
        "Изменилась привязка к провайдеру",
    ),
    "Повтор не разрешён": ("Retry denied", "Reintento denegado", "Повтор не разрешён"),
    "Изменились полномочия владельца": (
        "Owner permissions changed",
        "Cambiaron los permisos del propietario",
        "Изменились полномочия владельца",
    ),
    "Исчерпан предел попыток": (
        "Attempt limit reached",
        "Se alcanzó el límite de intentos",
        "Исчерпан предел попыток",
    ),
    "Worker получил попытку": (
        "Worker claimed the attempt",
        "El proceso de trabajo reservó el intento",
        "Worker получил попытку",
    ),
    "Отправка остановлена последней проверкой": (
        "Final check stopped dispatch",
        "La verificación final detuvo el envío",
        "Отправка остановлена последней проверкой",
    ),
    "Отправка удерживается политикой доступа рабочего пространства": (
        "Workspace access policy placed dispatch on hold",
        "La política de acceso del espacio de trabajo puso el envío en pausa",
        "Отправка удерживается политикой доступа рабочего пространства",
    ),
    "Получен результат попытки": (
        "Attempt outcome received",
        "Se recibió el resultado del intento",
        "Получен результат попытки",
    ),
    "Получено наблюдение провайдера": (
        "Provider observation received",
        "Se recibió una observación del proveedor",
        "Получено наблюдение провайдера",
    ),
    "Противоречивые данные провайдера требуют проверки": (
        "Conflicting provider evidence requires review",
        "Los datos contradictorios del proveedor requieren revisión",
        "Противоречивые данные провайдера требуют проверки",
    ),
    "Исчерпан бюджет сверки": (
        "Reconciliation budget exhausted",
        "Se agotó el presupuesto de conciliación",
        "Исчерпан бюджет сверки",
    ),
    "Начата сверка": ("Reconciliation started", "Conciliación iniciada", "Начата сверка"),
    "Получен результат сверки": (
        "Reconciliation outcome received",
        "Se recibió el resultado de la conciliación",
        "Получен результат сверки",
    ),
    "Проверено условное разрешение на повтор": (
        "Conditional retry permission verified",
        "Se verificó el permiso condicional de reintento",
        "Проверено условное разрешение на повтор",
    ),
    "Решение оператора записано": (
        "Operator decision recorded",
        "Se registró la decisión del operador",
        "Решение оператора записано",
    ),
    "Оператор установил удержание": (
        "Operator placed the operation on hold",
        "El operador puso la operación en pausa",
        "Оператор установил удержание",
    ),
}


def is_supported_locale(value):
    return value in _LOCALE_INDEX


def page_copy(locale):
    index = _LOCALE_INDEX[locale]
    return {key: variants[index] for key, variants in _PAGE_COPY.items()}


def operation_label(locale, value):
    variants = _OPERATION_LABELS.get(value)
    return variants[_LOCALE_INDEX[locale]] if variants else value
