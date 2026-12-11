const observability = {
  "Monitoring data could not be loaded.": [
    "No se pudieron cargar los datos de monitorización.",
    "Не удалось загрузить данные мониторинга.",
  ],
  "Measured activity, queue signals and operational visibility.": [
    "Actividad registrada, estado de las colas e información operativa.",
    "Измеренная активность, состояние очередей и данные о работе системы.",
  ],
  "Loading monitoring data…": [
    "Cargando datos de monitorización…",
    "Загрузка данных мониторинга…",
  ],
  "API / database readiness": [
    "Disponibilidad de la API y la base de datos",
    "Готовность API и базы данных",
  ],
  "Your active runs": ["Tus ejecuciones activas", "Ваши активные запуски"],
  "Your queued tasks": ["Tus tareas en cola", "Ваши задачи в очереди"],
  "Your failed runs · 24h": [
    "Tus ejecuciones fallidas · 24 h",
    "Ваши запуски с ошибками · 24 ч",
  ],
  "Your run activity": [
    "Actividad de tus ejecuciones",
    "Активность ваших запусков",
  ],
  "Completions and failures in the last 24 hours · UTC.": [
    "Ejecuciones completadas y fallidas en las últimas 24 horas · UTC.",
    "Успешные запуски и ошибки за последние 24 часа · UTC.",
  ],
  "Hourly completed and failed runs in the last 24 hours": [
    "Ejecuciones completadas y fallidas por hora durante las últimas 24 horas",
    "Успешные запуски и ошибки по часам за последние 24 часа",
  ],
  "{time} UTC: {completed} completed, {failed} failed": [
    "{time} UTC: completadas {completed}, fallidas {failed}",
    "{time} UTC: завершено {completed}, с ошибками {failed}",
  ],
  "View hourly values": ["Ver valores por hora", "Показать значения по часам"],
  "Hour UTC": ["Hora UTC", "Час UTC"],
  "No completed activity yet": [
    "Aún no hay ejecuciones finalizadas",
    "Завершённых запусков пока нет",
  ],
  "This chart fills as your workflows complete or fail.": [
    "El gráfico se completa a medida que tus flujos terminan o fallan.",
    "На графике появятся данные по мере завершения запусков или возникновения ошибок.",
  ],
  "Signals & attention": ["Señales y avisos", "Сигналы и уведомления"],
  Review: ["Revisar", "Проверить"],
  "No attention signals": ["Sin avisos", "Нет уведомлений"],
  "No alerts are currently derived from your saved runs.": [
    "Tus ejecuciones guardadas no generan avisos en este momento.",
    "В сохранённых запусках сейчас нет событий, требующих внимания.",
  ],
  "tokens today · UTC": ["tokens de hoy · UTC", "токенов сегодня · UTC"],
  "Usage visibility": ["Consumo registrado", "Данные о расходе"],
  "Awaiting usage": [
    "Pendiente de datos de consumo",
    "Ожидание данных о расходе",
  ],
  "{count} call(s) have unknown usage. Their reservations remain held.": [
    "Llamadas con consumo desconocido: {count}. Sus reservas siguen retenidas.",
    "Вызовов с неизвестным расходом: {count}. Их резервы остаются заблокированными.",
  ],
  "Reported totals only. Estimates are not substituted for missing usage.": [
    "Solo se muestran totales declarados. Los datos de consumo que faltan no se sustituyen por estimaciones.",
    "Показаны только полученные итоги. При отсутствии данных расход не оценивается.",
  ],
  "Inspect run ledgers": [
    "Consultar los registros de ejecución",
    "Посмотреть журналы учёта запусков",
  ],
  "Knowledge integration": [
    "Integración de conocimiento",
    "Интеграция с базой знаний",
  ],
  "Search endpoint configured": [
    "Endpoint de búsqueda configurado",
    "Адрес сервиса поиска настроен",
  ],
  "No search endpoint configured": [
    "Sin endpoint de búsqueda configurado",
    "Адрес сервиса поиска не настроен",
  ],
  "Index health and document counts are not reported.": [
    "No se muestran el estado del índice ni el número de documentos.",
    "Состояние индекса и количество документов не отображаются.",
  ],
  "Infrastructure telemetry": [
    "Telemetría de infraestructura",
    "Телеметрия инфраструктуры",
  ],
  "Host CPU, GPU, memory, worker heartbeat and uptime are not measured by this view. Readiness confirms API/database access only.":
    [
      "Esta vista no mide la CPU, la GPU, la memoria, las señales de actividad de los procesos de trabajo ni el tiempo de funcionamiento. La comprobación de disponibilidad solo confirma el acceso a la API y a la base de datos.",
      "Здесь нет данных о CPU, GPU, памяти, доступности воркеров и времени безотказной работы. Проверка готовности подтверждает только доступ к API и базе данных.",
    ],
  "Monitoring unavailable": [
    "Monitorización no disponible",
    "Мониторинг недоступен",
  ],
  "Refresh to try loading your operational summary again.": [
    "Actualiza la página para volver a cargar el resumen operativo.",
    "Обновите страницу, чтобы повторить загрузку сводки.",
  ],
  "Platform operations": ["Operaciones de la plataforma", "Работа платформы"],
  "Administrator view · all owners. These totals have a different scope from your charts above.":
    [
      "Vista de administración · todos los propietarios. Estos totales tienen un alcance diferente al de tus gráficos.",
      "Вид администратора · все владельцы. У этих итогов другая область охвата, чем у ваших графиков.",
    ],
  "Staff only": ["Solo personal autorizado", "Только для сотрудников"],
  "Oldest pending command": [
    "Comando pendiente más antiguo",
    "Самая старая команда в очереди",
  ],
  "Expired processing leases": [
    "Bloqueos de procesamiento caducados",
    "Истёкшие аренды обработки",
  ],
  "Persisted token totals": [
    "Total de tokens almacenado",
    "Сохранённый суммарный расход токенов",
  ],
  "Workflow runs": [
    "Ejecuciones de flujos de trabajo",
    "Запуски рабочих процессов",
  ],
  "Queue commands": ["Comandos en cola", "Команды очереди"],
  "Collected {time}. Queue leases do not establish an idle worker’s health.": [
    "Datos recopilados a las {time}. Los bloqueos de la cola no confirman el estado de un proceso de trabajo inactivo.",
    "Данные собраны в {time}. По арендам очереди нельзя определить состояние простаивающего воркера.",
  ],
  "Loading platform operations…": [
    "Cargando operaciones de la plataforma…",
    "Загрузка данных о работе платформы…",
  ],
  "Platform-wide queue statistics are available to workspace administrators. Your personal runs and usage are shown above.":
    [
      "Los administradores del espacio de trabajo pueden ver las estadísticas globales de la cola. Arriba se muestran tus ejecuciones y tu consumo.",
      "Общая статистика очереди доступна администраторам рабочего пространства. Выше показаны ваши запуски и расход.",
    ],
  "Updates every 15 seconds · last summary {time}": [
    "Actualización cada 15 segundos · último resumen {time}",
    "Обновление каждые 15 секунд · последняя сводка {time}",
  ],
  Processing: ["En proceso", "В обработке"],
  "You do not have permission to perform this action.": [
    "No tienes permiso para realizar esta acción.",
    "У вас нет разрешения на выполнение этого действия.",
  ],
  "Authentication credentials were not provided.": [
    "No se han enviado credenciales de autenticación.",
    "Не указаны учётные данные для аутентификации.",
  ],
} as const;

export default observability;
