# AI Agents Platform video tutorial EN/RU

[![AI Agents Platform workflow tutorial](presentations/agentops-guide-en-ru/preview.jpg)](https://github.com/Artem7898/ai-agents-platform/releases/tag/demo-en-ru-2026-12-10)

[MP4 video](https://github.com/Artem7898/ai-agents-platform/releases/download/demo-en-ru-2026-12-10/agentops-demo-en-ru.mp4) · [Player ZIP](https://github.com/Artem7898/ai-agents-platform/releases/download/demo-en-ru-2026-12-10/ai-agents-platform-demo-en-ru-2026-12-10.zip) · [English SRT](https://github.com/Artem7898/ai-agents-platform/releases/download/demo-en-ru-2026-12-10/captions.en.srt) · [Russian SRT](https://github.com/Artem7898/ai-agents-platform/releases/download/demo-en-ru-2026-12-10/captions.ru.srt) · [SHA256 checksums](https://github.com/Artem7898/ai-agents-platform/releases/download/demo-en-ru-2026-12-10/SHA256SUMS.txt) · [Release](https://github.com/Artem7898/ai-agents-platform/releases/tag/demo-en-ru-2026-12-10)

The 9:34 tutorial demonstrates local registration, the 14-day trial, provider/API settings, agent setup, workflow limits, human review and usage accounting. It is a silent Full HD recording with separate English and Russian subtitles. English is selected by default in the included player.

## Watch with selectable subtitles

1. Download the **Player ZIP** and extract the entire archive. Keep its files together.
2. Start `sh start-player.sh` on Linux/macOS, or `start-player.bat` on Windows. Python 3 is required. Alternatively run `python3 serve.py` in the extracted `ai-agents-platform-demo-en-ru` folder.
3. Open `http://127.0.0.1:8765/index.html` on the same computer. Press **Play** and choose **Subtitles → English / Русский / Off**. Chapters, transcript, playback speed and full screen are available.
4. Stop the local server with **Ctrl+C** when finished. The included server binds only to `127.0.0.1` and needs no internet connection.

The MP4 also contains `eng` (default) and `rus` subtitle tracks for players that support them. Browser support for embedded MP4 subtitles varies; use the tested HTML player for language switching. Direct `file://` access depends on browser policy; the localhost route was tested in Chromium. GitHub Release assets may be downloaded rather than shown in an inline player. For YouTube, upload the two SRT files as separate language tracks.

## Chapters

| Time | English | Русский |
| --- | --- | --- |
| 00:00 | Scope and viewing controls | Границы демонстрации и субтитры |
| 00:31 | Local registration, trial and workspace | Локальная регистрация, trial и рабочее пространство |
| 01:55 | Provider connections and account options | Подключение провайдеров и авторизация |
| 03:37 | Administrator: probes, fallback and quotas | Администратор: проверки, fallback и квоты |
| 04:44 | Create a task-specific agent | Создание агента для конкретной задачи |
| 05:38 | Build and limit a static workflow | Создание статического workflow и его лимиты |
| 07:08 | Run a ticket and review the result | Запуск заявки и проверка результата |
| 08:32 | Usage, actual capabilities and three gaps | Учёт, реальные возможности и три слабых места |

## What the recording proves

The application UI, Django/PostgreSQL data, real worker, workflow and local destination execute one fictional ticket. The operator corrects the deliberately wrong simulated recommendation from **Acceso** to **Facturación**; the same run completes with exactly one local receipt. The source revision is [`e11fbb6eab2c177c691ef19c961a35943818292c`](https://github.com/Artem7898/ai-agents-platform/commit/e11fbb6eab2c177c691ef19c961a35943818292c).

The customer managed workspace and a separate legacy administrator are explicitly labeled. Model replies, cloud connection diagnostics/catalog and reported usage are synthetic. The provider-site steps are instructional handoff cards with official destinations; no real account is authorized. Real keys, model weights, cloud inference, mail and payments are not used. This recording does not test worker-crash recovery; reproduce that independent acceptance scenario using [the triage guide](triage-demo.md).

The ZIP includes `verification/scenario-evidence.json`, media/player checks, timed captions, chapter data and SHA256 checksums. The video was fully decoded; subtitle switching, seeking, playback, full screen and the mobile player layout were tested in Chromium. Other players may handle MP4 subtitle streams differently.

## Three current product limits

- Registration and verification are a local pilot; no email delivery or external mailbox ownership is proven.
- Managed standalone provider probes/catalog refresh remain blocked pending metered support. A saved key is not a verified connection. The later probe uses a separate legacy administrator and a simulated provider response.
- Workflows are predefined graphs. General autonomous planning, persistent agent memory and dynamic subagents are not demonstrated or provided by this flow.

Owner quotas are configured by privileged staff in Django Admin. Per-run `max_tokens` and `max_output_tokens` are separate limits in **Advanced JSON**. Trial grants have their own frozen policy; BYOK provider charges are separate from platform limits and consumer chat subscriptions.

## Examples

The archive's `examples/` directory contains the system prompt, fictional ES-001 ticket, simulated recommendation, human correction and two workflow JSON forms. Use an active agent in a configured runtime, the registered `ticket_classification` v2 output schema and `save_ticket_classification_v2` tool and a separately enabled local triage sink.

Set **Workflow name** and **Version** through the normal builder fields. Replace `__REPLACE_WITH_NEW_AGENT_UUID__` in `workflow-builder.json`, paste its four fields (`nodes`, `edges`, `limits`, `output_node_id`) into **Advanced JSON**, then **Apply JSON → Save**. The full `workflow-template.json` includes `name`/`version` for reference and is not accepted as-is by the Advanced JSON editor. A template alone does not provision a runtime, provider credentials or the destination.

## Просмотр на русском

1. Скачайте [ZIP с плеером](https://github.com/Artem7898/ai-agents-platform/releases/download/demo-en-ru-2026-12-10/ai-agents-platform-demo-en-ru-2026-12-10.zip) и распакуйте его полностью.
2. В Linux/macOS запустите `sh start-player.sh`; в Windows — `start-player.bat`. Требуется Python 3.
3. Откройте `http://127.0.0.1:8765/index.html`, нажмите **Play / Смотреть** и выберите **Subtitles / Субтитры → Русский**. По умолчанию включён английский язык. Язык интерфейса плеера выбирается отдельно.

В записи показаны регистрация в локальном пилоте, trial, варианты API/BYOK и авторизации, квоты администратора, настройка агента, JSON-схема, лимиты workflow, исправление заявки человеком, квитанция и учёт вызовов. Нажатия автоматизированы, данные вымышленные, ответы LLM/провайдеров имитируются и отмечены в кадре. Сначала используется managed-пространство клиента, затем отдельный legacy-аккаунт администратора. Новое видео не подтверждает качество настоящей модели, отправку письма/платежа или восстановление после аварии worker.

Для воспроизведения сценария нужны отдельно настроенные runtime, активный агент, схема `ticket_classification` v2 и инструмент `save_ticket_classification_v2` и локальный приёмник. В Advanced JSON вставляйте `workflow-builder.json` с UUID своего агента; имя и версию задавайте отдельными полями. Подробности и примеры находятся в README архива.
