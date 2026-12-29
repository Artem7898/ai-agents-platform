# AI Agents Platform

English · [Русский](README_RU.md) · [Guest demo](#try-the-guest-demo) · [Video · 2 min](src/console/templates/sandbox/walkthrough.mp4) · [Offline verifier](#start-testing-in-2-minutes)

A Django 5.2 LTS backend for persisted AI workflows, with Django REST Framework for CRUD, FastAPI for execution commands, PostgreSQL, and a separate outbox worker. Python 3.12 or newer is required.

**Launch the demo on GitHub Pages** · [English](https://artem7898.github.io/ai-agents-platform/#lang=en) · [Español](https://artem7898.github.io/ai-agents-platform/#lang=es) · [Русский](https://artem7898.github.io/ai-agents-platform/#lang=ru)

The project provides a foundation for authenticated workflow execution, graph validation, checkpoints and recovery. External tool effects need their own idempotency guarantees: retrying a message cannot guarantee exactly-once effects in another system. Latency, throughput and availability depend on the deployment and must be measured there.

[Documentation](docs/index.md) · [Security policy](SECURITY.md) · [Browser console](docs/console.md) · [Operations and recovery](docs/operations.md) · [LLM runtimes](docs/llm-runtimes.md) · [Secret Manager](docs/secret-manager.md) · [GGUF pilot](docs/cloud-gguf.md) · [Subscriptions and billing](docs/subscriptions-billing.md)

[Security roadmap implementation](docs/audits/security-roadmap-2026-12-09.md) · [Windows 11 setup](docs/windows-11.md)

[Provider connections, BYOK, model catalog and fallback](docs/provider-connections.md)

[Local SaaS onboarding and 14-day trial](docs/local-saas.md) · [Commercial-plan audit](docs/audits/local-commercial-plan-2026-12-10.md)

The security update requires Django 5.2.20+ and DRF 3.18.2+, adds a waiting-only
triage queue with explicit team grants, versioned handoff/rejection outcomes,
signed local helpdesk ingestion, bounded owner-scoped search and content-free
diagnostics. Apply the new migrations before starting updated processes. Existing
global knowledge-search configuration must be migrated to an explicit
[owner profile](docs/knowledge-security.md); the old URL alone no longer grants
access. Real-provider delivery and production-host controls require separate
acceptance checks documented in the roadmap audit.

The [AgentOps console](docs/console.md) at `/console/` uses Django sessions for the dashboard, agent and workflow management, run inspection and billing views. Build the frontend before serving the console, or use the application Docker build. Choose **English**, **Español** or **Русский** at sign-in or in the header. The browser remembers this preference. Switching the interface language leaves ticket text and prompts unchanged.

## Try the guest demo

[Two-minute walkthrough (MP4)](src/console/templates/sandbox/walkthrough.mp4) · [Guest guide](docs/console.md#interactive-platform-demo) · [Recovery scenarios and evidence](docs/guest-review.md) · [Host the demo over HTTPS](docs/sandbox-hosting.md)

Choose a demo language at the top of this page. For a separately hosted sandbox, use the HTTPS address ending in `/sandbox/platform/` supplied by the host. The demo runs in your browser with synthetic data. You can try it without an account, download, installation, API key, wallet or payment. Choose **Watch · 2 min** to play the video with English, Spanish or Russian subtitles.

1. Select **Run ES-001**. Change **Access** to **Billing** for the duplicate charge, confirm and repeat the confirmation. Both confirmations should show the same receipt ID.
2. In **Recovery**, select **Lost response**, run the notification, simulate the lost response and check retry safety. With browser storage enabled, reload the page. The history should still show one simulated dispatch, `outcome_unknown` and `retry_denied`.
3. Open **Evidence report** to compare expected and actual results, inspect the event timeline and check the build revision when available. The receipt records the operator’s decision. Delivery of the separate notification remains unknown.

For offline use, select **Download raw file** on [platform.html](src/console/templates/sandbox/platform.html) and open it in a browser with JavaScript enabled. The standalone file omits the video and deployment metadata. The [original 9:34 tutorial](docs/agentops-video-guide.md) covers the full console.

## Start Testing in 2 Minutes

With Python 3.12 installed, run the offline verifier from the root of your checkout or the extracted repository ZIP. It uses Python's standard library and runs without Docker, a database, or API keys. [Download the repository ZIP](https://github.com/Artem7898/ai-agents-platform/archive/refs/heads/main.zip)

```sh
python3 -I scripts/verify_effects_evidence.py docs/evidence/recovery-audit/bundle --expected-manifest-sha256 8d2331a30c26f2099e121eb4c8421c09046529650d65b2401f0bdcd7c72248e2
```

On Windows, use `py -3.12` in place of `python3`. A successful check prints `"verified": true` and `"cases": 5`. The verifier checks the integrity and consistency of the published synthetic recovery evidence. To run a fresh crash and recovery scenario, follow the [reproduction guide](docs/recovery-evidence-demo.md).

If the check fails, include your OS, Python version, commit or download URL, exact command, exit code, and output with sensitive details removed. [Report a verifier bug](https://github.com/Artem7898/ai-agents-platform/issues/new)

For suspected vulnerabilities, use the private reporting channel in the [security policy](SECURITY.md#reporting-a-vulnerability).

## Choose a local scenario

| Scenario | Scope and limits |
| --- | --- |
| [Browser sandbox](docs/console.md#browser-sandbox) | Open the host’s sandbox URL, create a temporary test account, run a synthetic workflow and check why a retry is blocked after a lost response. Testers need no installation or API keys. |
| [Standard setup](#local-setup) | Start PostgreSQL, web and a separate worker. Sign in with an existing Django account. The example environment disables self-registration, billing, triage demos, local helpdesk intake, commercial triage and external operations. |
| [Local onboarding](docs/local-saas.md) | A development-only mode uses an encrypted local outbox for confirmation. It sends no email. A verified workspace owner explicitly starts the 14-day trial. Trial limits apply even when billing is off. |
| [Ticket triage](#ticket-triage-demo) | The meeting script prepares a local operator and fictional tickets. Keep demo receipts separate from evidence of delivery to a customer's system. |
| [Solana recovery in the browser](docs/console.md#solana-recovery) | Confirm four synthetic transfers, interrupt the last acknowledgement and reconcile the receipt in PostgreSQL. Check that replay leaves the balance unchanged. The [command-line exercise](docs/side-effects.md#solana-worker-recovery) also tests a real process crash. |
| [Solana transfer prototype](docs/side-effects.md#solana-transfer-prototype) | Run signed test transfers in the in-memory LiteSVM simulator. Check replay handling and balance changes locally with synthetic funds. |

**Account lifecycle.** Closing a workspace stops new work and retains history. A separate [account deletion request](docs/data-retention.md) suspends the account and returns a request ID. An authorized staff member must process local erasure with `process_account_deletion`. Check `local_completed`, blockers and `external_actions`. A pseudonymous ID, receipts and required accounting records remain. Backups and remote copies require separate handling.

**Ticket data.** Use synthetic or de-identified input for a general console run (`/console/api/execute/`). The database can retain the original ticket text in `input_data`. Triage and managed workspace runs mask recognized contacts before sending requests to the model. Other runs can enable this with `LLM_MASK_CONTACTS_FOR_ALL_CALLS`. Masking leaves the stored input unchanged. See [data retention](docs/data-retention.md).

## Video tutorial EN/RU

[Open the EN/RU tutorial video (MP4, 9:34)](docs/presentations/agentops-guide-en-ru/agentops-demo-en-ru.mp4)

[![AI Agents Platform tutorial with English and Russian subtitles](docs/presentations/agentops-guide-en-ru/preview.jpg)](docs/agentops-video-guide.md)

Download the silent MP4 and open it in a player that supports embedded subtitles. English is the default subtitle track. Russian is also available. [Viewing guide and chapters](docs/agentops-video-guide.md)

The walkthrough covers local registration and a 14-day trial, provider/API options, agent configuration, token limits, a structured workflow, human correction and a saved receipt. It visibly switches from a customer managed workspace to a separate legacy administrator for privileged actions. The application, PostgreSQL, worker and local sink are real; LLM/provider responses and usage are simulated. No real cloud request, account authorization, email or payment occurs.

## Author

- Author: [Artem7898](https://github.com/Artem7898).

## Ticket triage demo

Open **Tickets** / **Solicitudes** / **Заявки** at `/console/triage/` with the required [review permissions](docs/triage-operator-queue.md). See [setup and commands](docs/triage-demo.md).

- **V1 recovery proof.** `triage_demo proof` uses eight fictional Spanish tickets and stops a worker after the local HTTP receiver commits. Compare the run ID before and after recovery, the number of attempts and the number of distinct receipts. The command accepts V1 only.
- **V2 meeting.** `deploy/triage/meeting.py` uses four fictional tickets and local Ollama with `qwen2.5:3b`. Preparation downloads service images and model weights. An approved category can produce a local receipt. Handoff and rejection skip the write. Recording a manual handoff after classification failure leaves the run failed. It creates no ticket in another queue.
- **[Supervised pilot](docs/commercial-pilot.md).** The optional V2 commercial profile defaults to `qwen2.5:7b`. [Model admission](docs/triage-v2-evaluation.md) requires a qualification report for the selected model configuration and a separate baseline report. Both reports are pinned by SHA-256 and use the same held-out set of 300–500 customer-approved cases. The candidate must pass the quality thresholds and regression checks. An authorized confirmation writes a local PostgreSQL receipt. `triage_pilot_metrics` depends on supplied timings and cost inputs.

A live local inference run requires the installed model and a successful probe. The tutorial and mock-provider tests use simulated responses. A schema check alone cannot measure routing accuracy.

## External-operation recovery

The optional [external-operation ledger](docs/side-effects.md) records logical intents, attempts, provider evidence and versioned review decisions separately from workflow commands. It preserves unknown outcomes after a crash and reconciles before a permitted retry; strict policy does not treat missing provider records as proof of rejection. The feature is disabled by default and initially uses a local fake-email protocol with synthetic data. It does not send real email or payments. Existing outbox, workflow and triage contracts are preserved. See the [ADR](docs/adr/side-effect-outcome-uncertainty.md) for evidence requirements and the limits of local fencing.

[Recovery Safety + Independent Evidence + Human-Centered UX audit](docs/audits/recovery-evidence-ux.md) separates existing functionality, completed gaps and deferred real-provider work. The optional path adds a versioned transition journal, fresh-proof collector/offline verifier, clearer operator review and read-only overdue monitoring. [Reproduce the local proof](docs/recovery-evidence-demo.md); it checks a separate synthetic receiver and does not certify real email delivery.

## Recovery and operator review

A worker can recover a completed approval without spending a sibling branch’s attempts. It checks the recorded LLM outcome before sending again. A conflicting receipt puts only the affected operation into review so the rest of the batch can continue.

Before restarting workers, apply migrations with `uv run --frozen --all-extras python manage.py migrate`. Migration `side_effects.0006` adds the conflict reason to Django’s choices. It adds no database columns. See [worker recovery](docs/operations.md), [usage reconciliation](docs/llm-usage.md), [receipt review](docs/side-effects.md) and [workflow editing](docs/console.md).

## Independent Evidence Review

AI Agents Platform has a publicly available, limited
independent evidence integrity review conducted by
BeyondGlobal / 0XCON under Operation OPEN PROOF.

**Assessment classification:**
LIMITED DOCUMENTATION REVIEW — RECOVERY NOT
INDEPENDENTLY TESTED

The review independently verified published SHA-256
commitments, evidence provenance references, and a
digest-only negative control.

It did not independently reproduce worker crash recovery,
execute the upstream semantic verifier, or assess real
provider exactly-once guarantees or production security.

[View the pinned OPEN PROOF evidence release](https://github.com/Kushmanmb/0xcon-public-evidence/tree/91d6a6c22d69c0a82e5f275266bfd5bc85c28e13c23faa3e912fa247b9dd80e7/ai-agents-platform)

Independent reviewer: BeyondGlobal / 0XCON

Publication: December 2026

## Upgrading to Django Nova 0.7.5

[PR #41](https://github.com/Artem7898/ai-agents-platform/pull/41) upgrades Django Nova from 0.6.4 to [0.7.5 at `40d85a0`](https://github.com/Artem7898/django-nova/commit/40d85a05b32a8f5ddb50d9d640362a3fafc7ecb3). The platform stays on Django 5.2 LTS (`>=5.2.20,<5.3`). The lock files also pin `sqlparse` 0.6.1 and `parse5` 8.1.1. Follow the local setup below to refresh both environments. This update adds no database migration.

**Before restarting web and worker processes**, check [proxy routing and TLS trust](docs/provider-connections.md). Both the default and managed LLM clients and the OpenRouter and Hugging Face OAuth exchanges now use `trust_env=False`. They ignore HTTPX proxy and CA environment variables. If you rely on a proxy or private CA, configure it explicitly and test connectivity with certificate verification enabled.

| When a workflow stops or waits | What the worker does |
| --- | --- |
| Cancellation was committed before the final failure | Cancels the run and completes the command without another attempt. Already submitted operations still need reconciliation. |
| A workspace is at capacity | Looks for other eligible commands beyond the first page. Waiting costs no attempt. The worker checks access and capacity again under lock. |
| Several coordinators handle [external operations](docs/side-effects.md) | On PostgreSQL, a busy or stale claim leaves room in the batch for another candidate. Under strict policy, uncertain delivery stays in review. |
| A provider fails temporarily | After local retries and eligible fallback routes, the outbox can resume from a checkpoint for an LLM failure before the first stream chunk or a transient read-only `search_knowledge_base` failure. Each request can incur a charge. Partial streams and uncertain writes are excluded. Investigate `tool_outcome_unknown` before repeating a write. |
| A heartbeat fails | A dedicated database connection allows up to two retries within the lease deadline for selected transient errors. On lease loss the worker stops without acknowledging the command. |

### Reviewing LLM reservations

Automatic recovery is **off by default**. First preview a page on an isolated PostgreSQL database. The command scans across workspaces.

```sh
uv run --frozen python manage.py reconcile_llm_reservations --dry-run --limit 100
```

Compare the proposed changes with the [usage ledger](docs/llm-usage.md). After ownership ends, recovery releases holds for calls proven unsent. A recorded dispatch with unknown usage keeps its holds pending reconciliation. Check the original provider record before considering any resend.

After review, replace `--dry-run` with `--apply`. Pass `next_cursor` as `--cursor` to continue. For periodic checks, enable `LLM_RECOVERY_ENABLED=true` on one continuous `runworker` and restart it. By default it checks up to 100 records aged at least 60 seconds every 60 seconds. `runworker --once` skips this sweep. See [worker operations](docs/operations.md) and [production rollout and rollback](deploy/production/README.md).

## Local setup

Install [uv](https://docs.astral.sh/uv/), Node.js 24 and Docker with Compose, then:

```sh
git clone https://github.com/Artem7898/ai-agents-platform.git
cd ai-agents-platform
cp .env.example .env
uv sync --frozen --extra dev
npm --prefix frontend ci
npm --prefix frontend run build
docker compose up -d --wait postgres
uv run --frozen python manage.py migrate
uv run --frozen python manage.py createsuperuser
uv run --frozen python manage.py drf_create_token YOUR_USERNAME
```

The lock file pins dependencies, including the Nova Git revision. Keep credentials outside Git. The legacy global OpenAI client uses `OPENAI_API_KEY`. A managed local Ollama runtime can use an explicitly allowed endpoint without an OpenAI key. Verify the model's license separately before commercial use.

Start the web process and worker in separate terminals:

```sh
uv run --frozen uvicorn config.asgi:application --host 127.0.0.1 --port 8000 --reload
```

```sh
uv run --frozen python manage.py runworker
```

A web process alone accepts commands but does not consume the queue. PostgreSQL is required for the multi-worker locking and recovery guarantees; SQLite is only a lightweight local/test option.

Open `http://127.0.0.1:8000/console/` and sign in with the Django username and password. The API token created above is for the Token APIs and is not needed by the browser console.

Alternatively, run the application and its database in containers:

```sh
cp .env.example .env
docker compose up --build -d
docker compose exec web python manage.py createsuperuser
docker compose exec web python manage.py drf_create_token YOUR_USERNAME
```

Compose binds PostgreSQL and HTTP to loopback and uses development-only database credentials. It is a local setup, not a production deployment manifest.

## Authentication and API

Both API versions use `Authorization: Token <key>`. A Django session in the admin or console does not replace this token. Outside a workspace, ordinary users see owned resources and staff can manage legacy records. In a workspace, access depends on membership, role and the requested action. For a shared workspace, send `X-Workspace-ID` on supported requests. Triage delegation requires an explicit assignment. Keep tokens private and use HTTPS outside localhost.

- `/api/v1/agents/`: agent CRUD.
- `/api/v1/runtimes/`: staff-managed LLM runtime configuration; owners can read their runtimes.
- `/api/v1/provider-connections/`: owner-managed BYOK connections, model checks/catalogs and explicit fallback routes.
- `/api/v1/workflows/`: workflow CRUD.
- `/api/v1/output-schemas/`: authenticated read-only catalog of structured result contracts.
- `/api/v1/runs/`: run inspection; state changes use explicit commands.
- `/api/v2/runs/execute`: queue execution.
- `/api/v2/runs/{run_id}`: inspect status, input and output.
- `/api/v2/runs/{run_id}/events?after=0&limit=100`: inspect paginated persisted events.
- `/api/v2/runs/{run_id}/resume`: queue human input for a waiting run.

Create a workflow using the CRUD API or Django admin. Only `llm_call` nodes require an agent. The following example assumes a workflow that accepts a `prompt` field. Replace the token and workflow UUID locally.

```sh
curl --fail-with-body http://127.0.0.1:8000/api/v2/runs/execute \
  -H 'Authorization: Token YOUR_TOKEN' \
  -H 'Content-Type: application/json' \
  -d '{"workflow_id":"WORKFLOW_UUID","input_data":{"prompt":"Summarize this text"}}'
```

An optional `Idempotency-Key` header (1–128 characters) prevents duplicate execution commands within its scope. Execution commands return `202 Accepted` with the run identifier. Acknowledgement means the command is persisted; inspect the run to learn whether execution completed:

```sh
curl --fail-with-body http://127.0.0.1:8000/api/v2/runs/RUN_UUID/events \
  -H 'Authorization: Token YOUR_TOKEN'

curl --fail-with-body http://127.0.0.1:8000/api/v2/runs/RUN_UUID/resume \
  -H 'Authorization: Token YOUR_TOKEN' \
  -H 'Content-Type: application/json' \
  -d '{"input":{"approved":true}}'
```

Use this generic approval example for a run in `waiting_human` whose input contract accepts `approved`. Specify `node_id` alongside `input` when multiple approvals are pending. Use the triage queue for ticket decisions. For `waiting_access`, restore access and use the separate trial resume action on the same run. Event pages return `next_after` and `has_more` with a page size of up to 200.

Use the generated development OpenAPI documentation at `/api/v2/docs` for exact request/response schemas. Documentation endpoints are disabled in production.

Execution controls use the same Token header. `POST /api/v2/runs/{run_id}/resume` accepts `{"node_id":"approval","input":{"approved":true}}` and queues durable work. `POST /api/v2/runs/{run_id}/cancel` requests cancellation. A worker checks for cancellation at execution boundaries. Tool timeouts limit local waiting and cannot reverse a committed external effect.

Staff can inspect aggregate run and command counts, oldest pending age, expired processing leases and checkpoint token totals with `GET /api/v2/operations`. Use the invocation ledger for individual provider attempts and reconciliation. The operations endpoint returns no payloads or monetary charges.

## Workflow behavior

Graph validation rejects duplicate node IDs, unknown edge endpoints and cycles. Execution is sequential by default. Set `limits.max_parallel_nodes` to 2–8 to overlap independent model and tool calls. A shared successor runs once after its predecessors finish or are skipped, provided at least one incoming edge is active. [Parallel workflows](docs/parallel-workflows.md) explains dependency checks and recovery. Human decisions still resume through the durable command queue.

Operators can [compare policies and limits](docs/shadow-policies.md) on recorded events or follow new events with `python manage.py shadow_policies`. The report shows differences without calling a provider or changing the run.

Conditions use structured values such as `{ "path": "decision", "op": "eq", "value": true }` rather than executable Python expressions. A workflow can select `output_node_id` and configure limits including `max_steps`, `max_parallel_nodes`, `max_duration_seconds`, `max_tool_calls`, `max_tool_repairs`, `max_output_repairs`, `max_tokens`, `max_output_tokens` and `tool_timeout_seconds`. See the schemas in `src/workflows/schemas.py` for defaults and validation rules. Agent `tool_ids` are an execution allowlist, not merely suggestions to the model.

Tool batches are validated before execution. Invalid arguments can request a bounded model correction, with counters preserved across recovery and each attempt charged to the normal usage budget. [Schema-first tools](docs/schema-first-tools.md) covers `max_tool_repairs`, typed execution context and failure behavior.

LLM nodes can select a versioned server output schema and pass validated JSON objects to downstream nodes. See [structured workflow results](docs/structured-results.md) for contract selection, frozen versions and `max_output_repairs`. Before using a tool, check its prerequisites. [Knowledge search](docs/knowledge-security.md) needs an owner profile and a functioning search service. Both ticket save tools require a recorded decision and the appropriate triage mode. The optional `record_demo_email_intent` records a synthetic intent only.

Runs preserve a snapshot of the workflow definition so editing a workflow does not change an existing run. Persisted events support inspection; they do not provide an API for undoing an external side effect or arbitrary time-travel rollback.

## LLM runtimes

The console's **Model connections** page adds a provider registry, server-only
BYOK secrets, OpenRouter/Hugging Face account authorization, connection probes, model metadata
and explicit owner-selected fallbacks. Configure a writable secret store and
approve endpoints before use; existing runtimes remain available. See
[provider connections](docs/provider-connections.md) for setup and limitations.

Provider listings describe supported transports. OAuth, key validation, model discovery and fallback require separate checks against the selected provider. In managed workspaces, standalone connection probes and catalog refreshes are blocked pending usage accounting for these requests.

An agent can select a managed runtime through `runtime_id`: OpenAI, Ollama, or an OpenAI-compatible endpoint. Runtime profiles declare supported request features and allowed models; endpoint URLs and credential aliases are controlled by the server operator. Agents without a runtime keep the global `OPENAI_API_KEY` / `OPENAI_BASE_URL` configuration. See [LLM runtimes](docs/llm-runtimes.md) for setup, access controls, run snapshots, compatibility testing and follow-up work.

Managed credential aliases can use Vault KV v2, AWS Secrets Manager and Google Secret Manager concurrently. [Secret Manager and rotation](docs/secret-manager.md) covers server bindings, SDK extras, access policies and TTL-bound key rotation without interrupting active client leases.

The [portable GGUF pilot](docs/cloud-gguf.md) describes a separate llama.cpp server, artifact verification, TLS and benchmark commands. Supply the model and infrastructure separately. Measuring hosting cost requires the actual price and billable lifetime of the deployment.

## LLM usage and quotas

Workflow calls now have an owner-scoped invocation ledger, concurrency-safe request/token quotas, and optional versioned cost estimates. Staff manages quota policies; unknown provider usage stays unresolved until reconciliation. See [LLM usage and quotas](docs/llm-usage.md) for API access, reservation semantics and operational limits.

[Subscriptions and metered overage](docs/subscriptions-billing.md) adds immutable monthly plans, paid calendar periods, consented overage caps and internal invoices. Billing is disabled by default; payment confirmation is a staff attestation until a payment provider is selected.

## Checks

Use a PostgreSQL test database and a role allowed to create the test database:

```sh
uv sync --frozen --all-extras
npm --prefix frontend ci
npm --prefix frontend run typecheck
npm --prefix frontend run format:check
npm --prefix frontend test
npm --prefix frontend run build
DJANGO_SETTINGS_MODULE=config.settings.test uv run --frozen --all-extras pytest -ra
uv run --frozen --all-extras python manage.py makemigrations --check --dry-run
uv run --frozen --all-extras ruff check .
uv run --frozen --all-extras python scripts/audit_sql.py src config
uv run --frozen --all-extras pyright
uv build --wheel
uv run --frozen --all-extras python scripts/wheel_smoke.py
```

The browser suites require the console build, Playwright, Chromium and `CONSOLE_BROWSER_TESTS=1`. Without that switch pytest skips them. Review the skip summary. A successful static SQL check does not establish that every query is safe. The wheel smoke check separately installs the base package and AWS/GCP extras outside the checkout and needs network access to packages and Git. See [CI](.github/workflows/ci.yml) for the PostgreSQL 16 and browser setup.

## Production

Use `DJANGO_SETTINGS_MODULE=config.settings.prod` for every process. Startup checks require a `SECRET_KEY` of at least 50 characters, a PostgreSQL `DATABASE_URL` and an explicit JSON list of non-local `ALLOWED_HOSTS`. Generate a random key. Supply the credentials required by each selected runtime through your secret manager. Validate provider access separately. Configure HTTPS at the reverse proxy and explicitly list allowed frontend origins as needed. Set `TRUST_PROXY_HEADERS=true` only behind a trusted proxy that overwrites forwarding headers and blocks direct client access to the app.

The Docker image defaults to production settings and starts with an empty Uvicorn proxy allowlist. For per-client IP rate limits behind a reverse proxy, set `FORWARDED_ALLOW_IPS` to the trusted proxy addresses and configure the proxy to overwrite forwarded headers. The local Compose file explicitly selects development settings. Run `python manage.py` and `uvicorn` directly inside the image. Install dependencies when rebuilding the image.

Before starting web and worker processes:

```sh
uv run --frozen python manage.py check --deploy
uv run --frozen python manage.py migrate --noinput
uv run --frozen python manage.py collectstatic --noinput
```

Start `uvicorn config.asgi:application` and `python manage.py runworker` as separate supervised processes using the same release and database. Configure storage retention, metrics, alerts and tested backup/restore before accepting real workloads. The Docker image supports the same commands. In a managed build environment that needs a custom CA, pass a combined trusted bundle as an optional BuildKit secret: `docker build --secret id=proxy_ca,src=/path/to/combined-ca.pem .`; the certificate is mounted only during dependency installation.

[Operations](docs/operations.md) covers migrations, leases, retries, backup and recovery. The [MIT license](LICENSE) applies to this repository; dependencies retain their own licenses.
