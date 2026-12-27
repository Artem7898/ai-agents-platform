# Operations and recovery

English · [Русский](operations-ru.md)

## Release and migration

Use the same pinned release, `uv.lock`, settings and database for web and worker. Run `uv sync --frozen --no-dev`; never update dependencies implicitly during a release. Production uses `config.settings.prod`, explicit hostnames, a generated secret key and PostgreSQL. Keep API tokens, LLM keys and backups in access-controlled storage.

1. Verify CI, wheel installation and `python manage.py check --deploy` with the intended settings.
2. Take a database backup and verify that a recent restore test succeeded.
3. Stop admission of new work and drain workers where practical. A killed process may have already performed an external side effect before saving its checkpoint.
4. Run migrations once: `python manage.py migrate --noinput`. Run `collectstatic --noinput` if serving the admin.
5. Start web and worker processes from the same release. Verify readiness and execute a harmless test workflow.
6. Resume admission; watch pending message age, expired leases, failure rate and LLM cost.

For an existing installation with domain tables created outside migrations, inspect the actual schema before applying initial migrations. Test the upgrade on a restored copy. Use `--fake-initial` only after confirming that existing tables match the initial migration; it does not reconcile incompatible columns. Do not reset a live database to get past migration errors.

### Upgrading approval and recovery handling

Pause resume requests, drain old workers and apply `runs.0010_bind_resume_keys` with the normal migration command above. Update all API processes and workers together. Keep the new table when rolling back code. Dropping it loses the extra keys associated with previously accepted decisions. A previous release cannot enforce those bindings, so pause resumes while it is in use.

Supply an explicit `node_id` and one stable `Idempotency-Key` per human decision. Even if two keys receive HTTP 202 for the same queued decision, replaying either key must leave the next approval waiting. Only keys recorded by the previous release can be recognized for historical commands. Check outstanding approvals against the run history before replaying any older request with an uncertain response.

A committed approval includes `hitl_resumed` and `node_exit`. A committed `tool_outcome_unknown` or exhausted argument repair ends the run. Investigate the tool's actual outcome before starting new work. A crash before a local commit can still require provider reconciliation.

## Queue and worker

Start the consumer with `python manage.py runworker`. For a bounded operational check use `python manage.py runworker --once`; `--batch-size` and `--poll-interval` tune polling. All worker processes must share the database and configuration.

`OUTBOX_LEASE_SECONDS` defaults to 600 and `OUTBOX_MAX_ATTEMPTS` to 3. A claimed message has a lease; expired claims can be retried with backoff. Alert before the oldest pending message exceeds the expected workload duration and when failed messages or expired leases accumulate. Tune leases with the maximum run duration and operational recovery time in mind.

An accepted cancellation takes priority over the retry limit. After the current owner finishes or its lease expires, the worker records one `cancelled` run transition and completes the command without spending another attempt. A completed command means delivery has stopped. Previously dispatched calls, usage holds and external receipts still require normal settlement. A late cancellation cannot rewrite a terminal run.

Delivery is at least once. The database cannot atomically commit a payment, message or other effect in a remote API together with a local checkpoint. Tools with side effects must use a stable idempotency key at the destination or be reconciled before retry. Do not manually change `processing` to `pending` to hide an unknown result. Inspect the run, its attempt, checkpoint and remote action first.

Human input must be submitted through the authenticated resume endpoint. Do not edit checkpoint JSON or run status directly to continue a run. A repeated command must not be used as a substitute for investigating a failed external effect.

If the worker loses its acknowledgement after saving a human wait, the next claim closes only the delivery proven complete by the checkpoint. A queued decision still requires live authorization. Revocation before approval leaves the question open. Revocation during a retry after approval puts the run in `waiting_access`. Restore the original reviewer’s authority before resuming, or cancel the run. Recovery retires an expired held delivery before issuing its replacement.

For parallel approvals the worker locks the run and checks the expired delivery against its execution token and checkpoint before another branch can advance. If the checkpoint proves the decision was applied, the worker closes that delivery without charging the sibling an attempt. A locked or unproven delivery must wait for its owner or recovery. Each outstanding approval still needs a human decision.

### Recovering LLM reservations

Keep `LLM_RECOVERY_ENABLED=false` during rollout. Run `python manage.py reconcile_llm_reservations --dry-run --limit 100` on a restored test database, match the counts to invocation records, then repeat with `--apply` instead of `--dry-run`. Continue from `--cursor` using the returned `next_cursor`. Verify the holds and run the preview again. A dispatched request with unknown usage keeps its holds pending [manual reconciliation](llm-usage.md). Never resend it to determine its cost.

Set `LLM_RECOVERY_ENABLED=true` on one continuous `runworker` and restart. The defaults process up to 100 records at least 60 seconds old every 60 seconds. Monitor errors, unverifiable records and unknown costs before expanding. Set the flag back to false and restart to stop the job before rolling back workers. Leave the ledger intact. `runworker --once` never sweeps reservations.

### Workspace capacity

Workers visit ready messages in `available_at, created_at, pk` order. A full workspace defers matching pending work until the next poll. `outbox_capacity_deferred` reports that condition. Waiting costs no attempts. The worker still checks cancellations, terminal runs, expired leases, exhausted attempts and different authorizations. PostgreSQL skips locked messages and runs. The worker rechecks access and capacity under lock before every grant.

An individual ticket assignment is checked even when the same operator has other queued work in a full workspace. A PostgreSQL worker skips a locked workspace to claim ready work for another owner. When there is no alternative it allows up to 250 ms for the workspace lock, then defers the claim without spending an attempt.

### Deferred retries

After the local retries and permitted fallback routes are exhausted, a leased command may defer a temporary LLM failure before the first stream chunk (connection error, timeout, 408, 409, temporary 429 or 5xx). Read-only `search_knowledge_base` also supports transient connection failures, temporary 429, 502, 503 and 504. The worker resumes at the checkpoint and rechecks access. Delays start at 2 and 4 seconds, capped at 60 seconds. A partial stream, permanent denial or ambiguous external write never qualifies for this mechanism.

An outstanding transport retry has priority over other approvals for the same run. Those approvals stay queued until the worker advances the checkpoint. A known hard quota denial in either `error.code` or `error.type` stops retries, even when the HTTP status is 429.

On redelivery under a new lease, check the latest dispatched attempt for the same run, node and logical call. A recorded permanent denial such as `429 insufficient_quota` or HTTP 422, or a failed partial stream, stops automatic replay. If the ledger shows success but the result is missing from the checkpoint, execution stops with `llm_response_not_checkpointed`. Inspect the provider record and reconcile usage before deciding whether to start a new run. The ledger cannot reconstruct a model response.

With A allowed deliveries, D eligible routes and L local retries, a logical call can send up to A × D × (1 + L) billable requests. At the defaults this gives 9, 18 and 27 for one, two and three routes. Prior tool messages suppress fallback. The bound covers a single command without crashes or manual reauthorization. Each physical request is metered separately. Missing token usage keeps the original reservation until reconciliation.

The worker checks its lease again after loading search credentials and after the final LLM authorization checks. If a tool loses its own database receipt after accepting an operation, `tool_outcome_unknown` stops the command. Reconcile the original operation before permitting another write.

### Heartbeat deadlines

An isolated database thread renews both leases every third of the TTL. It reserves 10% of the TTL for shutdown. Local deadlines use monotonic time, starting from the last confirmed renewal attempt, never its response time. A heartbeat has at most three seconds within that window. PostgreSQL connection, lock and statement timeouts on its dedicated connection are 2 seconds, 100 ms and 500 ms respectively.

Only connection reset, refusal, broken pipe or database errors with SQLSTATE `08000`, `08001`, `08003`, `08006`, `40001`, `40P01`, `55P03` or `57P03` qualify for up to two further attempts after 100 and 250 ms if time remains. Unclassified errors, token loss or an expired safety margin stop the handler without acknowledgement. Investigate repeated `outbox_heartbeat_retry` or `outbox_lease_lost` events. The next worker checks the stored leases before recovery.

### LLM and OAuth transport

Before rollout, verify the [explicit transport configuration](provider-connections.md) on the worker and web host. Both LLM factories and both OAuth exchanges ignore HTTPX environment settings for proxies and trust stores. Deploy an explicit trusted TLS context if a corporate CA is required. Keep certificate checks enabled.

## Health and observability

Use liveness to determine whether the process responds and readiness to determine whether it can serve work. A healthy web response does not establish that a worker is consuming messages.

Collect and correlate `run_id`, node and attempt information from logs and events. Track queue age, pending/processing/failed counts, expired leases, node failures, run duration, LLM tokens/cost and cancellation. Protect event payloads and tool results as application data; restrict access and define retention before storing personal or customer information.

The tracing implementation supports application spans, but exporters, a metrics backend, alert routing and deployment-specific SLOs must be configured and tested by the operator. Measure latency with realistic workflows and concurrency; do not infer p95 from a client timeout.

## PostgreSQL backup and restore

Use your managed PostgreSQL provider's backup and point-in-time recovery where available. For a small installation, use a protected libpq service file and a fresh output path in an encrypted backup location.

```sh
umask 077
pg_dump --dbname='service=agents-backup' --format=custom --file=/protected/backups/agents-new.dump
```

Keep the archive outside the application container and restrict access to credentials and backup contents. Define a backup expiry in the approved retention policy, typically 30–90 days.

Restore into a newly provisioned private database, with web, worker and integrations disconnected. Configure the restore service to connect as the target migration role. Review ownership and grants before using this procedure for any existing installation.

```sh
pg_restore --dbname='service=agents-restore' --no-owner --no-privileges --single-transaction \
  --exit-on-error /protected/backups/agents-new.dump
```

Verify schema migrations, ownership and access, recent runs, checkpoints, event order, receipts and queue state. Reapply recorded deletions and retention to the recovered copy before exposing it. Reconcile external side effects before enabling workers because older outbox commands can replay. Exercise encrypted-backup access, point-in-time restore, actual recovery time and acceptable data loss in the target environment. The local synthetic round trip is available separately. [Production Compose and restore rehearsal](https://github.com/Artem7898/ai-agents-platform/blob/main/deploy/production/README.md)

## Rollback and incidents

Prefer backward-compatible schema changes and deploy fixes forward. Rolling application code back does not reverse data migrations or external tool effects. Before using an older release, test its compatibility with the current schema and checkpoint version on a copy.

If work stops, check database readiness and worker logs, then pending age, leases, retry exhaustion and the run's persisted state. Keep failed records for diagnosis. Stop workers when external action outcomes are ambiguous; reconcile outcomes and restore service with a reviewed procedure. Revoke compromised API tokens and rotate affected credentials through the secret manager.


## Tool policy and event history

Definition owners are trusted workflow builders and can select from the server's
registered tool catalogue. Agent `tool_ids` restrict LLM dispatch; an explicit
tool node grants only its selected tool. Registering a tool exposes it to these
builders, so domain-specific backend authorization belongs inside sensitive tool
implementations. The current catalogue contains a read-only search adapter whose
endpoint is configured by the operator.

The built-in PostgreSQL store commits `node_enter`, `node_exit`, `node_skipped` and `hitl_waiting` with the corresponding checkpoint. It commits a terminal `node_failed` with the failed run status. A worker can therefore skip a completed node after a crash and retain its history. Separate telemetry and custom persistence adapters can have different guarantees. The event API is for inspection. A local commit cannot roll back a remote effect or guarantee exactly-once delivery.


## Aggregate operational statistics

`GET /api/v2/operations` requires an active staff Token. It reports run and command counts, pending queue age, expired processing leases and persisted token totals. It does not report an idle worker heartbeat or monetary billing. Poll this protected endpoint into your monitoring system and configure alerts for your workload.

## Existing installations

Back up first and test migrations against a restored copy. Legacy definitions without owners remain visible only to staff. The data migration freezes existing run definitions and imports legacy events without changing their original input data. Invalid legacy graphs still require correction before execution.

If an earlier installation created the agents table manually with `--run-syncdb`, inspect its schema before applying the new initial migration. Django's `--fake-initial` is appropriate only after verifying that the existing table matches the initial migration; a fresh database uses ordinary `migrate`. No live database is migrated by opening this PR.
