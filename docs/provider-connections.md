# Provider connections, model catalog, and fallback

English · [Русский](provider-connections-ru.md)

The console's **Model connections** page at `/console/connections/` lets an
authenticated owner add a provider, test a selected model, refresh its catalog,
rotate or revoke a credential, and choose an explicit fallback route. The
dashboard links to these connections. Browser requests go to this application's
backend; provider credentials never appear in connection responses or run
snapshots.

Existing managed runtimes, global OpenAI configuration, Ollama workflows,
structured results, tool authorization, quotas, and billing retain their APIs.
New connections create owner-scoped managed runtimes that can be selected by an
agent. No subscription to a provider's consumer chat product is treated as an API
credential.

## Provider catalog

The registry describes OpenAI-compatible chat transports. It does not imply
support for every native vendor API, every model, or every optional feature.

| Provider | API base |
| --- | --- |
| OpenAI | `https://api.openai.com/v1` |
| OpenRouter | `https://openrouter.ai/api/v1` |
| LLM API / LLM Gateway / LiteLLM | Operator-approved custom HTTPS endpoint |
| Portkey | `https://api.portkey.ai/v1` |
| Helicone AI Gateway | `https://ai-gateway.helicone.ai` |
| Orq.ai | `https://my.orq.ai/v2/router` |
| Together AI | `https://api.together.xyz/v1` |
| Fireworks AI | `https://api.fireworks.ai/inference/v1` |
| Groq | `https://api.groq.com/openai/v1` |
| DeepInfra | `https://api.deepinfra.com/v1/openai` |
| Novita AI | `https://api.novita.ai/v3/openai` |
| Anthropic compatibility API | `https://api.anthropic.com/v1` |
| Mistral AI | `https://api.mistral.ai/v1` |
| Cohere compatibility API | `https://api.cohere.ai/compatibility/v1` |
| xAI | `https://api.x.ai/v1` |
| DeepSeek | `https://api.deepseek.com/v1` |
| Alibaba Cloud Model Studio | `https://dashscope-intl.aliyuncs.com/compatible-mode/v1` |
| Perplexity | `https://api.perplexity.ai` |
| Hugging Face Inference Providers | `https://router.huggingface.co/v1` |
| Ollama | Existing local profile; operator-selected host and port |

Alibaba's mainland endpoint is a separate approved alternative. Keys, regions,
account permissions, and models must agree. Portkey uses its gateway key in
`x-portkey-api-key`; the optional virtual key is stored as a separate secret
header. Provider identity determines authorization headers; users cannot supply
arbitrary headers or redirect credentials to another endpoint.

Registry entries include links to vendor documentation. Account-specific
availability is established by discovery and a model probe, not by inclusion in
this table. All real-provider acceptance tests require appropriate credentials;
the automated suite uses synthetic mocked HTTP responses.

## HTTPX proxy and TLS settings

Four clients set `trust_env=False` explicitly. These are the default LLM client,
the client for a configured runtime, and the OpenRouter and Hugging Face OAuth
code exchanges. Each keeps certificate and hostname verification enabled.
Runtime endpoints, BYOK credentials and gateway headers still come from the
selected configuration. Other clients retain their own settings.

Before upgrading, check the network policy for both the web process and the
worker. These four clients ignore `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY` and
`NO_PROXY`. A deployment that requires a proxy must configure an approved route
before enabling traffic. Without it, connections may fail or go directly to the
destination. An operator-maintained deployment can pass an explicit `proxy=`
to the appropriate HTTPX constructor. The platform exposes no per-user proxy
setting.

The clients also ignore `SSL_CERT_FILE` and `SSL_CERT_DIR`. For a private CA,
have the deployment owner provide a read-only PEM bundle containing the
approved roots for all required endpoints. Build an explicit TLS context in
the relevant client factory with
`context = ssl.create_default_context(cafile="/etc/platform/approved-roots.pem")`.
Pass `verify=context` alongside `trust_env=False` and retain the existing
timeouts and redirect policy. This requires a deployment-specific code change.
Test the approved route and certificate chain in staging, then restart web and
worker processes to replace cached clients. Roll back both processes together
if the connectivity check fails.

HTTPX handles `.netrc` authentication separately through
[NetRCAuth](https://www.python-httpx.org/advanced/authentication/).
For the environment settings see the [HTTPX reference](https://www.python-httpx.org/environment_variables/).

## Operator setup

Apply migrations, build frontend assets, and deploy matching web/worker code:

```sh
uv sync --frozen --extra dev
uv run --frozen python manage.py migrate
npm --prefix frontend ci
npm --prefix frontend run build
```

Enable only the endpoints you intend to use. The existing exact allowlist remains
authoritative at save time and dispatch; selecting a provider does not expand it.
For example, a single-line `.env` value:

```dotenv
LLM_CONNECTIONS_ENABLED=true
LLM_ALLOWED_BASE_URLS=["https://api.openai.com/v1","https://openrouter.ai/api/v1","https://api.groq.com/openai/v1"]
```

Preserve approved existing Ollama/custom endpoints when editing this list.
Custom gateways require their exact HTTPS API base. Plain HTTP remains limited
to the Ollama profile. Credentials, query strings, fragments, ambiguous paths,
and unapproved destinations are rejected. Requests do not follow redirects.

### Secret storage

The default `LLM_CONNECTION_SECRET_BACKEND=disabled` refuses credential writes
until an operator configures storage. The application database contains
connection metadata and generated `conn.<uuid>` aliases, not key values.

Generated `conn.<32 lowercase hexadecimal UUID characters>` aliases are reserved
for connection storage and never fall back to an environment key. Existing
explicit aliases such as `conn.openai` keep their legacy resolution. If an older
manual binding uses the exact managed UUID form, migrate it to another alias
before deployment.

| Backend | Configuration |
| --- | --- |
| `vault` | Existing HTTPS `LLM_VAULT_*` settings; KV v2 namespace under `LLM_CONNECTION_SECRET_PREFIX` |
| `aws` | AWS credential chain, optional `LLM_AWS_REGION`, Secrets Manager namespace |
| `gcp` | Application Default Credentials, `LLM_GCP_PROJECT`, Secret Manager namespace |
| `file` | Encrypted development-only vault; rejected when `DEBUG=false` |

Install the relevant extras for cloud backends, for example
`uv sync --frozen --extra aws --extra gcp`. Give the application identity only
the read/write/delete permissions needed within the dedicated connection-secret
namespace. Provider keys and PKCE verifiers are separate records. Keep legacy
read-only runtime bindings and their IAM policies separate from writable BYOK
storage. Vendor secret managers provide encryption at rest; configure their
access, audit, and encryption policies explicitly.

For local development, use `config.settings.dev` or `dev_postgres` and generate
an independent encryption key:

```sh
uv run --frozen python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'
```

Store that private output in protected local configuration, never in Git or
published terminal output:

```dotenv
LLM_CONNECTION_SECRET_BACKEND=file
LLM_CONNECTION_SECRET_DIRECTORY=.secrets/llm-connections
LLM_CONNECTION_ENCRYPTION_KEYS=["YOUR_GENERATED_FERNET_KEY"]
```

The first encryption key is used for writes; retained older keys allow existing
files to be read during rotation. Keep encryption keys separate from vault
files and their backups. On POSIX, the vault enforces private directories/files
and refuses symlink traversal. Do not use this development backend for public
production or assume POSIX file permissions establish Windows ACLs.

Before removing an old encryption key, rewrite each retained secret through the
store using the new first key and verify it can be read. Reads do not re-encrypt
old ciphertext automatically.

### Account authorization

OpenRouter's documented PKCE account-key authorization and Hugging Face's public
OAuth PKCE flow are implemented. Both keep credentials on the backend; they are
not a generic OAuth adapter for every provider. Configure exact callback URLs:

```dotenv
LLM_OPENROUTER_CALLBACK_URL=https://app.example.com/console/api/provider-connections/oauth/openrouter/callback/
LLM_HUGGINGFACE_CLIENT_ID=YOUR_REGISTERED_PUBLIC_CLIENT_ID
LLM_HUGGINGFACE_CALLBACK_URL=https://app.example.com/console/api/provider-connections/oauth/huggingface/callback/
```

The host must be allowed by Django. Production requires HTTPS; localhost HTTP is
permitted only in development. Use server-side Django sessions. State is
short-lived, single-use, and bound to the initiating user/session; the PKCE
verifier stays in the secret store. Register a public Hugging Face OAuth
application with the exact redirect URI and the `inference-api` permission.
Hugging Face access-token expiry is stored as metadata and enforced on the
server. Use **Authorize again** when needed; no undocumented refresh-token
behavior is assumed. Reauthorization updates the same owned connection so its
runtime identity remains stable. The UI exposes account authorization only when
the backend reports it available. Other registry entries offer BYOK; their
buttons do not simulate an unimplemented account login.

Schedule cleanup of expired/abandoned authorization attempts. Inspect a dry run,
then enable application of a bounded batch:

```sh
uv run --frozen python manage.py cleanup_provider_oauth --limit 100
uv run --frozen python manage.py cleanup_provider_oauth --limit 100 --apply
```

For example, run the applied command every five minutes in the deployment's
scheduler. Failed secret deletions remain eligible for retry. Outstanding
verifiers per owner are capped, and recent callback attempts retain a short
race-protection window. This cleanup concerns authorization verifiers, not
active provider credentials or workflow retention.

### Interrupted management operations

A web-process crash during key rotation/revocation can leave a busy operation
with its runtime disabled. Age alone does not prove that an old secret writer
has stopped. Stop or replace the owning web writers before operator recovery.
Inspect the bounded dry run from a trusted administrative host:

```sh
read -r -p 'Connection UUID: ' CONNECTION_ID
read -r -p 'Existing active staff username: ' RECOVERY_OPERATOR
uv run --frozen python manage.py recover_provider_connection \
  --connection-id "$CONNECTION_ID" --operator "$RECOVERY_OPERATOR"
```

After quiescing the old writers, supply the exact operation UUID from that report:

```sh
read -r -p 'Exact stopped operation UUID from the report: ' CONNECTION_OPERATION_ID
uv run --frozen python manage.py recover_provider_connection \
  --connection-id "$CONNECTION_ID" --operator "$RECOVERY_OPERATOR" \
  --operation-id "$CONNECTION_OPERATION_ID" --confirm-process-stopped --apply
```

Recovery refuses recent operations, fences stale completions, clears prior
verification, and keeps execution disabled. It does not declare a key write
successful. Inspect/replace the key or authorize again and explicitly re-test.
`--delete-key` also removes the stored copy when that is the intended recovery.
The command does not revoke the original upstream key.

## Owner workflow

1. Open **Model connections** and choose a provider.
2. Enter a name and key, or use the configured OpenRouter/Hugging Face account flow.
3. Choose/enter an actual model ID and run **Test connection**. This makes a
   small real request and can incur the provider's charge.
4. Optionally request tool and JSON-schema probes. The harmless test tool is
   validated but never executed. Passing basic chat does not enable tools/JSON.
5. Refresh the model catalog and select the connection's runtime in an agent.
6. Rotate a key when needed; re-test before using the replacement. Revocation
   disables subsequent execution and removes the stored credential.

A connection stays disabled until a model passes a probe. Verified models share
conservative runtime capabilities: the intersection of their checks. Use separate
connections for models with different execution requirements. Revoking a key
cannot recall a request already sent to a provider.

**Revoke connection** removes the platform's stored copy and disables its
runtime. Revoke the original upstream API key separately in the provider account
when needed; deleting a local copy does not invalidate that key elsewhere.

Catalog rows show model ID, context, input/output USD per million tokens, tools,
vision, metadata source, and retrieval time when reported. Missing values are
unknown, not zero/free/unsupported. OpenRouter per-token rates are normalized to
per-million rates. Displayed rates are advisory and do not rewrite immutable
`LLMRate` or subscription prices. Vision metadata describes the model; it does
not add new image-input contracts to the workflow API.

Some endpoints do not expose an OpenAI-style `/models` list or omit metadata.
Enter a model ID and test it directly in that case. A discovery failure does not
justify fabricating model names, prices, capabilities, or key validity.

## Explicit fallback

Choose up to two enabled, compatible owner-owned runtime/model pairs in priority
order. Saving a route requires explicit consent to send input to these providers.
All destinations remain subject to the operator allowlist and live revocation.

New runs freeze the selected route and destination configuration. Editing a route
does not redirect an existing run to a new destination; removing permission can
still block a frozen destination. Routes are flat: a target's own configured
fallback route is not traversed. Nested frozen routes and self-reference are
rejected.

Failover applies to metered workflow calls after bounded transport retries for
connection/timeouts, ordinary rate limits, and transient server errors. It does
not bypass invalid credentials, provider balance failures, application quotas,
validation failures, or capability checks. It never restarts a stream after the
first chunk or a conversation containing prior tool calls/results. Direct
unmetered `LLMService` calls retain their original behavior.

Each physical attempt is recorded against the actual runtime/model and rate
version. Failed attempts with unknown usage retain their reservations. A backup
model needs remaining budget; fallback is not a free retry or a duplicate-tool
delivery guarantee. Inspect `llm-calls` and run events for destinations and costs.

## API

Token routes start at `/api/v1/provider-connections/`; console routes start at
`/console/api/provider-connections/` and require a session plus CSRF for writes.
The existing staff-managed `/runtimes/` API is retained.

| Method / suffix | Purpose |
| --- | --- |
| `GET providers/` | Safe provider definitions and operator configuration status |
| `GET`, `POST` collection | List owned connections / create BYOK metadata and secret |
| `GET`, `PATCH {id}/` | Read/update name, enabled state, explicit fallback route |
| `POST {id}/test/` | Probe the supplied model and requested capabilities |
| `POST {id}/sync-models/` | Refresh bounded model metadata |
| `POST {id}/rotate-key/` | Replace a write-only credential and require re-test |
| `POST {id}/revoke/` | Disable and remove the stored secret |
| `POST oauth/openrouter/start/` | Start a session-bound account authorization |
| `POST oauth/huggingface/start/` | Start public-client PKCE with the configured client ID |

Callback processing is a fixed console route. Foreign connection IDs are not
accessible, including through action routes. Management requests have bounded
JSON bodies and diagnostic requests are throttled. Errors expose controlled
codes and messages, never raw upstream bodies or keys. Secret-bearing responses
are not cached; catalog output contains no credential fields.

## Verification and deployment

Run the provider tests plus existing runtime/secret/usage/recovery tests, frontend
tests, browser checks, migrations, Ruff, Pyright, and the wheel smoke test. Tests
cover malformed/echoed provider responses, ownership, CSRF, OAuth replay, key
rotation/revocation, endpoint policy, fallback usage, and partial streams.

Automated mocks verify the contract, not acceptance by every live account. Before
using customer data, perform a controlled real-provider check with approved
credentials, exact model/version, JSON/tool probes, measured cost, and the chosen
fallback data-processing policy. No production key or account is provisioned by
installing the code.
