# Local helpdesk contract

English · [Русский](local-helpdesk-contract-ru.md)

This contract defines a portable local sandbox. It provides no Zendesk, Freshdesk, or other provider API and verifies no real helpdesk delivery. A real connector is deferred to the next phase at the user's direction.

An administrator configures the source on a trusted server with an owner, immutable source name, workflow, and secret reference. The incoming event cannot choose a workflow, provider, URL, owner, or tool. In this version, an existing account owner represents the isolated customer scope. There is no separate hierarchy of legal organizations.

## Setup

Apply migrations and set `HELPDESK_LOCAL_ENABLED=true`. Create a random secret in `LLM_RUNTIME_SECRETS` or bind its alias through the existing [Secret Manager](secret-manager.md). Keep real values out of Git, command-line arguments, and chat. Use distinct values for the inbound signing key and the test sink write token.

Before enabling the source, bring all web and worker processes to the same version. Older workers lack the new source restrictions. The [upgrade audit](audits/security-roadmap-2026-12-09.md) describes the sequence for stopping processes, migrating, and reconciling.

First create an observation workflow. This example only waits for an operator and calls no model or tool:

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

Use the returned UUID and the configured alias:

```sh
uv run --frozen python manage.py local_helpdesk_source create \
  --owner artem --name sandbox --workflow WORKFLOW_UUID \
  --secret-name helpdesk-local --mode observe --enable
```

The command prints the source UUID and endpoint. `observe` mode allows only scoped search. Source configuration rejects workflows and agents with write tools. To classify a ticket, add an LLM node with a versioned schema and an agent without write tools, then add a human approval node. The model result remains a recommendation.

For separately confirmed local writes, create a new source with `--mode confirmed --enable --enable-writes` and a [triage V2](triage-v2-evaluation.md) workflow. The allowed tools are scoped search tools and `save_ticket_classification[_v2]`. The write tool requires a saved confirmation and checks the frozen workflow, classification, operator input, and current source authorization. Rejection and handoff provide no write permission.

## Event signature

Send `POST /api/integrations/local-helpdesk/SOURCE_UUID/events/` with `Content-Type: application/json`. The body contains only:

```json
{"schema_version":1,"event_id":"delivery-001","ticket_id":"ES-001","ticket_version":1,"subject":"Factura","text":"Me han cobrado dos veces la misma factura."}
```

Compute the signature for the local protocol over the **original bytes** of the body:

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

Replace `SOURCE_UUID` and set the key locally through a protected environment. The key must match the configured server alias. Run this client example only against your own local installation. Keep clocks synchronized. The default maximum signature age is 300 seconds. Changes to the alias are rechecked under lock before writing. A Secret Manager key uses the configured `LLM_SECRET_CACHE_TTL_SECONDS` lifetime. Until the cache refreshes, the previous key may still be accepted. For emergency revocation, disable the source in the database first, then rotate the key and refresh processes and caches before re-enabling it.

## Deduplication and boundaries

- `(source, event_id)` and `(source, ticket_id, ticket_version)` are unique. Each source has a fixed owner.
- Repeating **the same event_id with the same content** returns `200`, the original `run_id`, and the receipt. The first delivery returns `201`.
- Changed content under an existing event_id returns `409`. A different event_id for an already accepted ticket version also returns `409`. Unreserved aliases are rejected. A new version requires a new event_id and receives a separate run.
- The event, run, and outbox command are recorded in one transaction. A lost response does not require a new event_id. Concurrent delivery constraints are tested on PostgreSQL. SQLite behavior is insufficient to verify them.
- The run stores only the allowed minimum fields, with recognized email addresses and phone numbers masked. The receipt includes identifiers and the SHA-256 of the original typed content and omits the ticket text. Pattern-based masking does not provide full data loss prevention.
- An observation run retains its original mode. Enabling source writes later cannot authorize a write for that run.
- `confirmed` permits only the existing local sink. Its unique receipt preserves the first result on replay. A real provider would require its own signature mechanism, account binding, idempotency scope and lifetime, an independent receiving system, and reconciliation of `unknown` outcomes.

To disable writes or the entire source in an emergency:

```sh
uv run --frozen python manage.py local_helpdesk_source disable-writes --owner artem --name sandbox
uv run --frozen python manage.py local_helpdesk_source disable-source --owner artem --name sandbox
```

Authorization is checked before tool execution, including a direct check in triage-save. Revocation cannot cancel a request that has already crossed the network boundary. Incomplete external effects require reconciliation. Recovery cannot authorize a blind replay.
