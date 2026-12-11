# Установка на Windows 11

[English](windows-11.md) · Русский

Этот вариант запускает Python web и worker **нативно в Windows**, а PostgreSQL,
Redis и Ollama — в Linux-контейнерах Docker Desktop с WSL2. Он предназначен для
локальной разработки и демонстрации на вымышленных данных. Публичный сервер
требует отдельной эксплуатационной настройки.

Скрипты PowerShell, фиксированный `uv.lock`, проверка совпадения runtime и
отдельный Windows CI входят в репозиторий. Полноценная ручная установка на
конкретном Windows 11 компьютере остаётся приёмкой владельца этого компьютера;
Linux-прогон и Windows runner не доказывают наличие Docker Desktop, виртуализации,
достаточной памяти и работоспособность драйвера GPU на вашем устройстве.

## Подготовка

1. Установите обновления Windows 11, включите аппаратную виртуализацию. Установите
   Docker Desktop с backend WSL2 и Linux containers, затем запустите его.
2. Установите Git for Windows, PowerShell 7, Node.js 24 LTS с npm и uv. Если
   используете winget, готовые команды ниже устанавливают приложения из его
   настроенных источников; подтвердите предлагаемые издатели и лицензии:

   ```powershell
   winget install --exact --id Git.Git
   winget install --exact --id Microsoft.PowerShell
   winget install --exact --id OpenJS.NodeJS.LTS
   winget install --exact --id astral-sh.uv
   winget install --exact --id Docker.DockerDesktop
   ```

3. Откройте **новый** терминал PowerShell 7 после установки. Проверьте `git
   --version`, `uv --version`, `node --version`, `npm --version`, `docker version`
   и `docker compose version`. Нужен Node 24 и Compose v2 с `up --wait`. Если
   winget уже выдаёт другую LTS-ветку Node, установите Node 24 из официального
   дистрибутива вместо продолжения с неподдерживаемой версией.
4. Выделите Docker достаточно RAM. Модель `qwen2.5:7b` может не помещаться в
   доступную память; начните с `qwen2.5:3b` и проверьте реальный structured-output
   probe. Само наличие загруженных весов не подтверждает возможность инференса.

## Готовые команды

```powershell
git clone https://github.com/Artem7898/ai-agents-platform.git
Set-Location ai-agents-platform
# Выполняет только просмотренный локальный скрипт; системную ExecutionPolicy не меняет.
pwsh -NoProfile -ExecutionPolicy Bypass -File .\scripts\windows\Setup.ps1
.\.venv\Scripts\python.exe manage.py createsuperuser
```

Setup создаёт `.env` с уникальными локальными паролями и ограничивает ACL файла
текущим пользователем. Уже существующий `.env` сохраняется. Если он относится к
другой установке, сначала проверьте его адрес БД. Скрипт останавливается на первой
ошибке, не удаляет volumes, не останавливает другие контейнеры и не меняет
зависимости в lock-файле. Он устанавливает Python 3.12, зависимости `dev`, собирает
интерфейс, запускает инфраструктуру и выполняет обычные миграции/collectstatic.
Для внешней БД используйте `-SkipInfrastructure` с заранее настроенным `.env`;
`-SkipFrontend` допустим только если bundle уже собран для этой ревизии.

В первом терминале:

```powershell
pwsh -NoProfile -ExecutionPolicy Bypass -File .\scripts\windows\Start.ps1 -Service Web
```

Во втором терминале из **той же директории и ревизии**, без отличающихся
переменных окружения:

```powershell
pwsh -NoProfile -ExecutionPolicy Bypass -File .\scripts\windows\Start.ps1 -Service Worker
```

Откройте <http://127.0.0.1:8010/console/>. Оператор triage работает по адресу
<http://127.0.0.1:8010/console/triage/> после подготовки демонстрационного сценария.
Сервер Ollama на `/v1` не является интерфейсом пользователя, поэтому его 404 при
открытии браузером не свидетельствует о неисправности платформы.

Перед стартом каждый процесс печатает SHA коммита, hash исходного кода и lock,
фактические версии Python/Django и свой тип. Они сравниваются с
`deploy/windows/reports/runtime-manifest.json`, созданным Setup. После изменения
ревизии, кода, bundle, зависимостей или интерпретатора остановите **оба** процесса
и повторите Setup. Это проверка одной локальной рабочей копии; не редактируйте её
во время проверки восстановления. Системные переменные окружения имеют приоритет
над `.env`, поэтому не запускайте процессы с различающимися overrides.

Файлы доказательств и fixtures оценщика закреплены как LF в `.gitattributes`.
Это сохраняет их точные hashes при `core.autocrlf=true`. Не преобразовывайте их
переносы строк вручную; Windows CI проверяет hashes и запускает оценщик.

## Модель и демонстрация

```powershell
docker compose --env-file .env -f deploy/windows/compose.yaml exec -T ollama ollama pull qwen2.5:3b
```

Для вымышленных заявок установите в локальном `.env`
`DEMO_TRIAGE_ENABLED=true`, перезапустите web/worker и используйте
[пошаговый triage-сценарий](triage-demo-ru.md) с endpoint
`http://127.0.0.1:11436/v1`, моделью `qwen2.5:3b` и реальным именем созданного
оператора. В PowerShell переменные задаются как `$env:DEMO_TRIAGE_ENABLED = 'true'`,
а перенос строки — обратной кавычкой; Bash-команды `export`, `timeout`, `kill -9`
и `.venv/bin/python` копировать в нативный терминал нельзя. Доказательный сценарий
с POSIX SIGKILL запускайте в Linux/WSL2 согласно исходной инструкции: Windows
`Stop-Process` не подменяет факт прохождения Linux crash-harness.

Порты контейнеров доступны только с этого компьютера: PostgreSQL `55434`, Redis
`56380`, Ollama `11436`; web по умолчанию `8010`. Проверить занятый порт:

```powershell
Get-NetTCPConnection -LocalPort 8010 -ErrorAction SilentlyContinue
# При необходимости выбрать свободный порт, сохранив адрес 127.0.0.1.
pwsh -NoProfile -ExecutionPolicy Bypass -File .\scripts\windows\Start.ps1 -Service Web -Port 8011
```

Не завершайте неизвестный процесс ради освобождения порта. Для остановки web или
worker нажмите Ctrl+C в его терминале. Для остановки только этой инфраструктуры:

```powershell
docker compose --env-file .env -f deploy/windows/compose.yaml stop
```

`down -v` удаляет БД и веса моделей; такой команды в Setup нет. Пароли локального
Compose и development settings нельзя переносить в production. Для раздельных
прав БД и приёмки эксплуатации см. [роль БД](https://github.com/Artem7898/ai-agents-platform/blob/main/deploy/postgres/README.md) и
[эксплуатационную проверку](security-operations-ru.md).
