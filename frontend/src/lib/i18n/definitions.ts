export default {
  "AI agent": ["Agente de IA", "ИИ-агент"],
  "Generate an answer with an active agent.": [
    "Genera una respuesta con un agente activo.",
    "Генерирует ответ с помощью активного агента.",
  ],
  Tool: ["Herramienta", "Инструмент"],
  "Execute one registered server tool.": [
    "Ejecuta una herramienta registrada en el servidor.",
    "Запускает один зарегистрированный на сервере инструмент.",
  ],
  Condition: ["Condición", "Условие"],
  "Choose a branch using a typed predicate.": [
    "Elige una rama mediante una condición tipada.",
    "Выбирает ветвь по условию с заданным типом.",
  ],
  "Pause until a person supplies input.": [
    "Pausa la ejecución hasta recibir una respuesta.",
    "Приостанавливает запуск до ответа оператора.",
  ],
  "Equal to": ["Igual a", "Равно"],
  "Different from": ["Distinto de", "Не равно"],
  "Greater than": ["Mayor que", "Больше"],
  "Greater than or equal to": ["Mayor o igual que", "Больше или равно"],
  "Less than": ["Menor que", "Меньше"],
  "Less than or equal to": ["Menor o igual que", "Меньше или равно"],
  "In the list": ["En la lista", "В списке"],
  "Outside the list": ["Fuera de la lista", "Вне списка"],
  Truthy: ["Se evalúa como verdadero", "Приводится к true"],
  Falsy: ["Se evalúa como falso", "Приводится к false"],
  Exists: ["Existe", "Существует"],
  "The operation could not be completed.": [
    "No se pudo completar la operación.",
    "Не удалось завершить операцию.",
  ],
  "nodes: A structured output schema is unavailable.": [
    "No está disponible uno de los esquemas de salida estructurada.",
    "Одна из схем структурированного результата недоступна.",
  ],
  "nodes: Referenced agents must belong to the workflow owner.": [
    "Los agentes referenciados deben pertenecer al propietario del flujo.",
    "Агенты в узлах должны принадлежать владельцу сценария.",
  ],
  "version: This workflow version already exists.": [
    "Ya existe esta versión del flujo.",
    "Такая версия сценария уже существует.",
  ],
  "trial workflow limit": [
    "Se alcanzó el límite de flujos del periodo de prueba.",
    "Достигнут лимит сценариев пробного периода.",
  ],
  "Conditions need a dotted path and a supported operator.": [
    "Las condiciones requieren una ruta separada por puntos y un operador admitido.",
    "Для условия нужны путь через точки и поддерживаемый оператор.",
  ],
  "A condition accepts only path, op and value.": [
    "Una condición solo admite path, op y value.",
    "Условие принимает только path, op и value.",
  ],
  "Membership conditions require a JSON array value.": [
    "Las condiciones de pertenencia requieren un valor de tipo matriz JSON.",
    "В условии на вхождение в список требуется массив JSON.",
  ],
  "JSON is too deeply nested or complex for the editor.": [
    "El JSON tiene demasiados niveles o es demasiado complejo para el editor.",
    "В JSON слишком много уровней вложенности или элементов для редактора.",
  ],
  "This integer cannot be saved reliably. Use a quoted string for large identifiers.":
    [
      "No se puede guardar este entero con precisión. Usa una cadena entre comillas para los identificadores grandes.",
      "Целое число нельзя сохранить без потери точности. Для больших идентификаторов используйте строку в кавычках.",
    ],
  "JSON numbers must be finite.": [
    "Los números de JSON deben ser finitos.",
    "Числа в JSON должны быть конечными.",
  ],
  "Enter a workflow name between 1 and 256 characters.": [
    "Introduce un nombre de flujo de 1 a 256 caracteres.",
    "Введите название сценария длиной от 1 до 256 символов.",
  ],
  "Version must be a positive integer.": [
    "La versión debe ser un entero positivo.",
    "Версия должна быть целым положительным числом.",
  ],
  "Add between 1 and 1,000 nodes before saving.": [
    "Añade entre 1 y 1000 nodos antes de guardar.",
    "Перед сохранением добавьте от 1 до 1000 узлов.",
  ],
  "A workflow supports up to 10,000 connections.": [
    "Un flujo admite hasta 10 000 conexiones.",
    "В процессе может быть до 10 000 связей.",
  ],
  "Every node needs a unique ID using letters, numbers, underscores or hyphens.":
    [
      "Cada nodo necesita un ID único con letras, números, guiones o guiones bajos.",
      "Каждому узлу нужен уникальный ID из букв, цифр, подчёркиваний или дефисов.",
    ],
  "Node IDs must be unique: {node}.": [
    "Los ID de los nodos deben ser únicos: {node}.",
    "ID узлов должны быть уникальными: {node}.",
  ],
  "Each node needs a supported kind and a JSON-object configuration.": [
    "Cada nodo necesita un tipo admitido y una configuración en forma de objeto JSON.",
    "Укажите для каждого узла поддерживаемый тип и конфигурацию в виде объекта JSON.",
  ],
  "Nodes contain an unsupported field. Layout coordinates are not workflow data.":
    [
      "Hay un campo de nodo no admitido. Las coordenadas del diseño quedan fuera de la definición.",
      "В узле есть неподдерживаемое поле. Координаты на схеме не входят в определение сценария.",
    ],
  "Choose an agent for {node}.": [
    "Elige un agente para {node}.",
    "Выберите агента для узла {node}.",
  ],
  "Choose a registered tool for {node}.": [
    "Elige una herramienta registrada para {node}.",
    "Выберите зарегистрированный инструмент для узла {node}.",
  ],
  "{node}: {detail}": ["{node}: {detail}", "{node}: {detail}"],
  "Structured output requires a valid registered schema reference on an AI node.":
    [
      "La salida estructurada requiere una referencia válida a un esquema registrado en un nodo de IA.",
      "Для структурированного результата укажите зарегистрированную схему в узле ИИ-агента.",
    ],
  "Every connection must reference two existing nodes.": [
    "Cada conexión debe enlazar dos nodos existentes.",
    "Каждая связь должна соединять два существующих узла.",
  ],
  "Connections accept only source, target and condition.": [
    "Las conexiones solo admiten source, target y condition.",
    "Связь принимает только source, target и condition.",
  ],
  "Duplicate connections are not allowed.": [
    "Elimina las conexiones duplicadas.",
    "Удалите дублирующиеся связи.",
  ],
  "True/false branches require a Condition source node.": [
    "Las ramas verdadero/falso deben salir de un nodo Condición.",
    "Ветви true и false должны начинаться в узле «Условие».",
  ],
  "Connections must form an acyclic graph. Remove the loop before saving.": [
    "Las conexiones deben formar un grafo acíclico. Elimina el ciclo antes de guardar.",
    "Связи должны образовывать ациклический граф. Перед сохранением удалите цикл.",
  ],
  "The output node must exist in this workflow.": [
    "El nodo de salida debe existir en este flujo.",
    "Узел результата должен существовать в этом процессе.",
  ],
  "Execution limits must be a JSON object.": [
    "Los límites de ejecución deben ser un objeto JSON.",
    "Лимиты выполнения должны быть объектом JSON.",
  ],
  "Execution limit {key} is unsupported or out of range.": [
    "El límite {key} no se admite o queda fuera del intervalo permitido.",
    "Лимит {key} не поддерживается или выходит за допустимые пределы.",
  ],
  "Execution limit {key} must be an integer.": [
    "El límite de ejecución {key} debe ser un entero.",
    "Лимит выполнения {key} должен быть целым числом.",
  ],
  "The JSON definition is too large.": [
    "La definición JSON es demasiado grande.",
    "Слишком большой объём определения JSON.",
  ],
  "Advanced definition must be valid JSON.": [
    "La definición avanzada debe ser JSON válido.",
    "В расширенном определении требуется корректный JSON.",
  ],
  "Advanced JSON accepts nodes, edges, limits and output_node_id only.": [
    "El JSON avanzado solo acepta nodes, edges, limits y output_node_id.",
    "Расширенный JSON принимает только nodes, edges, limits и output_node_id.",
  ],
  Always: ["Siempre", "Всегда"],
  True: ["Verdadero", "Истина"],
  False: ["Falso", "Ложь"],
  "Some agent, tool or output-schema catalogs could not load. Retry before assigning a new resource.":
    [
      "No se pudieron cargar algunos catálogos de agentes, herramientas o esquemas de salida. Reinténtalo antes de asignar un recurso.",
      "Не удалось загрузить некоторые каталоги агентов, инструментов или схем результата. Повторите загрузку перед назначением ресурса.",
    ],
  "Untitled workflow": ["Flujo sin título", "Сценарий без названия"],
  "Apply node configuration changes before applying Advanced JSON.": [
    "Aplica los cambios de configuración de los nodos antes del JSON avanzado.",
    "Сначала примените изменения конфигурации узлов, затем расширенный JSON.",
  ],
  "{node}: configuration must be valid JSON.": [
    "{node}: la configuración debe ser JSON válido.",
    "{node}: в конфигурации требуется корректный JSON.",
  ],
  "{node}: configuration must be a JSON object.": [
    "{node}: la configuración debe ser un objeto JSON.",
    "{node}: конфигурация должна быть объектом JSON.",
  ],
  "Workflow saved. Existing runs keep their original definition snapshot.": [
    "Se guardó el flujo. Las ejecuciones existentes conservan su versión original de la definición.",
    "Сценарий сохранён. Существующие запуски сохраняют исходное определение.",
  ],
  "A new version is ready in your workspace. Assign your own agents, then save.":
    [
      "La nueva versión está lista en tu espacio de trabajo. Asigna tus agentes y guarda.",
      "Новая версия создана в вашем рабочем пространстве. Назначьте своих агентов и сохраните её.",
    ],
  "A new version is ready to edit. Save it before running.": [
    "La nueva versión está lista para editar. Guárdala antes de ejecutarla.",
    "Новая версия готова к редактированию. Сохраните её перед запуском.",
  ],
  "Predicate must be valid JSON.": [
    "El predicado debe ser JSON válido.",
    "В условии требуется корректный JSON.",
  ],
  "JSON definition applied. Save to persist your changes.": [
    "Se aplicó la definición JSON. Guarda los cambios para conservarlos.",
    "Определение JSON применено. Сохраните изменения.",
  ],
  "Node configuration must be valid JSON.": [
    "La configuración del nodo debe ser JSON válido.",
    "В конфигурации узла требуется корректный JSON.",
  ],
  "Node configuration must be a JSON object.": [
    "La configuración del nodo debe ser un objeto JSON.",
    "Конфигурация узла должна быть объектом JSON.",
  ],
  "Design, validate and run your agent workflows.": [
    "Diseña, valida y ejecuta tus flujos con agentes.",
    "Создавайте, проверяйте и запускайте сценарии с агентами.",
  ],
  "New workflow": ["Nuevo flujo", "Новый сценарий"],
  Retry: ["Reintentar", "Повторить"],
  "Workflow library": ["Biblioteca de flujos", "Библиотека сценариев"],
  "Search loaded workflows": [
    "Buscar en los flujos cargados",
    "Искать в загруженных сценариях",
  ],
  "Search workflows...": ["Buscar flujos…", "Поиск сценариев…"],
  "Loading workflows": ["Cargando flujos", "Загрузка сценариев"],
  "Your workflows will appear here.": [
    "Tus flujos aparecerán aquí.",
    "Здесь появятся ваши сценарии.",
  ],
  "Version {version} · Nodes: {nodes}": [
    "Versión {version} · Nodos: {nodes}",
    "Версия {version} · Узлов: {nodes}",
  ],
  "No matching loaded workflows.": [
    "No hay flujos cargados que coincidan.",
    "Среди загруженных сценариев совпадений нет.",
  ],
  "Loading...": ["Cargando…", "Загрузка…"],
  "Load more ({loaded} of {total})": [
    "Cargar más ({loaded} de {total})",
    "Загрузить ещё ({loaded} из {total})",
  ],
  "Runs keep a frozen snapshot of the workflow they started with.": [
    "Cada ejecución conserva la definición del flujo que tenía al iniciarse.",
    "Каждый запуск сохраняет определение сценария на момент старта.",
  ],
  "Connect AI agents, registered tools, conditions and human approvals.": [
    "Conecta agentes de IA, herramientas registradas, condiciones y aprobaciones humanas.",
    "Соединяйте ИИ-агентов, зарегистрированные инструменты, условия и подтверждения операторов.",
  ],
  "Create workflow": ["Crear flujo", "Создать сценарий"],
  "Version {version}": ["Versión {version}", "Версия {version}"],
  "New definition": ["Nueva definición", "Новое определение"],
  "Unsaved changes": ["Cambios sin guardar", "Есть несохранённые изменения"],
  "All changes saved": ["Cambios guardados", "Все изменения сохранены"],
  "Create a new version": ["Crear una versión nueva", "Создать новую версию"],
  "New version": ["Nueva versión", "Новая версия"],
  Reset: ["Restablecer", "Сбросить"],
  Save: ["Guardar", "Сохранить"],
  "Save changes before starting a run": [
    "Guarda los cambios antes de iniciar una ejecución",
    "Сохраните изменения перед запуском",
  ],
  "Start a run from the saved definition": [
    "Iniciar una ejecución desde la definición guardada",
    "Запустить сценарий по сохранённому определению",
  ],
  "Run workflow": ["Ejecutar flujo", "Запустить сценарий"],
  "Workflow name": ["Nombre del flujo", "Название сценария"],
  Version: ["Versión", "Версия"],
  "Output node": ["Nodo de salida", "Узел результата"],
  "Optional; otherwise terminal-node results are returned.": [
    "Opcional. Si no eliges uno, se devuelven los resultados de los nodos terminales.",
    "Необязательно. Без выбора возвращаются результаты конечных узлов.",
  ],
  "Default result": ["Resultado predeterminado", "Результат по умолчанию"],
  "Max parallel nodes": ["Máx. nodos en paralelo", "Узлов параллельно"],
  "Only independent nodes can run together. Select 1 for sequential execution.":
    [
      "Solo los nodos independientes se ejecutan en paralelo. Elige 1 para ejecutarlos en secuencia.",
      "Параллельно выполняются только независимые узлы. Выберите 1 для последовательного запуска.",
    ],
  "Apply JSON changes to edit this limit here.": [
    "Aplica los cambios del JSON para editar este límite aquí.",
    "Чтобы изменить лимит здесь, сначала примените изменения JSON.",
  ],
  "Visual builder": ["Editor visual", "Визуальный редактор"],
  "Advanced JSON": ["JSON avanzado", "Расширенный JSON"],
  "Needs configuration": ["Requiere configuración", "Требуется настройка"],
  "Graph valid": ["Grafo válido", "Граф корректен"],
  "Use the server workflow schema. IDs are stable references; layout positions are not submitted. Changes remain local until you save.":
    [
      "Usa el esquema de flujos del servidor. Los ID son referencias estables. Las posiciones del diseño se quedan en el editor. Los cambios se envían al guardar.",
      "Используйте схему сценариев сервера. ID служат постоянными ссылками. Позиции узлов хранятся в редакторе. Изменения отправляются при сохранении.",
    ],
  "Advanced workflow JSON": [
    "JSON avanzado del flujo",
    "Расширенный JSON сценария",
  ],
  "Unapplied JSON changes": [
    "Cambios JSON sin aplicar",
    "Изменения JSON не применены",
  ],
  "Definition matches the visual builder": [
    "La definición coincide con el editor visual",
    "Определение совпадает с визуальной схемой",
  ],
  "Apply JSON": ["Aplicar JSON", "Применить JSON"],
  "Nodes: {nodes} · Connections: {connections}": [
    "Nodos: {nodes} · Conexiones: {connections}",
    "Узлов: {nodes} · Связей: {connections}",
  ],
  "Add node": ["Añadir nodo", "Добавить узел"],
  "Start with a node": ["Empieza con un nodo", "Начните с узла"],
  "Add an agent, tool, condition or approval step.": [
    "Añade un agente, una herramienta, una condición o un paso de aprobación.",
    "Добавьте агента, инструмент, условие или шаг подтверждения.",
  ],
  "Add your first node": ["Añadir el primer nodo", "Добавить первый узел"],
  "Workflow graph": ["Grafo del flujo", "Граф сценария"],
  Predicate: ["Predicado", "Предикат"],
  "Select a node to configure it. Connections are created below.": [
    "Selecciona un nodo para configurarlo. Crea las conexiones más abajo.",
    "Выберите узел для настройки. Связи добавляются ниже.",
  ],
  "Auto layout": ["Diseño automático", "Автоматическое размещение"],
  DAG: ["Grafo acíclico", "Ациклический граф"],
  "Empty graph": ["Grafo vacío", "Пустой граф"],
  "Node configuration": ["Configuración del nodo", "Конфигурация узла"],
  "Remove node {node}": ["Quitar nodo {node}", "Удалить узел {node}"],
  "Select a node on the canvas to configure it.": [
    "Selecciona un nodo del lienzo para configurarlo.",
    "Выберите узел на схеме для настройки.",
  ],
  "Node ID": ["ID del nodo", "ID узла"],
  "Stable reference. Use Advanced JSON to rename IDs and references together.":
    [
      "Referencia estable. Usa JSON avanzado para cambiar los ID y sus referencias juntos.",
      "Постоянная ссылка. Переименовывайте ID и ссылки на них вместе в расширенном JSON.",
    ],
  "Node type": ["Tipo de nodo", "Тип узла"],
  "Select an agent": ["Selecciona un agente", "Выберите агента"],
  "Assigned agent · {id}": [
    "Agente asignado · {id}",
    "Назначенный агент · {id}",
  ],
  draft: ["borrador", "черновик"],
  archived: ["archivado", "в архиве"],
  "Prompt template": ["Plantilla de instrucciones", "Шаблон запроса"],
  "Use context values such as {input.prompt} or {nodes.agent_1.result}.": [
    "Usa valores del contexto, como {input.prompt} o {nodes.agent_1.result}.",
    "Используйте значения из контекста, например {input.prompt} или {nodes.agent_1.result}.",
  ],
  "Requires a runtime with verified structured-output support.": [
    "Requiere un entorno con soporte verificado para salida estructurada.",
    "Требуется среда выполнения с проверенной поддержкой структурированного результата.",
  ],
  "Plain text response": ["Respuesta de texto simple", "Обычный текст"],
  "{id} v{version}": ["{id} v{version}", "{id} v{version}"],
  "{id} · v{version}": ["{id} · v{version}", "{id} · v{version}"],
  "Create an agent in Agents before configuring this step.": [
    "Crea un agente en la sección Agentes antes de configurar este paso.",
    "Перед настройкой шага создайте агента в разделе «Агенты».",
  ],
  "Registered tool": [
    "Herramienta registrada",
    "Зарегистрированный инструмент",
  ],
  "Select a tool": ["Selecciona una herramienta", "Выберите инструмент"],
  "Only tools registered on this server can be executed.": [
    "Puedes ejecutar las herramientas registradas en este servidor.",
    "Можно запускать инструменты, зарегистрированные на этом сервере.",
  ],
  "Supply tool arguments in the configuration object below.": [
    "Indica los argumentos de la herramienta en el objeto de configuración de abajo.",
    "Передайте аргументы инструмента в объекте конфигурации ниже.",
  ],
  "Knowledge search is not configured on this server yet. Configure the endpoint before running this tool.":
    [
      "La búsqueda de conocimiento aún no está configurada. Configura el endpoint del servidor antes de ejecutar la herramienta.",
      "Поиск по базе знаний ещё не настроен. Перед запуском инструмента настройте адрес сервера поиска.",
    ],
  "Tool argument schema": [
    "Esquema de argumentos de la herramienta",
    "Схема аргументов инструмента",
  ],
  "Context path": ["Ruta en el contexto", "Путь в контексте"],
  Comparison: ["Comparación", "Операция сравнения"],
  "Set the typed comparison value in configuration JSON. Boolean true/false branches can leave this node.":
    [
      "Indica el valor de comparación con su tipo en el JSON de configuración. De este nodo pueden salir ramas true y false.",
      "Задайте значение для сравнения с нужным типом в JSON-конфигурации. Из этого узла могут выходить ветви true и false.",
    ],
  "This step pauses the run. An authorized user resumes it from Runs / Traces with a JSON response. Downstream steps can read":
    [
      "Este paso pausa la ejecución. Un usuario autorizado la reanuda desde Ejecuciones / Trazas con una respuesta JSON. Los pasos posteriores pueden leer",
      "Шаг приостанавливает запуск. Уполномоченный пользователь продолжает его в разделе «Запуски / Трассировки», отправив ответ JSON. Следующим шагам доступно",
    ],
  "Configuration JSON": ["Configuración JSON", "Конфигурация JSON"],
  "Configuration for {node}": [
    "Configuración de {node}",
    "Конфигурация узла {node}",
  ],
  "Configuration applied": ["Configuración aplicada", "Конфигурация применена"],
  Apply: ["Aplicar", "Применить"],
  "Node connections": ["Conexiones entre nodos", "Связи узлов"],
  "Remove connection {source} to {target}": [
    "Quitar conexión de {source} a {target}",
    "Удалить связь от {source} к {target}",
  ],
  "Connect nodes to define their execution order.": [
    "Conecta los nodos para definir el orden de ejecución.",
    "Соедините узлы, чтобы задать порядок выполнения.",
  ],
  From: ["Desde", "Откуда"],
  "Source node": ["Nodo de origen", "Исходный узел"],
  To: ["Hasta", "Куда"],
  "Target node": ["Nodo de destino", "Целевой узел"],
  When: ["Cuando", "Когда"],
  "Condition is true": ["La condición es verdadera", "Условие истинно"],
  "Condition is false": ["La condición es falsa", "Условие ложно"],
  "Custom predicate": ["Predicado personalizado", "Своё условие"],
  "Predicate JSON": ["Predicado JSON", "Условие в JSON"],
  "Add connection": ["Añadir conexión", "Добавить связь"],
  "Definitions are validated again by the server. Saving a workflow does not start a run or call a model.":
    [
      "El servidor vuelve a validar cada definición. Guardarla solo actualiza la definición del flujo.",
      "Сервер повторно проверяет определение. Сохранение обновляет только определение сценария.",
    ],
  "Delete definition": ["Eliminar definición", "Удалить определение"],
  "Add a workflow node": ["Añadir un nodo al flujo", "Добавить узел сценария"],
  "Choose a step. Each node has a stable ID and can be connected to other steps.":
    [
      "Elige un paso. Cada nodo tiene un ID estable y se puede conectar con otros pasos.",
      "Выберите шаг. У каждого узла есть постоянный ID и возможность связи с другими шагами.",
    ],
  "Discard unsaved changes?": [
    "¿Descartar cambios sin guardar?",
    "Отбросить несохранённые изменения?",
  ],
  "Wait for the current save or delete request to finish before leaving this workflow.":
    [
      "Espera a que termine el guardado o la eliminación antes de salir del flujo.",
      "Дождитесь завершения сохранения или удаления, прежде чем выйти из сценария.",
    ],
  "Your current definition has unsaved changes. Discard them to continue, or keep editing.":
    [
      "Hay cambios sin guardar. Descártalos para continuar o vuelve a la edición.",
      "В определении есть несохранённые изменения. Отбросьте их для продолжения или вернитесь к редактированию.",
    ],
  "Keep editing": ["Seguir editando", "Продолжить редактирование"],
  "Discard changes": ["Descartar cambios", "Отбросить изменения"],
  "Delete workflow definition?": [
    "¿Eliminar la definición del flujo?",
    "Удалить определение сценария?",
  ],
  "Delete {name}?": ["¿Eliminar {name}?", "Удалить {name}?"],
  "Definitions referenced by runs cannot be deleted. Existing run history is preserved.":
    [
      "Las definiciones vinculadas a ejecuciones se conservan junto con su historial.",
      "Определения, связанные с запусками, сохраняются вместе с историей.",
    ],
  "Keep workflow": ["Conservar el flujo", "Оставить сценарий"],
  "Deleting...": ["Eliminando…", "Удаление…"],
  "Delete workflow": ["Eliminar flujo", "Удалить сценарий"],
} as const;
