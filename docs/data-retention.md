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
- active LLM reservations with unresolved usage;
- external operations whose outcome is not accepted.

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
