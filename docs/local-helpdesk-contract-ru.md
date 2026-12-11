# Локальный контракт helpdesk

[English](local-helpdesk-contract.md) · Русский

Это переносимый контракт локальной песочницы. Он не реализует API Zendesk,
Freshdesk или другого поставщика и не подтверждает настоящую доставку в helpdesk.
Выбранный пользователем вариант — оставить реальный коннектор следующим этапом.

Источник настраивает администратор на доверенном сервере: владелец, неизменяемое
имя источника, workflow и ссылка на секрет. Входящее событие не выбирает workflow,
провайдера, URL, владельца или инструмент. В этой версии существующий владелец
учётной записи представляет изолированный scope клиента; отдельной иерархии
юридических организаций здесь нет.

## Настройка

Примените миграции и задайте `HELPDESK_LOCAL_ENABLED=true`. Создайте случайный
секрет в `LLM_RUNTIME_SECRETS` либо привяжите его alias через существующий
[Secret Manager](secret-manager-ru.md). Реальные значения не передавайте в Git,
аргументах команд или чате. Ключ подписания входа и токен записи в тестовый
приёмник должны быть разными.

Перед включением источника обновите все web/worker процессы на одну версию.
Прежние workers не знают новых ограничений источника. Порядок остановки, миграции
и сверки описан в [аудите обновления](audits/security-roadmap-2026-12-09-ru.md).

Сначала создайте workflow наблюдения. Например, этот пример только ожидает
оператора и вообще не вызывает модель или инструменты:

```sh
uv run --frozen python manage.py shell
```

```python
from django.contrib.auth import get_user_model
from src.workflows.models import Workflow

owner = get_user_model().objects.get(username="artem", is_active=True)
workflow = Workflow.objects.create(
    owner=owner, name="Local helpdesk observation", version=1,
    nodes=[{"id": "approval", "kind": "hitl_approval"}], edges=[],
)
print(workflow.pk)
```

Используйте полученный UUID и уже настроенный alias:

```sh
uv run --frozen python manage.py local_helpdesk_source create \
  --owner artem --name sandbox --workflow WORKFLOW_UUID \
  --secret-name helpdesk-local --mode observe --enable
```

Команда выводит UUID источника и endpoint. В режиме `observe` разрешён только
scoped поиск; workflow и агенты с инструментами записи при настройке отклоняются.
Для классификации добавьте LLM-узел с агентом без инструментов записи и с
версионированной схемой, затем HITL-узел. Результат модели остаётся предложением.

Для отдельной подтверждаемой локальной записи создайте новый источник с
`--mode confirmed --enable --enable-writes` и workflow
[triage V2](triage-v2-evaluation-ru.md). Допустимы узкие инструменты поиска и
`save_ticket_classification[_v2]`; произвольные инструменты не разрешаются.
Инструмент записи требует сохранённого подтверждения, сверяет frozen workflow,
классификацию, вход оператора и актуальное разрешение источника. Отказ и передача
человеку не разрешают запись.

## Подпись события

`POST /api/integrations/local-helpdesk/SOURCE_UUID/events/`, `Content-Type:
application/json`. Тело содержит только:

```json
{"schema_version":1,"event_id":"delivery-001","ticket_id":"ES-001","ticket_version":1,"subject":"Factura","text":"Me han cobrado dos veces la misma factura."}
```

Подпись локального протокола вычисляется над **исходными байтами** тела:

```python
import hashlib, hmac, json, os, time
from urllib.request import Request, urlopen

body = json.dumps({
    "schema_version": 1, "event_id": "delivery-001", "ticket_id": "ES-001",
    "ticket_version": 1, "subject": "Factura",
    "text": "Me han cobrado dos veces la misma factura.",
}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
timestamp = str(int(time.time()))
signature = hmac.new(
    os.environ["LOCAL_HELPDESK_SIGNING_KEY"].encode(),
    timestamp.encode() + b"." + body, hashlib.sha256,
).hexdigest()
request = Request(
    "http://127.0.0.1:8010/api/integrations/local-helpdesk/SOURCE_UUID/events/",
    data=body, method="POST", headers={
        "Content-Type": "application/json",
        "X-Local-Helpdesk-Timestamp": timestamp,
        "X-Local-Helpdesk-Signature": "sha256=" + signature,
    },
)
with urlopen(request, timeout=15) as response:
    print(response.read(4096).decode())
```

Замените `SOURCE_UUID` и задайте ключ локально через защищённое окружение.
Он должен совпадать со значением настроенного серверного alias. Клиентский пример
выполняйте только для своей локальной установки. Часы должны быть синхронизированы;
допустимый возраст подписи по умолчанию 300 секунд. Изменение alias повторно
проверяется под блокировкой до записи. Для ключа Secret Manager действует
настроенный срок кэша `LLM_SECRET_CACHE_TTL_SECONDS`: до обновления кэша может
приниматься прежний ключ. При аварийном отзыве сначала отключите источник в БД,
затем ротируйте ключ и обновите процессы/кэш перед повторным включением.

## Дедупликация и границы

- Уникальны `(source, event_id)` и `(source, ticket_id, ticket_version)`.
  Источник неизменно привязан к владельцу.
- Повтор **того же event_id с тем же содержимым** возвращает `200`, исходные
  `run_id` и квитанцию. Первая доставка возвращает `201`.
- Изменённое содержимое под прежним event_id даёт `409`. Другой event_id для уже
  принятой версии заявки тоже даёт `409`: незарезервированные alias не принимаются.
  Новая версия требует нового event_id и получает отдельный запуск.
- Событие, запуск и outbox-команда сохраняются одной транзакцией. Потеря ответа
  не требует нового event_id. Ограничения конкурентных доставок проверяются на
  PostgreSQL, а не выводятся из поведения SQLite.
- В run сохраняются минимальные разрешённые поля с маскированием email/телефона;
  квитанция содержит идентичности и SHA-256 исходного typed содержимого без текста.
  Маскирование регулярными выражениями не является полным DLP.
- Наблюдаемый запуск сохраняет исходный режим. Позднее включение записи у источника
  не превращает его в запуск с правом записи.
- `confirmed` разрешает только существующий локальный sink. Его уникальная
  квитанция сохраняет первый результат при повторе. Для настоящего поставщика
  потребуется его механизм подписи, account binding, область и срок идемпотентности,
  независимый принимающий контур и сверка `unknown`.

Аварийно отключить запись или весь источник:

```sh
uv run --frozen python manage.py local_helpdesk_source disable-writes --owner artem --name sandbox
uv run --frozen python manage.py local_helpdesk_source disable-source --owner artem --name sandbox
```

Разрешение проверяется перед инструментом, включая прямую проверку в triage-save.
Отзыв не отменяет запрос, который уже ушёл через сетевую границу. Незавершённые
внешние эффекты требуют сверки; слепой повтор после восстановления не допускается.
