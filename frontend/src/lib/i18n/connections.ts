const connections = {
  "Not checked yet": ["Aún no se ha verificado", "Проверок ещё не было"],
  "Check time unavailable": [
    "Hora de verificación no disponible",
    "Время проверки недоступно",
  ],
  Yes: ["Sí", "Да"],
  No: ["No", "Нет"],
  "Authorization expired": ["Autorización caducada", "Срок авторизации истёк"],
  "Check failed": ["Verificación fallida", "Проверка не пройдена"],
  Verified: ["Verificada", "Проверено"],
  Paused: ["En pausa", "Приостановлено"],
  "Needs verification": ["Pendiente de verificación", "Требуется проверка"],
  "API key": ["Clave de API", "Ключ API"],
  "Stored by the server's secret store. It will not be shown again.": [
    "La clave se guarda en el almacén de secretos del servidor. No se volverá a mostrar.",
    "Ключ сохраняется в хранилище секретов на сервере. Он больше не будет отображаться.",
  ],
  "Additional gateway credential; stored with the API key.": [
    "Credencial adicional de la pasarela. Se guarda junto con la clave de API.",
    "Дополнительные учётные данные шлюза. Хранятся вместе с ключом API.",
  ],
  "Connect a model provider": [
    "Conectar un proveedor de modelos",
    "Подключить поставщика моделей",
  ],
  "Connect an approved local service, use your own API key or authorize a supported provider account.":
    [
      "Conecta un servicio local aprobado, usa tu propia clave de API o autoriza una cuenta de proveedor compatible.",
      "Подключите одобренный локальный сервис, используйте свой ключ API или авторизуйте аккаунт поддерживаемого поставщика.",
    ],
  Provider: ["Proveedor", "Поставщик"],
  "Connection name": ["Nombre de la conexión", "Название подключения"],
  "Choose a name that helps you find this connection when configuring an agent.":
    [
      "Elige un nombre que te ayude a encontrar la conexión al configurar un agente.",
      "Выберите название, по которому будет легко найти подключение при настройке агента.",
    ],
  "My provider": ["Mi proveedor", "Мой поставщик"],
  "Connection method": ["Método de conexión", "Способ подключения"],
  "Provider account": ["Cuenta del proveedor", "Аккаунт поставщика"],
  "Account authorization is not configured on this server. You can use an API key.":
    [
      "La autorización de cuentas no está configurada en este servidor. Puedes usar una clave de API.",
      "Авторизация через аккаунт на этом сервере не настроена. Используйте ключ API.",
    ],
  "Your administrator needs to approve this provider endpoint before it can be connected.":
    [
      "El administrador debe aprobar este endpoint del proveedor antes de que puedas conectarlo.",
      "Администратор должен одобрить адрес поставщика, прежде чем его можно будет подключить.",
    ],
  "Local service base URL": [
    "URL base del servicio local",
    "Базовый URL локального сервиса",
  ],
  "Gateway base URL": ["URL base de la pasarela", "Базовый URL шлюза"],
  "Use an administrator-approved Ollama endpoint reachable by the server. Localhost refers to the server running the backend.":
    [
      "Usa un endpoint de Ollama aprobado por el administrador y accesible desde el servidor. Localhost se refiere al servidor que ejecuta el backend.",
      "Укажите одобренный администратором адрес Ollama, доступный с сервера. Localhost означает сервер, на котором работает бэкенд.",
    ],
  "Use an HTTPS endpoint approved by your platform administrator.": [
    "Usa un endpoint HTTPS aprobado por el administrador de la plataforma.",
    "Укажите HTTPS-адрес, одобренный администратором платформы.",
  ],
  "Provider endpoint": ["Endpoint del proveedor", "Адрес поставщика"],
  "Choose the region that matches your provider account. Only administrator-approved endpoints can be used.":
    [
      "Elige la región de tu cuenta en el proveedor. Solo se pueden usar endpoints aprobados por el administrador.",
      "Выберите регион своего аккаунта у поставщика. Доступны только адреса, одобренные администратором.",
    ],
  "{endpoint} (approval required)": [
    "{endpoint} (requiere aprobación)",
    "{endpoint} (требуется одобрение)",
  ],
  "This local service does not require an API key. Requests are sent through your backend.":
    [
      "Este servicio local no requiere una clave de API. Las solicitudes se envían a través de tu servidor.",
      "Для локального сервиса не нужен ключ API. Запросы отправляются через ваш сервер.",
    ],
  "Initial model ID": ["ID inicial del modelo", "Исходный ID модели"],
  "Optional. You can load the catalog and choose a model after saving.": [
    "Opcional. Puedes cargar el catálogo y elegir un modelo después de guardar.",
    "Необязательно. После сохранения можно загрузить каталог и выбрать модель.",
  ],
  "Continue to {provider} to approve access. You will return here to verify a model.":
    [
      "Ve a {provider} para conceder acceso. Después volverás aquí para verificar un modelo.",
      "Перейдите в {provider}, чтобы разрешить доступ. Затем вернитесь сюда для проверки модели.",
    ],
  "Provider documentation": [
    "Documentación del proveedor",
    "Документация поставщика",
  ],
  "Continue to {provider}": ["Continuar a {provider}", "Перейти в {provider}"],
  "Save connection": ["Guardar conexión", "Сохранить подключение"],
  "Replace key · {name}": [
    "Sustituir clave · {name}",
    "Заменить ключ · {name}",
  ],
  "Save a new key, then verify the connection before using it again. Revoke the old key at the provider when rotation is complete.":
    [
      "Guarda la nueva clave y verifica la conexión antes de volver a usarla. Cuando termines, revoca la clave anterior en el proveedor.",
      "Сохраните новый ключ и проверьте подключение перед использованием. После замены отзовите старый ключ у поставщика.",
    ],
  "Replace key": ["Sustituir clave", "Заменить ключ"],
  "Model catalog": ["Catálogo de modelos", "Каталог моделей"],
  "Provider metadata · {updated}": [
    "Metadatos del proveedor · {updated}",
    "Метаданные поставщика · {updated}",
  ],
  "Not loaded": ["Sin cargar", "Не загружено"],
  "Search model catalog": [
    "Buscar en el catálogo de modelos",
    "Поиск по каталогу моделей",
  ],
  "Find a model…": ["Buscar un modelo…", "Найти модель…"],
  "Unknown means the provider did not supply that metadata. Prices are provider-reported per 1M tokens; verify billing terms with the provider. Test a model to verify workflow capabilities.":
    [
      "«Sin datos» indica que el proveedor no facilitó esos metadatos. Los precios por millón de tokens los indica el proveedor. Verifica con él las condiciones de facturación. Prueba el modelo para confirmar sus capacidades en el flujo de trabajo.",
      "«Нет данных» означает, что поставщик не передал эти метаданные. Цены за миллион токенов указаны поставщиком. Уточните у него условия оплаты. Проверьте модель, чтобы подтвердить её возможности в рабочем процессе.",
    ],
  "Model catalog details": [
    "Detalles del catálogo de modelos",
    "Сведения о моделях в каталоге",
  ],
  Context: ["Contexto", "Контекст"],
  "Input / 1M": ["Entrada / 1 M", "Вход / 1 млн"],
  "Output / 1M": ["Salida / 1 M", "Выход / 1 млн"],
  Tools: ["Herramientas", "Инструменты"],
  Vision: ["Visión", "Изображения"],
  "Provider catalog": ["Catálogo del proveedor", "Каталог поставщика"],
  "No models match your search.": [
    "Ningún modelo coincide con tu búsqueda.",
    "По этому запросу модели не найдены.",
  ],
  "Load available models": [
    "Cargar modelos disponibles",
    "Загрузить доступные модели",
  ],
  "Refresh the catalog to list models available through this connection. Some providers require a model ID from their documentation.":
    [
      "Actualiza el catálogo para ver los modelos disponibles en esta conexión. Algunos proveedores requieren el ID de modelo indicado en su documentación.",
      "Обновите каталог, чтобы увидеть модели, доступные через это подключение. Некоторые поставщики требуют указать ID модели из документации.",
    ],
  "Scroll horizontally to see all model details.": [
    "Desplázate horizontalmente para ver todos los detalles de los modelos.",
    "Прокрутите таблицу по горизонтали, чтобы увидеть все сведения о моделях.",
  ],
  "Fallback route": ["Ruta alternativa", "Резервный маршрут"],
  "Try up to two verified alternatives, in order.": [
    "Prueba hasta dos alternativas verificadas, en orden.",
    "До двух проверенных альтернатив в заданном порядке.",
  ],
  Configured: ["Configurado", "Настроено"],
  Off: ["Desactivado", "Выкл."],
  "Fallback is used for eligible provider availability failures. Each additional attempt may be billed. A fallback can send the same input to another provider.":
    [
      "La ruta alternativa se usa cuando el proveedor no está disponible y el fallo admite reintentos. Cada intento adicional puede generar cargos. La misma entrada podría enviarse a otro proveedor.",
      "Резервный маршрут используется при сбоях доступности поставщика, допускающих повтор. Дополнительные попытки могут быть платными. Те же входные данные могут быть отправлены другому поставщику.",
    ],
  "Fallback {index} connection": [
    "Conexión alternativa {index}",
    "Резервное подключение {index}",
  ],
  "No fallback": ["Sin alternativa", "Без резерва"],
  "Unavailable connection": [
    "Conexión no disponible",
    "Подключение недоступно",
  ],
  "Fallback {index} model": [
    "Modelo alternativo {index}",
    "Резервная модель {index}",
  ],
  "Select a verified model": [
    "Seleccionar un modelo verificado",
    "Выберите проверенную модель",
  ],
  "Connect and verify another provider to configure a fallback.": [
    "Conecta y verifica otro proveedor para configurar una alternativa.",
    "Подключите и проверьте другого поставщика, чтобы настроить резервный маршрут.",
  ],
  "I authorize sending workflow input to these fallback providers and understand that additional attempts may incur charges.":
    [
      "Autorizo el envío de las entradas del flujo a estos proveedores alternativos y entiendo que los intentos adicionales pueden generar cargos.",
      "Я разрешаю отправку входных данных рабочего процесса этим резервным поставщикам и понимаю, что дополнительные попытки могут быть платными.",
    ],
  "Save fallback route": [
    "Guardar ruta alternativa",
    "Сохранить резервный маршрут",
  ],
  "Route saved": ["Ruta guardada", "Маршрут сохранён"],
  "Connection verified. You can select this runtime when configuring an agent.":
    [
      "Conexión verificada. Puedes seleccionar este entorno de ejecución al configurar un agente.",
      "Подключение проверено. Эту среду выполнения можно выбрать при настройке агента.",
    ],
  "Model catalog updated.": [
    "Catálogo de modelos actualizado.",
    "Каталог моделей обновлён.",
  ],
  "Connection revoked. New requests cannot use this key.": [
    "Conexión revocada. Las solicitudes nuevas ya no pueden usar esta clave.",
    "Подключение отозвано. Новые запросы не смогут использовать этот ключ.",
  ],
  "Connection enabled.": ["Conexión habilitada.", "Подключение включено."],
  "Connection paused. New requests cannot use it.": [
    "Conexión en pausa. Las solicitudes nuevas no podrán usarla.",
    "Подключение приостановлено. Новые запросы не смогут его использовать.",
  ],
  "Connect providers, verify a model and choose your fallback route.": [
    "Conecta proveedores, verifica un modelo y elige una ruta alternativa.",
    "Подключайте поставщиков, проверяйте модели и настраивайте резервный маршрут.",
  ],
  "Refresh connections": ["Actualizar conexiones", "Обновить подключения"],
  "Connect provider": ["Conectar proveedor", "Подключить поставщика"],
  "Only the owner can change keys, authorizations and model routes.": [
    "Solo el propietario puede modificar las claves, las autorizaciones y las rutas de modelos.",
    "Менять ключи, авторизации и маршруты моделей может только владелец.",
  ],
  "Standalone provider checks and model synchronization require authorized metering. Use the local workflow with quotas.":
    [
      "Las pruebas independientes de proveedores y la sincronización de modelos requieren medición autorizada. Usa el flujo de trabajo local con cuotas.",
      "Отдельные проверки поставщиков и синхронизация моделей требуют разрешённого учёта расхода. Используйте локальный рабочий процесс с квотами.",
    ],
  "Your keys stay on the server. Verify a model before assigning it to an agent.":
    [
      "Tus claves se guardan en el servidor. Verifica un modelo antes de asignarlo a un agente.",
      "Ваши ключи хранятся на сервере. Проверьте модель, прежде чем назначать её агенту.",
    ],
  "Configure agents": ["Configurar agentes", "Настроить агентов"],
  "Loading model connections…": [
    "Cargando conexiones de modelos…",
    "Загрузка подключений моделей…",
  ],
  "Provider connections are not enabled": [
    "Las conexiones de proveedores están deshabilitadas",
    "Подключения поставщиков отключены",
  ],
  "Secret storage needs setup": [
    "Hay que configurar el almacén de secretos",
    "Требуется настроить хранилище секретов",
  ],
  "Ask your platform administrator to enable connections and configure secure secret storage. Existing managed runtimes continue to be available in Settings.":
    [
      "Pide al administrador de la plataforma que habilite las conexiones y configure un almacén seguro de secretos. Los entornos de ejecución gestionados existentes siguen disponibles en Configuración.",
      "Попросите администратора платформы включить подключения и настроить защищённое хранилище секретов. Существующие управляемые среды выполнения доступны в настройках.",
    ],
  "Open settings": ["Abrir configuración", "Открыть настройки"],
  Connections: ["Conexiones", "Подключения"],
  "Verified & enabled": ["Verificadas y habilitadas", "Проверено и включено"],
  "Catalog models": ["Modelos del catálogo", "Модели в каталоге"],
  "Fallback routes": ["Rutas alternativas", "Резервные маршруты"],
  "Summary reflects {loaded} loaded connections of {count}.": [
    "El resumen muestra {loaded} de {count} conexiones.",
    "В сводке показано {loaded} из {count} подключений.",
  ],
  "Connect your first model provider": [
    "Conecta tu primer proveedor de modelos",
    "Подключите первого поставщика моделей",
  ],
  "Connect an approved local service, bring a provider key or authorize a supported provider account. You can keep different providers for different agents.":
    [
      "Conecta un servicio local aprobado, utiliza una clave de proveedor o autoriza una cuenta de proveedor compatible. Puedes usar distintos proveedores para cada agente.",
      "Подключите одобренный локальный сервис, используйте ключ поставщика или авторизуйте аккаунт поддерживаемого поставщика. Для разных агентов можно выбрать разных поставщиков.",
    ],
  "Add a connection": ["Añadir una conexión", "Добавить подключение"],
  "Your connections": ["Tus conexiones", "Ваши подключения"],
  "Provider connections": [
    "Conexiones de proveedores",
    "Подключения поставщиков",
  ],
  "Load more": ["Cargar más", "Загрузить ещё"],
  "Provider account authorization": [
    "Autorización de la cuenta del proveedor",
    "Авторизация через аккаунт поставщика",
  ],
  "Local service · No API key": [
    "Servicio local · Sin clave de API",
    "Локальный сервис · Без ключа API",
  ],
  "Your API key": ["Tu clave de API", "Ваш ключ API"],
  "Last check: {time}": [
    "Última verificación: {time}",
    "Последняя проверка: {time}",
  ],
  Endpoint: ["Endpoint", "Адрес"],
  Credential: ["Credencial", "Учётные данные"],
  "Not required": ["No se requiere", "Не требуются"],
  "Stored securely": [
    "Almacenada de forma segura",
    "Хранятся в защищённом хранилище",
  ],
  "Authorization expiry": [
    "Caducidad de la autorización",
    "Срок действия авторизации",
  ],
  "No expiry reported": [
    "No se ha indicado fecha de caducidad",
    "Срок действия не указан",
  ],
  "Tool calling": ["Llamadas a herramientas", "Вызов инструментов"],
  "Tool calling not verified": [
    "Llamadas a herramientas sin verificar",
    "Вызов инструментов не проверен",
  ],
  "Structured JSON": ["JSON estructurado", "Структурированный JSON"],
  "Structured JSON not verified": [
    "JSON estructurado sin verificar",
    "Структурированный JSON не проверен",
  ],
  "Models in this connection share verified runtime features. Use separate connections for different capability requirements. Catalog tools and vision metadata are provider-reported; vision is not verified by this check.":
    [
      "Los modelos de esta conexión comparten las capacidades verificadas del entorno de ejecución. Usa conexiones separadas si necesitas otras capacidades. Los datos sobre herramientas e imágenes proceden del catálogo del proveedor. Esta verificación no comprueba la compatibilidad con imágenes.",
      "У моделей этого подключения общие проверенные возможности среды выполнения. Для разных требований используйте отдельные подключения. Данные об инструментах и изображениях предоставлены поставщиком. Эта проверка не охватывает работу с изображениями.",
    ],
  "Provider authorization has expired. Authorize this connection again, then verify a model before sending new requests.":
    [
      "La autorización del proveedor ha caducado. Vuelve a autorizar la conexión y verifica un modelo antes de enviar nuevas solicitudes.",
      "Срок авторизации у поставщика истёк. Повторите авторизацию и проверьте модель, прежде чем отправлять новые запросы.",
    ],
  "Model ID to verify": [
    "ID del modelo que se va a verificar",
    "Проверяемый ID модели",
  ],
  "Use an exact model ID from the catalog or provider documentation.": [
    "Usa el ID exacto del modelo que aparece en el catálogo o en la documentación del proveedor.",
    "Укажите точный ID модели из каталога или документации поставщика.",
  ],
  "Select or enter a model ID": [
    "Selecciona o introduce un ID de modelo",
    "Выберите или введите ID модели",
  ],
  "Verify tool calling": [
    "Verificar llamadas a herramientas",
    "Проверить вызов инструментов",
  ],
  "Verify structured JSON": [
    "Verificar JSON estructurado",
    "Проверить структурированный JSON",
  ],
  "Verification sends a small test request, plus optional capability checks. Your provider may charge for these requests.":
    [
      "La verificación envía una pequeña solicitud de prueba y las comprobaciones opcionales que selecciones. Tu proveedor puede cobrar por estas solicitudes.",
      "Проверка отправляет небольшой тестовый запрос и выбранные дополнительные проверки. Поставщик может взимать плату за эти запросы.",
    ],
  "Verify key & model": ["Verificar clave y modelo", "Проверить ключ и модель"],
  "Refresh models": ["Actualizar modelos", "Обновить модели"],
  "Pause connection": ["Pausar conexión", "Приостановить подключение"],
  "Enable connection": ["Habilitar conexión", "Включить подключение"],
  "Authorize again": ["Volver a autorizar", "Авторизовать снова"],
  "Revoke {name}?": ["¿Revocar {name}?", "Отозвать подключение «{name}»?"],
  "New requests will no longer use this connection. Requests already sent to the provider cannot be recalled. You can also revoke the key in your provider account.":
    [
      "Las solicitudes nuevas ya no usarán esta conexión. Las que ya se enviaron al proveedor no se pueden retirar. También puedes revocar la clave en tu cuenta del proveedor.",
      "Новые запросы больше не будут использовать это подключение. Уже отправленные поставщику запросы нельзя отозвать. Ключ также можно отозвать в аккаунте поставщика.",
    ],
  "Keep connection": ["Mantener conexión", "Сохранить подключение"],
  "Revoke connection": ["Revocar conexión", "Отозвать подключение"],
  "Understand the knowledge services your agents can actually access.": [
    "Consulta a qué servicios de conocimiento tienen acceso tus agentes.",
    "Узнайте, к каким сервисам знаний есть доступ у ваших агентов.",
  ],
  "Knowledge search is connected separately for each account. Document ingestion, index statistics and persistent agent memory are not connected to this console.":
    [
      "La búsqueda de conocimiento se configura por separado para cada cuenta. La carga de documentos, las estadísticas del índice y la memoria persistente de los agentes no están disponibles en esta consola.",
      "Поиск по базе знаний подключается отдельно для каждого аккаунта. Загрузка документов, статистика индекса и постоянная память агентов недоступны в этой консоли.",
    ],
  "Not configured": ["Sin configurar", "Не настроено"],
  "Internal knowledge search": [
    "Búsqueda interna de conocimiento",
    "Внутренний поиск по базе знаний",
  ],
  "Index and document statistics": [
    "Estadísticas del índice y los documentos",
    "Статистика индекса и документов",
  ],
  "Persistent agent memory": [
    "Memoria persistente de los agentes",
    "Постоянная память агентов",
  ],
  "Agents can search the knowledge service connected for your account. Choose which agents may use search; permissions are checked on every request.":
    [
      "Los agentes pueden consultar el servicio de conocimiento de tu cuenta. Elige qué agentes pueden usar la búsqueda. Los permisos se comprueban en cada solicitud.",
      "Агенты могут обращаться к сервису знаний вашего аккаунта. Выберите агентов, которым разрешён поиск. Права проверяются при каждом запросе.",
    ],
  "An authorized agent searches the knowledge service connected for this account":
    [
      "Un agente autorizado consulta el servicio de conocimiento conectado a esta cuenta",
      "Агент с разрешением выполняет поиск в сервисе знаний, подключённом к этому аккаунту",
    ],
  Agent: ["Agente", "Агент"],
  "Allowed tool": ["Herramienta permitida", "Разрешённый инструмент"],
  "Search service": ["Servicio de búsqueda", "Сервис поиска"],
  "Configuration does not establish service health or index readiness. Search behavior must be verified in an actual workflow.":
    [
      "La configuración no confirma que el servicio funcione o que el índice esté listo. Verifica la búsqueda en un flujo de trabajo real.",
      "Наличие настроек не подтверждает работу сервиса или готовность индекса. Проверьте поиск в реальном рабочем процессе.",
    ],
  "Manage agent tool access →": [
    "Gestionar el acceso de los agentes a las herramientas →",
    "Настроить доступ агентов к инструментам →",
  ],
  "Controlled access": ["Acceso controlado", "Контроль доступа"],
  "Explicit tool permissions": [
    "Permisos explícitos para herramientas",
    "Явные разрешения для инструментов",
  ],
  "An agent can use only its selected tools. The search service must authorize documents for your account before returning any content.":
    [
      "Cada agente solo puede utilizar las herramientas seleccionadas. El servicio de búsqueda debe verificar que tu cuenta tenga acceso a los documentos antes de devolver contenido.",
      "Агент может использовать только выбранные инструменты. Сервис поиска проверяет доступ вашего аккаунта к документам, прежде чем возвращать содержимое.",
    ],
  "Operator-managed endpoint": [
    "Endpoint administrado por el operador",
    "Адрес настраивает оператор",
  ],
  "The server operator configures the trusted search service. Its address and credentials are not edited in agent prompts.":
    [
      "El operador del servidor configura el servicio de búsqueda de confianza. Su dirección y credenciales se gestionan fuera de las instrucciones del agente.",
      "Оператор сервера настраивает доверенный сервис поиска. Его адрес и учётные данные управляются отдельно от инструкций агента.",
    ],
  "Source references": ["Referencias de fuentes", "Ссылки на источники"],
  "Search results include document identifiers and versions. Use run results and events to inspect the sources and how the workflow continued.":
    [
      "Los resultados incluyen los identificadores y las versiones de los documentos. Revisa los resultados y eventos de la ejecución para consultar las fuentes y cómo continuó el flujo.",
      "Результаты поиска содержат идентификаторы и версии документов. Результаты и события запуска позволяют изучить источники и дальнейшие шаги рабочего процесса.",
    ],
  "Inspect runs and traces →": [
    "Revisar ejecuciones y trazas →",
    "Посмотреть запуски и трассировки →",
  ],
  "Connect your knowledge service": [
    "Conectar tu servicio de conocimiento",
    "Подключение сервиса знаний",
  ],
  "Configure the service": ["Configurar el servicio", "Настройте сервис"],
  "Ask your administrator to connect a read-only search service for your account and confirm which documents it may return.":
    [
      "Pide al administrador que conecte un servicio de búsqueda de solo lectura para tu cuenta y confirme qué documentos puede devolver.",
      "Попросите администратора подключить сервис поиска с доступом только на чтение для вашего аккаунта и подтвердить список доступных документов.",
    ],
  "Grant agent access": ["Dar acceso a un agente", "Разрешите доступ агенту"],
  "Select the search tool on an agent using a runtime that supports tool calling.":
    [
      "Selecciona la herramienta de búsqueda en un agente cuyo entorno admita llamadas a herramientas.",
      "Выберите инструмент поиска у агента в среде выполнения, поддерживающей вызов инструментов.",
    ],
  "Verify a workflow": [
    "Verificar un flujo de trabajo",
    "Проверьте рабочий процесс",
  ],
  "Run a representative query and check the source references, tool event and final response. Confirm that another account’s documents are excluded.":
    [
      "Ejecuta una consulta representativa y revisa las referencias de fuentes, el evento de la herramienta y la respuesta final. Comprueba que no aparezcan documentos de otra cuenta.",
      "Выполните типовой запрос и проверьте источники, событие инструмента и итоговый ответ. Убедитесь, что документы другого аккаунта исключены.",
    ],
  "Upload, indexing, connectors and memory management will need a dedicated backend integration before they can appear as working controls.":
    [
      "La carga de archivos, la indexación, los conectores y la gestión de memoria requieren una integración específica en el servidor.",
      "Для загрузки файлов, индексации, коннекторов и управления памятью требуется отдельная интеграция на сервере.",
    ],
  "Refresh provider checks": [
    "Actualizar verificaciones de proveedores",
    "Обновить проверки поставщиков",
  ],
  Manage: ["Gestionar", "Управление"],
  "Loading provider checks…": [
    "Cargando verificaciones de proveedores…",
    "Загрузка проверок поставщиков…",
  ],
  "Provider connections need administrator setup.": [
    "El administrador debe configurar las conexiones de proveedores.",
    "Администратор должен настроить подключения поставщиков.",
  ],
  "Connect a model provider or local service to get started.": [
    "Conecta un proveedor de modelos o un servicio local para empezar.",
    "Для начала подключите поставщика моделей или локальный сервис.",
  ],
  "Verified & enabled · loaded": [
    "Verificadas y habilitadas · cargadas",
    "Проверено и включено · из загруженных",
  ],
  "Failed last check · loaded": [
    "Última verificación fallida · cargadas",
    "Последняя проверка не пройдена · из загруженных",
  ],
  "Failed last check": [
    "Última verificación fallida",
    "Последняя проверка не пройдена",
  ],
  "Fallback routes · loaded": [
    "Rutas alternativas · cargadas",
    "Резервные маршруты · из загруженных",
  ],
  "Provider status reflects the last verification, not continuous availability. Existing runtimes remain available in Settings.":
    [
      "El estado del proveedor refleja la última verificación. Los entornos de ejecución existentes siguen disponibles en Configuración.",
      "Статус поставщика отражает результат последней проверки. Существующие среды выполнения доступны в настройках.",
    ],
  "The provider did not accept this key. Check the key and its permissions.": [
    "El proveedor rechazó la clave. Comprueba que sea correcta y tenga los permisos necesarios.",
    "Поставщик отклонил ключ. Проверьте ключ и его разрешения.",
  ],
  "This provider account does not have permission to use the selected model.": [
    "Esta cuenta del proveedor no tiene permiso para usar el modelo seleccionado.",
    "У аккаунта поставщика нет разрешения на использование выбранной модели.",
  ],
  "This model or endpoint is not available to the provider account. Check its documentation.":
    [
      "La cuenta del proveedor no tiene acceso a este modelo o endpoint. Consulta la documentación.",
      "Модель или адрес недоступны для аккаунта поставщика. Проверьте документацию.",
    ],
  "The provider is limiting requests. Wait before testing again.": [
    "El proveedor está limitando las solicitudes. Espera antes de volver a probar.",
    "Поставщик ограничивает запросы. Подождите перед повторной проверкой.",
  ],
  "The provider account has no available quota. Check its balance or limits.": [
    "La cuenta del proveedor no tiene cuota disponible. Comprueba el saldo o los límites.",
    "Доступная квота аккаунта поставщика исчерпана. Проверьте баланс или лимиты.",
  ],
  "The provider is temporarily unavailable. Try again later.": [
    "El proveedor no está disponible temporalmente. Inténtalo más tarde.",
    "Поставщик временно недоступен. Повторите попытку позже.",
  ],
  "The provider could not complete the check. Try again later.": [
    "El proveedor no pudo completar la verificación. Inténtalo más tarde.",
    "Поставщик не смог завершить проверку. Повторите попытку позже.",
  ],
  "The server could not reach the provider. Check the approved endpoint.": [
    "El servidor no pudo conectarse al proveedor. Comprueba el endpoint aprobado.",
    "Сервер не смог связаться с поставщиком. Проверьте одобренный адрес.",
  ],
  "The provider did not answer in time. Try again later.": [
    "El proveedor no respondió a tiempo. Inténtalo más tarde.",
    "Поставщик не ответил вовремя. Повторите попытку позже.",
  ],
  "This model is not available to the provider account. Choose another model.":
    [
      "La cuenta del proveedor no tiene acceso a este modelo. Elige otro.",
      "Модель недоступна для аккаунта поставщика. Выберите другую модель.",
    ],
  "This model did not pass the requested capability check. Choose another model or test basic access only.":
    [
      "Este modelo no superó la comprobación solicitada. Elige otro modelo o verifica solo el acceso básico.",
      "Модель не прошла проверку выбранной возможности. Выберите другую модель или проверьте только базовый доступ.",
    ],
  "The provider returned an unsupported response. Check the model and endpoint.":
    [
      "El proveedor devolvió una respuesta incompatible. Comprueba el modelo y el endpoint.",
      "Поставщик вернул неподдерживаемый ответ. Проверьте модель и адрес.",
    ],
  "This provider does not expose a compatible model catalog. Enter an exact model ID and verify it directly.":
    [
      "Este proveedor no ofrece un catálogo compatible. Introduce el ID exacto del modelo y verifícalo directamente.",
      "У поставщика нет совместимого каталога моделей. Введите точный ID модели и проверьте её напрямую.",
    ],
  "The catalog exceeds the safe size limit. Enter an exact model ID and verify it directly.":
    [
      "El catálogo supera el límite de tamaño permitido. Introduce el ID exacto del modelo y verifícalo directamente.",
      "Размер каталога превышает допустимый предел. Введите точный ID модели и проверьте её напрямую.",
    ],
  "The provider response exceeds the safe size limit. Use a model ID from its documentation.":
    [
      "La respuesta del proveedor supera el límite de tamaño permitido. Usa un ID de modelo de su documentación.",
      "Размер ответа поставщика превышает допустимый предел. Используйте ID модели из документации.",
    ],
  "This endpoint needs approval from your platform administrator.": [
    "El administrador de la plataforma debe aprobar este endpoint.",
    "Этот адрес должен одобрить администратор платформы.",
  ],
  "The server could not access its secret store. Contact your administrator.": [
    "El servidor no pudo acceder a su almacén de secretos. Contacta con el administrador.",
    "Сервер не смог обратиться к хранилищу секретов. Свяжитесь с администратором.",
  ],
  "Your administrator needs to configure a secret store before connecting a provider.":
    [
      "El administrador debe configurar el almacén de secretos antes de conectar un proveedor.",
      "Перед подключением поставщика администратор должен настроить хранилище секретов.",
    ],
  "Provider connections are not enabled on this server.": [
    "Las conexiones de proveedores no están habilitadas en este servidor.",
    "Подключения поставщиков не включены на этом сервере.",
  ],
  "Account authorization is not configured on this server.": [
    "La autorización de cuentas no está configurada en este servidor.",
    "Авторизация через аккаунт на этом сервере не настроена.",
  ],
  "Provider account authorization did not complete. Start again or use an API key.":
    [
      "La autorización de la cuenta del proveedor no se completó. Empieza de nuevo o usa una clave de API.",
      "Не удалось завершить авторизацию через аккаунт поставщика. Начните заново или используйте ключ API.",
    ],
  "Provider authorization has expired. Authorize this connection again, then verify a model.":
    [
      "La autorización del proveedor ha caducado. Vuelve a autorizar la conexión y verifica un modelo.",
      "Срок авторизации у поставщика истёк. Повторите авторизацию и проверьте модель.",
    ],
  "Choose a different verified connection and a compatible model for each fallback.":
    [
      "Elige una conexión verificada distinta y un modelo compatible para cada alternativa.",
      "Для каждого резервного маршрута выберите другое проверенное подключение и совместимую модель.",
    ],
  "Confirm permission to send workflow input to the selected fallback providers.":
    [
      "Confirma el envío de entradas del flujo de trabajo a los proveedores alternativos seleccionados.",
      "Подтвердите разрешение на отправку входных данных рабочего процесса выбранным резервным поставщикам.",
    ],
  "Too many connection requests. Wait before trying again.": [
    "Demasiadas solicitudes de conexión. Espera antes de volver a intentarlo.",
    "Слишком много запросов на подключение. Подождите перед повторной попыткой.",
  ],
  "The authorization session expired or was already used. Start again.": [
    "La sesión de autorización caducó o ya se utilizó. Empieza de nuevo.",
    "Срок сессии авторизации истёк или она уже использована. Начните заново.",
  ],
  "The connection check failed. Review the provider account and try again.": [
    "La conexión no superó la verificación. Revisa la cuenta del proveedor y vuelve a intentarlo.",
    "Подключение не прошло проверку. Проверьте аккаунт поставщика и повторите попытку.",
  ],
  "Your session could not authorize this action. Refresh the page and try again.":
    [
      "Tu sesión no pudo autorizar esta acción. Recarga la página y vuelve a intentarlo.",
      "Сессия не позволила авторизовать это действие. Обновите страницу и повторите попытку.",
    ],
  "Provider connections are not available on this server.": [
    "Las conexiones de proveedores no están disponibles en este servidor.",
    "Подключения поставщиков недоступны на этом сервере.",
  ],
  "The request could not be completed. Check the connection settings and try again.":
    [
      "No se pudo completar la solicitud. Revisa la configuración de la conexión y vuelve a intentarlo.",
      "Не удалось выполнить запрос. Проверьте параметры подключения и повторите попытку.",
    ],
} as const;

export default connections;
