# LLM invocation accounting and quotas

English · [Русский](llm-usage-ru.md)

Workflow execution records each outbound LLM attempt, including transport retries, in an invocation ledger. The ledger contains identifiers, status, token counters and optional estimated cost. It does not contain prompts, completions, tool arguments, API keys or raw provider error bodies. Standalone `LLMService` calls without a workflow invocation context keep their existing behavior and are not metered.

## Admission and corrections

Usage windows, the applicable rate and `started_at` use the time after the admission locks are obtained. If a window or paid period expires during the wait, the service selects current records again. Existing reservations stay in their original periods. After a pre-dispatch cancellation or failure has released the reservation, a correction claiming token use returns HTTP 409. A dispatched attempt with unknown usage remains eligible for reconciliation.

At the trial run limit the console disables new runs. Operators can still continue existing work subject to current access and other limits. After a lost response, use the same command and key to retrieve the last accepted run.

## Access and inspection

Use `Authorization: Token <key>`, as for the other APIs. Owners can read their invocation records, quota policies and quota windows; staff can inspect all records. Invocation ownership is frozen from the run's billing owner, so editing the workflow owner does not transfer its historical accounting records.

- `GET /api/v1/llm-calls/` lists attempts; `?run_id=RUN_UUID` filters a run.
- `GET /api/v1/llm-calls/INVOCATION_UUID/` inspects one attempt.
- `GET /api/v1/llm-quotas/` lists quota policies.
- `GET /api/v1/llm-quota-windows/` lists window counters.
- `GET /api/v1/llm-rates/` lists visible price versions: rates for owned runtimes and global legacy rates.

List endpoints use limit/offset pagination with a maximum `limit` of 200. A foreign record is not visible to an ordinary owner, including when its identifier is known.

The existing `GET /api/v2/runs/{run_id}/events` stream also carries `llm.reserved`, `llm.dispatched`, `llm.finalized`, `llm.quota_denied` and `llm.reconciled` events. They include invocation identifiers, status and token counters for progress inspection; the owner-scoped ledger API above provides the current accounting record.

`logical_call` identifies a call within a workflow node; `attempt` distinguishes actual provider attempts and retries. A quota rejection is also recorded but is not sent to the provider. An admitted attempt reserves capacity before dispatch, so concurrent workers cannot each spend the same remaining allowance. Request capacity is charged when dispatch is recorded. A retry needs its own admission and consumes another request allowance.

## Quota policies and windows

Quota and rate changes and invocation reconciliation require platform staff
outside a selected workspace. Workspace owners and billing members can
inspect accounting within their workspace.

Staff creates a policy using `POST /api/v1/llm-quotas/` and changes limits or enables/disables it using `PATCH /api/v1/llm-quotas/POLICY_ID/`:

```json
{
  "owner": 42,
  "request_limit": 500,
  "token_limit": 1000000,
  "period_seconds": 86400,
  "enabled": true
}
```

Each owner has at most one policy. A null limit leaves that dimension unlimited. Without a policy, or with its policy disabled, there is no owner quota admission limit and workflow calls are still recorded; the workflow's own execution limits still apply. Ordinary owners cannot change a policy, reconcile an invocation or reset counters. The API does not delete quota policies or windows. A policy's owner and `period_seconds` cannot change after creation.

Windows are fixed intervals anchored to the policy's `created_at`, using UTC timestamps. The default period is 86,400 seconds. These are elapsed-time windows, not calendar days or monthly subscription cycles. Window boundaries are returned as `starts_at` and `ends_at`; old reservations remain associated with their original window when a later window opens.

Request admission is exact for the configured request counter. Token admission uses a conservative input estimate plus the requested output bound. This reservation protects concurrent admission but is **not a guaranteed exact hard cap on the provider's billed tokens or money**: provider tokenization and usage semantics can differ. Reported usage above a reservation is recorded in full and can leave a window over its limit; later admissions are then blocked. Lowering a policy's limits does not erase counters or outstanding reservations.

A run's `max_tokens` also uses the authoritative invocation ledger: reported actual usage plus unresolved token holds, across retries and worker restarts. Admission can reject a call before contacting the provider when the conservative reservation is larger than the run's remaining budget. Checkpoint `usage.total_tokens` contains reported totals; `usage.budget_tokens` also reflects unresolved holds and can therefore be larger. Checkpoints are a progress view; the ledger controls admission and survives checkpoint recovery.

## Unknown usage and reconciliation

Token counters are null when usage is missing. Null means unknown, not zero. A provider failure, timeout, interrupted stream or worker crash may still have reached the provider and incurred cost. Its unresolved token reservation remains held until an operator resolves it; a missing usage response does not silently free that allowance. A definite cancellation before dispatch can release its reservation.

Staff can reconcile an unknown or stale invocation after checking the provider's records:

```sh
curl --fail-with-body http://127.0.0.1:8000/api/v1/llm-calls/INVOCATION_UUID/reconcile/ \
  -H 'Authorization: Token STAFF_TOKEN' \
  -H 'Content-Type: application/json' \
  -d '{"prompt_tokens":120,"completion_tokens":30,"total_tokens":150}'
```

When the operator has established that the request was never sent, use `{"not_sent":true}` instead of token counts. Reconciliation refuses a still-active execution lease and does not overwrite known provider usage. Repeating the same completed reconciliation is idempotent; a conflicting result is rejected. There is no blanket reset endpoint. Keep an external audit record of the evidence used for an operator reconciliation.

The worker checks its lease again after waiting for quota locks. Stream usage counters are cumulative. Empty updates preserve known values, compatible fields fill gaps, and a changed counter starts a fresh snapshot. Never add stream totals together.

A total alone can settle tokens while the trial cost remains reserved. Matching input and output counts from the original attempt can settle that cost without counting tokens twice. Repeating a previously reconciled total is safe even after details arrive. Conflicting evidence or a cumulative token total beyond the signed 64-bit limit returns HTTP 409 during reconciliation. Inspect the ledger before resubmitting. Both token and cost holds block [cleanup and account deletion](data-retention.md).

## Optional price estimates

Staff can create an immutable rate version with `POST /api/v1/llm-rates/`. A rate applies to a runtime and model; a null runtime is the global legacy configuration. Prices are Decimal values per million input and output tokens with an effective timestamp and currency. A later price requires a new version rather than editing history. For example:

```json
{
  "runtime": "RUNTIME_UUID",
  "model_name": "gpt-4o-mini",
  "version": "2026-11-01",
  "effective_from": "2026-11-01T00:00:00Z",
  "currency": "USD",
  "input_per_million": "0.15",
  "output_per_million": "0.60"
}
```

These sample prices only illustrate the format; configure the provider's actual applicable tariff.

Admission selects the applicable rate version and freezes it for that invocation. With no applicable rate, estimated cost is null; the model is not assumed to be free. Missing input or output counts leave cost unknown. A total-only token count cannot establish an input/output price split. These values are usage-based estimates, not a wallet balance, invoice or payment charge. Provider-specific cached-token, reasoning-token, batch and other pricing rules need separate billing support.

[Subscriptions and metered overage](subscriptions-billing.md) provide a separate retail billing layer. When enabled, admission also requires a paid calendar period and reserves against its included allowance and consented overage cap. Each invocation exposes its original `billing_period`; settlement and reconciliation preserve that association after renewal. Missing usage retains its hold and prevents closing the period into an overage invoice. Technical quota windows and `LLMRate` estimates continue to retain their existing meaning.

## Scope and operations

Apply Django migrations before starting web and worker processes. Use the same database and release for all workers; PostgreSQL row locks serialize quota admissions. Token and request policies are independent of a workflow's existing execution limits.

Accounting, admission quotas and optional price estimates also cover [tool-call repairs](schema-first-tools.md) and [structured workflow results](structured-results.md). [Secret Manager adapters](secret-manager.md) support external key resolution; the [GGUF pilot](cloud-gguf.md) prepares a separately hosted inference server. [Subscription billing](subscriptions-billing.md) records paid periods and bounded retail overage; payment-provider collection, hosted GPU provisioning and synchronization with actual provider charges remain separate work. Configure retention and export of invocation records separately before relying on them for long-term financial reporting.

## Recovery after worker loss

Start on an isolated PostgreSQL database with synthetic attempts. Inspect the invocation ledger and the original quota, billing and trial counters. This command reads one page and makes no changes by default.

```sh
python manage.py reconcile_llm_reservations --dry-run --limit 100
```

Match `would_release` and `would_mark_unknown` to the ledger. Apply a small batch only after review. The command scans the database globally. It takes fresh locks and rechecks each attempt, so a dry run does not freeze the candidates.

```sh
python manage.py reconcile_llm_reservations --apply --limit 10
```

The modes are mutually exclusive. To continue, supply the returned `next_cursor` as `--cursor` until it is null. Pages advance by start time and ID even when the earliest rows are active. Omit the cursor to restart from the beginning. Read `scanned`, `released`, `marked_unknown`, `skipped_active`, `skipped_unverifiable`, `skipped_changed` and `errors` in the JSON summary. Compare counters again. A failed row rolls back independently, emits `llm_reservation_recovery_failed` with the invocation ID and makes the command exit nonzero after the page. Check the cause before another pass.

- With proven loss of ownership and no dispatch or provider evidence, recovery releases the original call, token and applicable trial cost holds. The invocation becomes `cancelled` with `usage_status=reconciled`, `reconciled_not_sent` and one `llm.reconciled` event with `source=auto`.
- With dispatch recorded, recovery keeps the request charge, token reservation, applicable trial cost hold and dispatch time. One `llm.recovery_unknown` event records the intermediate `unknown` state. No request is replayed. A late response must carry the original attempt token. Otherwise check the provider records and use [staff reconciliation](#unknown-usage-and-reconciliation). A total alone may settle tokens while leaving trial cost held until compatible input and output counts arrive.
- Live leases, missing attempt tokens, contradictory evidence and completed or already reviewed records receive no automatic settlement. Age alone never proves non-delivery. Recovery never closes billing periods or erases data. Run those processes separately once their blockers are resolved.

For a staged rollout enable one continuous `runworker` after checking the synthetic results. It starts one background pass at startup and waits between pages. It uses a separate database thread from heartbeats. `runworker --once` and targeted runs do not launch cleanup.

| Setting | Default | Range |
| --- | --- | --- |
| `LLM_RECOVERY_ENABLED` | `false` | `true` or `false` |
| `LLM_RECOVERY_INTERVAL_SECONDS` | 60 | 1–86400 |
| `LLM_RECOVERY_BATCH_SIZE` (`--limit`) | 100 | 1–1000 |
| `LLM_RECOVERY_MIN_AGE_SECONDS` (`--min-age-seconds`) | 60 | 0–86400 |

A successor cannot reserve the same logical call while a previous dispatch is unresolved, even before the sweep. The run stops with `llm_dispatch_unresolved`. Investigate the original attempt and settle its usage separately. Finalized transient failures remain eligible for bounded retries.

After an interrupted dispatch, `cancelled` with unknown usage and an active reservation can have a populated `finished_at`. The successor still stops before sending that call again. Use the original invocation for manual reconciliation. A failed log write after commit does not change the recovery counts.

To stop, set `LLM_RECOVERY_ENABLED=false` and restart all enabled workers. Roll back the worker release if needed. No schema change is required. Keep committed accounting events and holds intact. Never bulk-reset flags or replay uncertain requests to compensate for a rollback.
