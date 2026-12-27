# Data minimization, diagnostics and scoped retention

English · [Русский](data-retention-ru.md)

The content and metadata lifecycles serve different purposes. Inputs, checkpoints,
frozen prompts and owner-authorized run events contain content needed to resume a
workflow. Production diagnostic logs must not copy that content. A receipt or a
unique operation key must outlive removal of the content when deleting it could
permit a duplicate external write.

## Minimize before inference

New V2 triage inputs use `src.core.privacy.minimize_ticket_input`: only `ticket_id`,
`subject` and `text` are retained; text is bounded and email/phone patterns are
masked before the run is created. The stable ticket ID is unchanged. V1 runs and
their frozen versions keep their original execution contract.

This is a limited baseline. Regex masking does not detect all personal data,
names, free-form addresses, secrets or customer-specific identifiers. Other
workflow inputs are not automatically rewritten. Before admitting customer data,
agree the allowed fields, model provider/location, retention periods and whether
a task needs additional redaction or should remain manual. A classification
rationale and a chosen helpdesk's response can also contain personal data.

## Content-free diagnostic channel

Both web and worker use one logging configuration. Structured logs accept
registered event codes, opaque run/workflow/operation/message/decision IDs,
trace/span IDs, known state codes and bounded numeric counters. Unknown fields,
headers, exception messages, stack traces, local variables and arbitrary event
text are omitted. Standard Python/vendor logging uses a metadata formatter that
does not format the untrusted message or its interpolation arguments.

LLM/tool spans disable automatic exception events; the LLM span retains an error
status without a description. The application does not intentionally record
prompts, model responses or tool arguments as trace attributes. Production tracing
remains disabled by default. Enabling a collector or HTTP auto-instrumentation
requires a separate review of its headers, query-string and body capture settings;
this code cannot configure independently installed agents or external collectors.

Owner-authorized event APIs are application content views, not sanitized
operational exports. For a diagnostic bundle, use the dedicated metadata command:

```sh
uv run --frozen python manage.py export_run_diagnostics \
  --run-id ACTUAL_RUN_UUID --event-limit 100 --output diagnostics.json
```

Replace `ACTUAL_RUN_UUID` with an existing UUID. The command is a privileged
management action on the database host. It includes IDs, state, event type,
sequence and timestamps; it does not include payloads, contexts, prompt snapshots,
workflow names or ticket IDs. It creates a new file with mode `0600` and refuses
to overwrite a file or follow an existing file symlink. It is not a public API.

## Explicit terminal-run content retention

Retention is disabled until an operator runs the command with a chosen policy.
`--retention-days` is mandatory. Start with a dry run, scoped to one owner if
needed:

```sh
uv run --frozen python manage.py retain_run_content \
  --retention-days 30 --owner-id 123 --limit 100
```

Review the returned run IDs and policy with the data owner. Applying the same
policy requires an explicit flag and an existing active staff operator:

```sh
uv run --frozen python manage.py retain_run_content \
  --retention-days 30 --owner-id 123 --limit 100 --apply --operator artem
```

The example period is not a customer policy. Replace owner ID and operator with
real values; do not create administrator privileges solely to bypass a review.
Each call examines at most 1,000 candidates and locks/rechecks each run before
changing content. A transaction clears the run's input/output, legacy events,
checkpoint and frozen definition/agent/runtime/schema snapshots; event payloads
and context snapshots; and terminal command payloads/errors. It records a minimal
append-only `ContentErasure` tombstone with actor, time, cutoff and scope.

The command excludes:

- pending, running or waiting-human runs;
- any run with an execution token or lease, even an expired one;
- pending/processing outbox commands;
- active LLM token or trial cost reservations, including a missing price breakdown after a token total was reconciled,
- external operations whose outcome is not accepted.

With `--owner-id`, the workflow must belong to that owner and the run's frozen
billing owner must match or be absent on a legacy run. Without `--owner-id`,
the command considers terminal runs across all owners.

A protected oldest run cannot hide later eligible candidates. Concurrent commands
create one tombstone and either erase the whole selected run content or roll back.
An old paused run retains its input and checkpoint for recovery.

It preserves IDs, command deduplication keys, event types/sequences/timestamps,
financial counters and immutable receipt/operation ledgers. Applying retention
again does not delete these protections. Existing create-command idempotency keys
remain occupied after content is removed. The generic create command cannot
compare a supplied payload with erased content, so a replay fails closed rather
than creating a replacement run under that key. It does not reconstruct the
original command response from deleted data.

## Pilot retention schedule

Agree the pilot end date, the applicable deadline within each range and the
data owner before admitting real data. Track separate closeout for copies
outside the application. Keep billing and contracts outside the pilot dataset.

| Data | Approved retention window | Handling at the deadline |
| --- | --- | --- |
| Real customer tickets | Pilot plus 30 days | Delete or anonymize local content and applicable helpdesk, export and search copies. |
| Prompts and model responses | 30–90 days | Delete after error review, within the approved window. |
| Operator ratings and corrections | Pilot plus 90 days | Keep a pseudonymized reporting copy with bounded fields. Remove free-text notes and direct identifiers from the reporting copy. |
| Technical logs without personal data | 90 days to 1 year | Rotate in the host and collector. Verify that payloads and personal data are excluded before classifying logs in this row. |
| Security and audit logs | 6–12 months | Restrict access and enforce expiration in the audit store. |
| Backups | 30–90 days | Configure automatic expiration and verify it, including recovery and erasure replay. |
| Billing and contracts | Up to 5 years | Store separately from pilot content under the applicable accounting and contract policy. |

The local run command uses the run's last update and removes its ticket, prompt,
response, checkpoint and review content together. Schedule it for the approved
pilot cohort after the agreed date. Export an approved, separately dated
pseudonymized report before cleanup if ratings or corrections need to remain
available longer. The application does not infer the end date of a pilot or
expire external repositories, collectors or backup stores. If a workflow would
put customer content into an immutable receipt or operation payload, resolve
that retention conflict before using the workflow with real data.

## Local account messages

`retain_account_notifications` previews tokens expired or consumed before
the cutoff, and their encrypted notifications. It defaults to a 7-day window
and batches of 100. An explicit `--retention-days` selects 1–365 days. A dry
run reports counts. Applying removes the selected notifications and their
one-use tokens together, with live tokens left in place.

```sh
uv run --frozen python manage.py retain_account_notifications --retention-days 7 --limit 100
uv run --frozen python manage.py retain_account_notifications \
  --retention-days 7 --limit 100 --apply --operator EXISTING_STAFF_USERNAME
```

## Requested account deletion

A signed-in account can open **Settings → Security → Account deletion** to
request deletion and save the displayed request ID. The console calls
`POST /console/api/accounts/deletion-request/`. API clients send a session CSRF token,
`confirm: true` and the current account `password` as JSON through the
authenticated HTTPS client. Never put the password in command arguments,
tickets or logs. The endpoint returns HTTP `202` and an opaque `request_id`.
It suspends the account, revokes app access and signs out the session. A
duplicate accepted request for that account has the same identity. The account
cannot be reactivated through the normal administrator flow after this request.

Use the returned UUID from the authorized deletion ticket. Preview first.
Applying requires active staff with `accounts.process_account_deletion`.
The database host and configured local vault must be within the approved scope.

```sh
uv run --frozen python manage.py process_account_deletion --request-id REQUEST_UUID
uv run --frozen python manage.py process_account_deletion \
  --request-id REQUEST_UUID --limit 100 --apply --operator EXISTING_STAFF_USERNAME
```

The command removes the local identity, profile identifiers, notifications
and associated tokens. It leaves an inactive pseudonymous account ID for
protected foreign keys, and closes the workspace the account owns. It cancels
idle owned runs in bounded batches and clears settled run content with the same
checks as scheduled retention. The worker drains cancelled commands through its
terminal branch without dispatch and keeps their deduplication keys. Active
leases, uncertain external operations, pending usage reservations and credential
mutations remain blocked for recovery. Run the command again after resolving a
blocker or draining commands. Each successful pass preserves prior progress.

After local work settles, the command clears agent prompts and workflow
definitions, disables owned runtimes and helpdesk sources, and removes
connection credentials from the configured local file store when safe. It
preserves billing, usage, audit, receipts and external-operation records needed
for closeout and duplicate prevention. Provider authorizations, remote secret
stores, legacy aliases, exports, external indexes, telemetry and backups
require separately verified action. `local_completed` covers this command's
local scope only. Follow the returned `external_actions` and the approved
deployment deletion process for the remaining scope.

## Scope and deletion inventory

The tombstone says `run_content_only`. It is **not** proof of complete erasure.
The following require a separate policy and connector-specific implementation:

| System | Required treatment before customer-data admission |
| --- | --- |
| Provider/triage receipts and immutable operation payloads | Minimize at creation; separate content from deduplication identity before adding real customer payloads. This command does not rewrite immutable ledgers. |
| Helpdesk and document/search service | Define API deletion and index/cache invalidation; retain revocation and identity rules. |
| Existing exported evidence and downloaded diagnostics | Inventory copies, restrict access and delete on the agreed schedule. Historical test evidence is not silently rewritten. |
| Redis and external telemetry | Set TTLs and suppression rules; verify an artificial content marker never reaches operational telemetry. |
| Backups | Encrypt and rotate by the agreed period. Restore into isolation and reapply erasure tombstones before exposing data or enabling workers. |

Commercial V2 receipts use an opaque run reference and omit free-text content.
Demo triage receipts can retain the ticket ID, model reason and operator note.
Local helpdesk receipts retain source event and ticket IDs, and external-operation
decision records retain the reviewer's free-text reason. Use opaque IDs and
exclude personal data from retained fields before connecting real data.

An erasure record can be used to identify rows to erase after restoring an older
backup, but records written after that backup need their own protected recovery
channel. This change does not provide such a replicated erasure journal or claim
that restoring a backup automatically reapplies later deletions.

## Required production evidence

Maintain an approved data-flow map: ingress → PostgreSQL/checkpoints → LLM → search
→ helpdesk → telemetry → exports/backups. Verify storage/backup encryption, key
access, admin MFA and deletion/recovery drills on the actual hosting environment.
Run the process with an artificial marker in the ticket and induced exceptions;
inspect the actual collector and exported diagnostics. Tests cover the application
channel and real in-memory span export, not a customer's external observability
stack. A real provider and independent receiving mailbox remain a separate pilot.
