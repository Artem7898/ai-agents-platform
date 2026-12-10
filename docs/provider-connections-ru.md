# Подключения провайдеров, каталог моделей и fallback

[English](provider-connections.md)

Страница **Model connections** по адресу `/console/connections/` позволяет
владельцу подключить провайдера, проверить модель, обновить каталог, заменить или
отозвать ключ и выбрать резервный маршрут. Dashboard показывает подключения и
ссылку на управление. Браузер обращается к backend платформы; ключи не попадают
в ответы API, снимки workflow и последующие запросы браузера.

Прежние managed runtime, глобальный OpenAI, Ollama, структурированные результаты,
инструменты, квоты и биллинг сохраняют свои API. Подключение создаёт runtime
владельца, который можно выбрать у агента. Подписка на потребительский чат сама
по себе не даёт ключ API.

## Поддерживаемые подключения

Реестр содержит OpenAI, OpenRouter, LLM API, LLM Gateway, LiteLLM, Portkey,
Helicone, Orq.ai, Together AI, Fireworks, Groq, DeepInfra, Novita, Anthropic,
Mistral AI, Cohere, xAI, DeepSeek, Alibaba Cloud, Perplexity, Hugging Face и Ollama.
Для Anthropic/Cohere используется их OpenAI-совместимый API; это не полная
реализация всех нативных vendor API. Адреса и ссылки на документацию указаны
в [английской таблице](provider-connections.md#provider-catalog) и серверном реестре.

У LiteLLM/общего API/шлюза endpoint задаёт оператор. Portkey использует свой
`x-portkey-api-key` и при необходимости отдельный секрет
`x-portkey-virtual-key`. Для Alibaba доступны международный и отдельный mainland
endpoint; ключ и регион должны совпадать. Произвольные заголовки от клиента не
принимаются. Наличие провайдера в списке не гарантирует доступ ко всем моделям
этого провайдера.

## Настройка оператора

```sh
uv sync --frozen --extra dev
uv run --frozen python manage.py migrate
npm --prefix frontend ci
npm --prefix frontend run build
```

Разрешите нужные точные адреса. Выбор провайдера пользователем не расширяет
`LLM_ALLOWED_BASE_URLS` автоматически. Пример значения в одной строке `.env`:

```dotenv
LLM_CONNECTIONS_ENABLED=true
LLM_ALLOWED_BASE_URLS=["https://api.openai.com/v1","https://openrouter.ai/api/v1","https://api.groq.com/openai/v1"]
```

При редактировании сохраните нужные существующие Ollama/custom адреса. HTTP
допускается только у профиля Ollama; для шлюза требуется одобренный HTTPS API
base. Проверка выполняется при сохранении и dispatch. URL с credentials,
query/fragment или неоднозначным путём отклоняются; redirects не выполняются.

### Хранение ключей

По умолчанию `LLM_CONNECTION_SECRET_BACKEND=disabled`: запись ключа запрещена,
пока не настроено хранилище. БД содержит метаданные и alias `conn.<uuid>`.

Создаваемый alias `conn.<32 строчных hex-символа UUID>` зарезервирован и не
подменяется ключом окружения. Прежние явные alias вроде `conn.openai` сохраняют
своё разрешение. Старую ручную привязку точного managed UUID-формата нужно
перенести на другой alias до обновления.

В production выберите `vault`, `aws` или `gcp`. Используются существующие
`LLM_VAULT_*`, `LLM_AWS_REGION`, `LLM_GCP_PROJECT` и серверная identity.
`LLM_CONNECTION_SECRET_PREFIX` ограничивает пространство записей; настройте
минимальные права чтения/записи/удаления именно для него. Нужные SDK extras:
`uv sync --frozen --extra aws --extra gcp`. Политики шифрования, аудита и доступа
самого Secret Manager настраивает оператор. Прежние read-only alias не получают
автоматически права записи новых BYOK-секретов.

Для разработки есть зашифрованное файловое хранилище. Оно запрещено при
`DEBUG=false`. Сгенерируйте независимый ключ шифрования:

```sh
uv run --frozen python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'
```

Результат храните в защищённой конфигурации, не в Git и не в опубликованных логах:

```dotenv
LLM_CONNECTION_SECRET_BACKEND=file
LLM_CONNECTION_SECRET_DIRECTORY=.secrets/llm-connections
LLM_CONNECTION_ENCRYPTION_KEYS=["YOUR_GENERATED_FERNET_KEY"]
```

Первый ключ применяется к новым записям; старые ключи можно временно сохранить
для чтения при ротации. Encryption keys хранятся отдельно от файлов vault и их
backup. На POSIX проверяются приватные права и отсутствие symlink traversal;
это не заменяет проверку Windows ACL. В production используйте внешнее хранилище.

Перед удалением старого encryption key перезапишите все сохраняемые секреты
через хранилище новым первым ключом и проверьте чтение. Обычное чтение не
перешифровывает старый ciphertext автоматически.

### Авторизация через аккаунт

Реализованы OpenRouter PKCE flow и публичный Hugging Face OAuth PKCE. Настройте
точные адреса возврата и зарегистрированный публичный Hugging Face client ID:

```dotenv
LLM_OPENROUTER_CALLBACK_URL=https://app.example.com/console/api/provider-connections/oauth/openrouter/callback/
LLM_HUGGINGFACE_CLIENT_ID=YOUR_REGISTERED_PUBLIC_CLIENT_ID
LLM_HUGGINGFACE_CALLBACK_URL=https://app.example.com/console/api/provider-connections/oauth/huggingface/callback/
```

Host должен входить в Django `ALLOWED_HOSTS`. Production требует HTTPS;
локальный HTTP разрешён только для разработки. Сессии должны храниться на
сервере. Одноразовый state ограничен сроком и связан с пользователем/сессией;
PKCE verifier хранится в секретном хранилище. Hugging Face приложение требует
разрешение `inference-api` и точный зарегистрированный redirect URI. Истечение
токена проверяется сервером; **Authorize again** обновляет то же подключение,
сохраняя runtime ID. Недокументированное автоматическое обновление токена не
предполагается. Кнопка появляется только при доступной серверной конфигурации.
Для остальных подключений реализован BYOK.

Настройте периодическую очистку истёкших/брошенных авторизаций. Сначала dry run,
затем применение ограниченного batch:

```sh
uv run --frozen python manage.py cleanup_provider_oauth --limit 100
uv run --frozen python manage.py cleanup_provider_oauth --limit 100 --apply
```

Например, запускайте применение каждые пять минут scheduler-ом установки.
Неудачное удаление секретов повторяется позднее; число незавершённых verifier
ограничено. Очистка касается OAuth verifier, а не действующих ключей провайдера.

### Сбой во время ротации или отзыва

После падения web-процесса операция может остаться busy с выключенным runtime.
Возраст операции сам по себе не доказывает остановку старого writer. Сначала
остановите/замените эти web-процессы, затем выполните dry run с доверенного хоста:

```sh
read -r -p 'UUID подключения: ' CONNECTION_ID
read -r -p 'Существующий активный staff-пользователь: ' RECOVERY_OPERATOR
uv run --frozen python manage.py recover_provider_connection \
  --connection-id "$CONNECTION_ID" --operator "$RECOVERY_OPERATOR"
```

После подтверждённой остановки старых writer введите точный operation UUID из отчёта:

```sh
read -r -p 'Точный UUID остановленной операции из отчёта: ' CONNECTION_OPERATION_ID
uv run --frozen python manage.py recover_provider_connection \
  --connection-id "$CONNECTION_ID" --operator "$RECOVERY_OPERATOR" \
  --operation-id "$CONNECTION_OPERATION_ID" --confirm-process-stopped --apply
```

Команда отклоняет слишком свежую операцию, блокирует запоздалое завершение,
очищает прежнюю проверку и оставляет runtime выключенным. Проверьте/замените ключ
либо выполните авторизацию заново и явный probe. Флаг `--delete-key` удаляет
сохранённую копию, когда это требуется; сам исходный ключ провайдера не отзывается.

## Работа пользователя

1. Откройте **Model connections** и выберите провайдера.
2. Задайте имя и введите ключ либо пройдите настроенный OpenRouter/Hugging Face flow.
3. Выберите/введите фактический model ID и нажмите **Test connection**. Проверка
   отправляет небольшой настоящий запрос, который может тарифицироваться.
4. При необходимости включите проверки tools/JSON schema. Тестовый инструмент
   проверяется, но не выполняется. Обычный chat probe не включает эти возможности.
5. Обновите каталог и выберите созданный runtime у агента.
6. При замене ключа выполните повторную проверку; отзыв отключает последующие
   вызовы и удаляет сохранённый секрет.

До проверки runtime выключен. Возможности runtime — пересечение проверенных
возможностей его моделей; для разных требований создайте отдельные подключения.
Отзыв не отменяет запрос, уже отправленный по сети.

**Revoke connection** удаляет копию ключа платформы и отключает runtime.
Сам исходный ключ при необходимости нужно отдельно отозвать в аккаунте
провайдера: удаление локальной копии не делает ключ недействительным везде.

Каталог показывает context, цену входа/выхода за миллион токенов USD, tools,
vision, источник и время метаданных, если провайдер их возвращает. Отсутствующее
значение означает «неизвестно». Оно не означает бесплатную модель или отсутствие
возможности. Цены OpenRouter переводятся из per-token в per-million. Эти цены
справочные и не меняют версии `LLMRate` или клиентский тариф. Vision в каталоге
не добавляет платформе новый контракт входных изображений.

У некоторых API нет совместимого `/models` или полного описания. В этом случае
model ID можно ввести вручную и проверить. Ошибка discovery не позволяет
придумывать цену/возможности или объявлять ключ неправильным.

## Fallback и маршрутизация

Владелец выбирает до двух включённых совместимых runtime/model в порядке
приоритета и явно соглашается на передачу входа этим провайдерам. Действуют
allowlist, текущие полномочия и отзыв ключей. Новый run сохраняет снимок маршрута;
редактирование не подменяет его новыми адресатами. Отзыв разрешения может
запретить старого адресата. Маршрут плоский: собственный fallback резервного
runtime не обходится. Вложенные frozen-маршруты и ссылка на себя запрещены.

После ограниченных transport retries можно переключиться при сетевой ошибке,
timeout, обычном rate limit или временном 5xx. Неверный ключ, отсутствие баланса,
квота платформы, невалидный ответ и несовместимый контракт не обходятся fallback.
После первого stream chunk и при наличии предыдущих tool calls/results в
истории переключения нет. Прямые неметрируемые вызовы `LLMService` сохраняют
прежнее поведение.

Каждая попытка учитывается по фактической модели/runtime и версии стоимости.
Неизвестный расход первой попытки удерживает резерв. Резервная модель требует
оставшегося бюджета; fallback не гарантирует однократный внешний эффект.
Фактические направления видны в `llm-calls` и событиях запуска.

## API и эксплуатация

Token API: `/api/v1/provider-connections/`. Session API:
`/console/api/provider-connections/`, с CSRF для записи. Сохранён прежний
staff-managed `/runtimes/`.

Доступны `GET providers/`, список/создание, чтение/изменение `{id}/`, действия
`test/`, `sync-models/`, `rotate-key/`, `revoke/`, а также
`POST oauth/openrouter/start/` и `oauth/huggingface/start/` для сессии. OAuth callback — фиксированный console
route. Все операции проверяют владельца, body ограничен, проверки throttled;
ошибки не возвращают vendor body и ключ. Ответы не кэшируют секретные данные.

Перед rollout выполните миграции, frontend build и обновите web/worker одной
версией. Проверки охватывают новые подключения, прежние runtime/secrets/usage,
CSRF/IDOR, PKCE replay, маршруты, ротацию и обрыв stream. Автотесты используют
вымышленные ответы HTTP. Реальная приёмка аккаунта, модели, цены и передачи
клиентских данных выполняется отдельно с разрешёнными credentials.
