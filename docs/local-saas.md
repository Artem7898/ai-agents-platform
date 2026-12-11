# Local SaaS onboarding and trial

English · [Русский](local-saas-ru.md)

[Plan audit](audits/local-commercial-plan-2026-12-10.md)

This is an opt-in, local rehearsal of team onboarding, access control and a
limited fourteen-day trial. It uses PostgreSQL, the existing web application and
worker, and an encrypted local notification outbox. It creates no merchant
account, checkout, mail delivery or hosting resources. The local verification
marker means that a test token was consumed; it does not prove mailbox ownership.

## Enable a separate local environment

Install the locked dependencies, build the console and start PostgreSQL using
the [local setup](https://github.com/Artem7898/ai-agents-platform/blob/main/README.md#local-setup). Apply the migrations before starting
the updated web process and worker:

```sh
uv run --frozen python manage.py migrate
npm --prefix frontend run build
```

Set these values in the private local `.env` used by both processes:

```dotenv
DJANGO_SETTINGS_MODULE=config.settings.dev_postgres
LOCAL_SAAS_ENABLED=true
```

Generate a dedicated notification-encryption key and copy the printed assignment
into that same `.env`. Do not use the Django `SECRET_KEY` as an encryption key.

```sh
uv run --frozen python - <<'PY'
import json
from cryptography.fernet import Fernet
print("LOCAL_ACCOUNT_OUTBOX_KEYS=" + json.dumps([Fernet.generate_key().decode()]))
PY
```

Keep this key outside Git and retain it while notifications must remain
readable. The first configured key encrypts new messages; additional keys allow
reading older ones during local rotation. There is no public inbox endpoint.
Missing or invalid keys prevent account creation instead of falling back to
plaintext. `DEBUG` and `LOCAL_SAAS_ENABLED` must both be true for account mutations.

## Exercise the account flow

1. Open `/console/`, choose local registration and submit a fictional identity
   and workspace name. The API returns an accepted response without a token or
   secret link. The new account cannot execute workflows yet.
2. From a trusted shell, list local notification metadata:

   ```sh
   uv run --frozen python manage.py local_account_outbox --list
   ```

3. Select the desired message UUID and inspect it in that trusted shell:

   ```sh
   read -r -p "Local message UUID: " LOCAL_MESSAGE_ID
   uv run --frozen python manage.py local_account_outbox --message "$LOCAL_MESSAGE_ID"
   ```

4. Consume the one-use verification token using the console verification form,
   then sign in. Start the trial explicitly from the workspace screen.
5. Use the same local outbox flow to exercise password reset and invitations.
   An invitation must be accepted by the authenticated, locally verified account
   whose normalized email matches the invitation. Workspace membership does not
   grant an unrelated triage review assignment.

For an existing owner, workspace creation is explicit. Local verification can be
requested while signed in using the onboarding screen before starting a trial.
Existing users and runs are not automatically enrolled by migrations. The
ordinary login/password/profile endpoints remain available as before.

In Django Admin, clearing a user's **Active** flag revokes outstanding local
verification and password-reset tokens. To cancel a pending signup, use
**Disable selected users and revoke local account tokens** in the Users list.
Pending signups already have **Active** cleared.

After upgrading, an inactive account registered before the migration may
still need verification. Review the account before enabling it in Django
Admin, then have the user sign in and request a fresh verification token.
Existing inactive records do not distinguish pending signups from revoked accounts.

## Workspace authorization

Each workspace has one immutable user as its resource and billing anchor.
Resources retain their existing owner foreign keys. The authenticated actor
remains the actual person making the request.

| Role | Allowed operations |
| --- | --- |
| Owner | Definitions, execution, member management, provider credentials, finance and workspace closure/export |
| Admin | Definitions, execution and ordinary member management; no provider-key writes or finance access |
| Operator | Assigned triage review and allowed history; no arbitrary workflow execution or secret access |
| Billing | Workspace financial views and existing financial management operations |

The console uses `X-Workspace-ID` for selected context. The server checks active
membership, action and object ownership. Removing the header does not remove an
owner's managed enrollment. Workspace administration never grants `is_staff`.
Only the workspace owner can grant, change or revoke the billing role, including
through invitations. In a selected workspace, platform staff use the selected
membership's finance permissions. Payment attestation, usage reconciliation and
quota, rate and plan changes require an active staff account operating without a
workspace context.

New managed runs retain immutable workspace scope and command-actor evidence.
The worker checks live membership again before execution. Runs present at an
existing owner's explicit enrollment are recorded as a concrete grandfathered
set; a missing scope on a new managed run is rejected. Frozen run snapshots,
historical billing owners and previous paid periods are not rewritten.

The owner can permanently close a workspace. Closing retains history, financial
records, delivery deduplication and settlement evidence, and blocks new work.
The bounded JSON export contains explicitly selected metadata, not prompts,
inputs, outputs, credentials or a complete personal-data export. Its response
describes its scope and truncation. Suspension and permanent closure are
different operations; a closed workspace cannot be reopened.

## Trial policy

One grant can be created per workspace after local verification and an explicit
start action. Its server UTC interval is exactly `14 × 24 hours`; repeat start
requests return the existing grant. The policy and dates are frozen at creation.

| Setting | Default |
| --- | ---: |
| `TRIAL_RUN_LIMIT` | 200 accepted runs |
| `TRIAL_CALL_LIMIT` | 1,000 physical LLM attempts |
| `TRIAL_TOKEN_LIMIT` | 200,000 tokens |
| `TRIAL_MEMBER_LIMIT` | 3 active members |
| `TRIAL_WORKFLOW_LIMIT` | 1 workflow definition |
| `TRIAL_CONCURRENT_COMMAND_LIMIT` | 1 executing command |
| `TRIAL_PLATFORM_COST_LIMIT_MINOR` | 500 USD minor units |

These are local policy defaults, not a published commercial price. Requests,
tokens and platform-funded cost have separate persistent reservations. Retries,
repair calls and fallback attempts count separately. Unknown usage retains its
hold until reconciliation. Platform-funded cloud attempts require an explicit
known USD rate; unknown cost is not treated as zero. BYOK upstream cost belongs
to the customer's provider account, while platform request/token limits and the
deadline still apply. Local Ollama attempts remain counted.
Trial status exposes platform spend, cost reservations and the cost limit only
to roles with billing read access. Other members can still see operational
trial status and usage counts.

The workflow-definition limit applies to creation. Explicit enrollment does not
delete an existing owner's definitions or retroactively disable their historic
runs; an owner already above that limit cannot create another definition.

Admission applies even when `BILLING_ENABLED=false`, including workflows with
tools and no LLM calls. Deadline and live actor checks occur again before
dispatch. A policy refusal pauses the same run as `waiting_access`, retaining
its checkpoint and operation identifiers. After access is restored, use the
explicit resume action for that run. Do not create a replacement run to recover
the original operation. A waiting human decision does not occupy a worker slot.

Usage settlement for an already dispatched attempt stays with its original
grant after expiry or a later transition to an existing paid period. Settlement
and reconciliation do not require starting a new trial. Trial creates no invoice,
fake payment receipt or `paid_at` value. Existing paid access requires the
existing ledger's payment evidence; test-mode evidence remains a local contract.

Standalone managed provider probes/catalog refreshes are blocked until their
physical requests can be metered. Existing legacy provider APIs keep their
contract. Removing a credential remains an owner-only cleanup action.

Managed external operations must originate from an authorized workflow command.
Their separate worker rechecks that command's actor and current entitlement
before a new send. The specialized external-operation review screens remain
owner-only; selecting a shared workspace does not delegate them. Manual creation
of managed external operations is blocked without workflow-origin authority.
After access is restored, an authorized owner may request review/retry of an
existing intent, subject to its original actor remaining authorized and all
existing fresh-evidence/idempotency checks. Owner review cannot silently replace
a revoked origin actor. Receipt lookup, reconciliation and settlement of an
already sent operation remain available after access expires.

## HTTP routes

All routes below are under `/console/api/`; session commands require CSRF.

| Route | Purpose |
| --- | --- |
| `accounts/register/`, `accounts/verify/` | Local identity registration and one-use verification |
| `accounts/verification/request/` | Signed-in existing account's local verification request |
| `accounts/reset/request/`, `accounts/reset/confirm/` | Local password reset; no public token echo |
| `accounts/invitations/`, `accounts/invitations/accept/` | Role-restricted invitation metadata/create and matched-account acceptance |
| `workspaces/`, `workspaces/{id}/` | Membership-scoped workspace list/create/read/update |
| `workspaces/{id}/members/` | Authorized member metadata |
| `workspaces/{id}/members/{member_id}/` | Role change or revocation |
| `workspaces/{id}/close/`, `workspaces/{id}/export/` | Owner closure and bounded metadata export |
| `trial/`, `trial/start/` | Current entitlement and explicit one-time start |
| `trial/runs/{run_id}/resume/` | Continue a held run after restored access |

This local mode is not public SaaS acceptance. Built-in MFA, full-console Spanish
localization, full personal-data export and real-service acceptance remain
separate work. Public registration must remain disabled until those release
requirements have been addressed.
