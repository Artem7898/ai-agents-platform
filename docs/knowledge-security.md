# Isolated knowledge-base search

English · [Русский](knowledge-security-ru.md)

`search_knowledge_base` uses the server-side profile of the run owner. The model
receives only the `query` and `limit` arguments. The server supplies the address,
key, and owner ID. The legacy `KNOWLEDGE_BASE_SEARCH_URL` alone cannot enable
search, since an unscoped shared search offers no verifiable document boundary.

This `.env` profile uses Django owner ID `17`.

```dotenv
KNOWLEDGE_BASE_PROFILES={"17":{"endpoint":"https://search.example.org/v1/search","secret_ref":"knowledge-customer17-read","authorization_contract":"owner_only_v1","max_response_bytes":262144,"max_fragments":20,"timeout_seconds":15}}
```

`secret_ref` is an operator-managed alias in an existing secret manager (Vault,
AWS, or GCP) or in local `LLM_RUNTIME_SECRETS`. Give search a separate read-only
key scoped to the right index and customer. Reserve write-enabled helpdesk and
CRM keys for their own integrations. Keep the search key out of model inputs
and workflow arguments. [Secret manager instructions](secret-manager.md)

The contract covers **one owner**. The search provider must apply document
permissions before it returns fragments. Enable a profile only when the
provider can enforce that requirement. The owner ID in the JSON response alone
cannot establish that the external index correctly applies permissions or
implements group ACLs.

The tool sends this request.

```json
{"contract_version":1,"owner_id":17,"q":"Как изменить адрес?","limit":5}
```

The endpoint must respond with HTTP 200, `Content-Type: application/json`, and
an uncompressed body.

```json
{
  "contract_version": 1,
  "owner_id": 17,
  "documents": [{
    "document_id": "helpdesk-guide",
    "version": "sha256:immutable-source-revision",
    "owner_id": 17,
    "title": "Изменение адреса",
    "text": "Недоверенный фрагмент документа."
  }]
}
```

The tool rejects responses containing another owner's data, duplicate
document-version pairs, extra fields, too many fragments, or too many bytes. It
checks the byte limit during streaming before it parses JSON. It skips redirects
and ignores system HTTP proxy settings. HTTPS is required except for explicitly
local services.

Before dispatch, the server checks the current owner, the account's active
status, the assigned agent's current permissions, and the frozen workflow node.
The same checks apply to tools proposed by the model and explicit graph steps.
Edits to the current workflow prompt or structure leave the frozen run intact.
Revoking the agent's tool permission also applies to an existing run.

These server settings support emergency suspension.

```dotenv
TOOL_DISABLED_OWNER_IDS=[17]
TOOL_DISABLED_IDS=["09aff591-586b-55c8-9991-712cfd69e520"]
```

The first list disables all tools for an owner. The second disables specific
tool UUIDs globally. Use the UUID from the registry.

```sh
uv run --frozen python manage.py shell -c 'from src.agents.tool_registry import ToolRegistry; print([(s.name, str(s.id)) for s in ToolRegistry.get_specs()])'
```

Restart web and worker after changing the environment variables. For immediate
revocation, deactivate the Django user or remove the tool ID from the agent.
The server checks database state immediately before dispatch. Deactivating the
user also blocks console sign-in.

Search uses no cache of its own. The server rechecks permissions and profile
after the network wait, before sending any fragments to the LLM or checkpoint.
Completed outputs and snapshots of older runs follow separate access and
retention rules. Deleting an external index document leaves those copies in
place. Previously saved data needs a deletion and retention process and an
API access check.

`tests/integration/test_knowledge_security.py` checks that revoking permissions
prevents all requests, responses exclude other owners' fragments, revocation
during a request takes effect, streaming enforces its limit, the endpoint
follows the contract, redirects are skipped, frozen structures remain
compatible, and tool spans omit exception messages.
