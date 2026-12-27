# External-operation ledger and reconciliation

English · [Русский](side-effects-ru.md)

The optional external-operation ledger preserves unknown provider outcomes across worker recovery. The initial adapter uses a local fake-email protocol and synthetic identifiers. It does not send real email or payments. See the [architecture decision](adr/side-effect-outcome-uncertainty.md), [item-by-item audit](audits/recovery-evidence-ux.md) and [reproducible evidence walkthrough](recovery-evidence-demo.md).

The ledger tracks workflow command execution separately from the outcome in the external system. If the provider accepts a request and the worker exits before recording the result, acceptance can remain possible even when the checkpoint is missing. The operation retains its unknown outcome and goes through reconciliation before a permitted retry.

## Reading recovery results

- Under `strict`, an empty lookup cannot settle an earlier authorized send that could still arrive. This applies with and without withdrawal, including a local hold. Keep the outcome unknown until reliable evidence arrives. A definitive refusal from the send itself still allows the normal review and fresh lookup.
- Replaying an identical provider notification preserves a more recent lookup. If a worker stops after the last automatic lookup, a pending retry decision still receives its own bounded review. A review does not itself permit another send.
- For a custom PostgreSQL LiteSVM batch, `blocked` with `blocked_reason=insufficient_fee_balance` identifies the next transfer when the committed balance cannot cover its fee. The report reconstructs this from the ledger after restart. There is no receipt for the blocked step. The worker stops without resubmitting.

## Solana transfer prototype

With Python 3.12 or later, run this optional demo from the repository root. The `solana` extra installs `solders==0.29.0` for the in-memory LiteSVM simulator. Installing dependencies may require internet access.

```sh
uv run --frozen --extra solana python manage.py solana_demo --count 4
```

`--count` accepts 1 through 4 and defaults to 4. The default run signs and executes four System Program test transfers of 1,000,000, 2,000,000, 3,000,000 and 4,000,000 lamports to fresh synthetic addresses, totaling 10,000,000 lamports. The JSON report includes each transaction’s signature, amount, fee and recipient balance, plus the payer’s starting and ending balances.

`src.side_effects.providers.solana.SolanaAdapter` implements the existing `send` and `reconcile` contract. The demo checks each signature against the VM history and repeats the request with the same intent key. It verifies that the payer was debited only once per transfer, including fees. Each adapter accepts up to 64 distinct intents. State and replay protection last only for the lifetime of the adapter instance. They provide no persistent or on-chain guarantee.

The demo generates an ephemeral signer in process and accepts no real keys. Transfers use synthetic funds and execute without validators or network calls. The prototype runs separately from existing workflows, the external-operation worker, billing and the browser sandbox.

## Solana worker recovery

Use the [browser demo](console.md#solana-recovery) for a simulated interruption. The following POSIX exercise runs a dedicated worker and terminates it with `SIGKILL` after a committed debit. Run each command from the repository root in the same shell. The existing `solana_demo` command above remains available for in-memory tests.

Create a separate local PostgreSQL database for the exercise. Adjust the example URL to use your test database and local credentials. Keep the same database throughout recovery.

```sh
export DATABASE_URL='postgresql://localhost:5432/solana_demo'
export DJANGO_SETTINGS_MODULE=config.settings.dev_postgres
uv run --frozen --extra solana python manage.py migrate
uv run --frozen --extra solana python manage.py solana_recovery prepare
```

Review the four proposed transfers in the JSON output. Replace `<ledger_id>` with the returned UUID. The next command authorizes the entire batch. Expect the process to be killed after PostgreSQL commits the fourth debit and receipt, before the worker acknowledges it.

```sh
ledger='<ledger_id>'
uv run --frozen --extra solana python manage.py solana_recovery run --ledger "$ledger" --crash-after-commit 4
```

Inspect the ledger from a fresh process, recover, then replay the same batch. Calling `prepare` again would create a separate ledger.

```sh
uv run --frozen --extra solana python manage.py solana_recovery status --ledger "$ledger"
uv run --frozen --extra solana python manage.py solana_recovery recover --ledger "$ledger"
uv run --frozen --extra solana python manage.py solana_recovery run --ledger "$ledger"
```

| Step | `debit_count` | `accepted_count` | Fourth transfer | Payer balance in lamports |
| --- | ---: | ---: | --- | ---: |
| Prepare | 0 | 0 | `prepared` | 1,000,000,000 |
| Status after crash | 4 | 3 | `outcome_unknown` | 989,980,000 |
| Recover | 4 | 4 | `accepted` | 989,980,000 |
| Replay | 4 | 4 | `accepted` | 989,980,000 |

Compare all four signatures after the crash, recovery and replay. The 10,000,000 lamports transferred and four fees of 5,000 lamports each are charged once. Recovery reads the stored receipt. If you interrupt an earlier transfer, recovery also completes the remaining authorized transfers.

A disposable key signs the synthetic transfers during preparation. PostgreSQL saves the signed transactions without the private key. Each simulated debit and its receipt commit together. Recovery depends on retaining that database. This exercise runs separately from the notification worker and billing. It never contacts Solana Devnet or Mainnet and provides no guarantee about settlement on an independent network.

## Compatibility and scope

`SIDE_EFFECTS_ENABLED=false` is the default. The existing `run_workflow`, `resume_workflow`, checkpoint, run snapshot, [triage](triage-demo.md) and subscription and billing contracts remain in place. The new behavior applies only to a tool or new workflow that explicitly opts in. Saved run definitions retain their original content.

The first version supports only `fake_email`, a local test HTTP provider. It uses an opaque `recipient_ref`, the fixed `template_id=demo_notification_v1` and a `correlation_id`. These fields identify a synthetic notification and contain neither a real destination address nor real email content. Acceptance of a test HTTP request establishes only that the test provider accepted it.

The `record_demo_email_intent` tool records an intent. Completion of a workflow using this tool establishes that the intent was saved. Check the external operation separately to determine whether the provider accepted the request and whether an operator must review it after the workflow ends.

## What the outcome means

| Outcome | What is established | Next step |
| --- | --- | --- |
| Accepted | Provider evidence confirms acceptance of this intent | Preserve the original provider reference and stop dispatching the intent |
| Non-acceptance proven | Authoritative evidence with complete scope rules out acceptance of this request | Consider a retry under the operation's policy |
| Unknown | Acceptance and non-acceptance remain unestablished | Reconcile or hold for review. Leave dispatch on hold |

A network timeout, a worker crash, a missing ledger entry or an empty lookup leaves the outcome unknown. An expired lease allows a replacement worker to claim the operation locally. Provider state still requires evidence.

Request acceptance, delivery to the next mail server and reading the message are distinct events. A missing `delivered` event, unopened tracking pixel or absent recipient response is insufficient to authorize an automatic resend.

The API represents each operation state explicitly.

| Value | Meaning |
| --- | --- |
| `intent_recorded` | The intent was recorded and dispatch has yet to start |
| `claimed` | The worker has a lease. Dispatch still requires a separate commit |
| `dispatching` | The current worker owns the dispatch attempt |
| `outcome_unknown` | The attempt has no confirmed external outcome |
| `reconciling` | The current worker is checking provider evidence |
| `accepted` | Request acceptance is confirmed |
| `not_accepted_proven` | Authoritative evidence confirms non-acceptance |
| `review_required` | The uncertain outcome requires a decision or additional reconciliation |
| `retry_authorized` | The coordinator still needs to evaluate the conditions for the approved retry |
| `held` | Further action is on hold |

The `strict` policy blocks a retry when the outcome of dispatch is unknown. The `provider_idempotent` policy can permit such a retry only with confirmed provider idempotency and an active key retention window. The policy name alone provides no guarantee. A retry requires more than the full 10-second request timeout left in the window. The intent records the outcomes and policy.

## Enable the feature

Stop old senders before applying migrations. Follow the upgrade steps below.

```sh
uv run --frozen python manage.py migrate
```

Migration `0002_operation_transition_journal` adds a history table and a baseline entry for existing external operations. Workflow checkpoints and triage logs remain in their original stores. A `baseline_imported` entry marks the start of available transition history. A complete trace from the creation of the intent is unavailable for those entries.

The external-operation settings are separate from the workflow worker and triage settings.

| Setting | Purpose |
| --- | --- |
| `SIDE_EFFECTS_ENABLED` | Explicitly enables managed external operations. Defaults to `false` |
| `SIDE_EFFECTS_REQUIRE_INITIAL_APPROVAL` | Require approval for the first send of new intents. Defaults to `false` |
| `SIDE_EFFECTS_DEMO_PROVIDER_URL` | Address of the separate local test provider |
| `SIDE_EFFECTS_DEMO_PROVIDER_TOKEN` | Test-provider authentication secret. Keep it out of Git |
| `SIDE_EFFECTS_LEASE_SECONDS` | Lease duration for one external operation. Defaults to 30 seconds |
| `SIDE_EFFECTS_POLICY` | Retry policy. Defaults to `strict` |
| `SIDE_EFFECTS_MAX_ATTEMPTS` | Upper limit on dispatch attempts. Defaults to 3 and gives no retry authorization on its own |
| `SIDE_EFFECTS_MAX_RECONCILIATIONS` | Limit on automatic reconciliation attempts. Defaults to 5 |
| `SIDE_EFFECTS_RECONCILE_BACKOFF_SECONDS` | Delay between automatic reconciliation attempts. Defaults to 5 seconds |
| `SIDE_EFFECTS_DEMO_IDEMPOTENCY_WINDOW_SECONDS` | Confirmed idempotency window for the test provider. Defaults to 0, with no advertised guarantee |
| `SIDE_EFFECTS_REVIEW_SLA_SECONDS` | Age threshold for flagging an overdue unknown outcome locally. Defaults to 900 seconds |

The server operator sets the test provider's URL and secret. Model parameters and addresses in user requests cannot select a provider. Use the demo transport only with synthetic notifications.

The provider binding stored with an intent includes its address, protocol version, idempotency capability and retention window. Changing this binding holds the existing operation. The server's configured window must match the independent test receiver's actual contract because deduplication takes place there. A future real adapter must bind the provider account or tenant and region as well. The same API URL can point to a different account's dispatch ledger.

`SIDE_EFFECTS_DEMO_PROVIDER_URL` sets a loopback base address such as `http://127.0.0.1:PORT`. The adapter calls the fixed paths `/send` and `/reconcile`. The automated test starts a separate HTTP receiver. The pilot includes no standalone mail server or production service.

A separate coordinator processes intents. Use this command for a single bounded pass over the selected operation.

```sh
read -r -p "External operation UUID from the API: " EFFECT_OPERATION_ID
uv run --frozen python manage.py reconcile_effects \
  --once --batch-size 10 --operation-id "$EFFECT_OPERATION_ID"
```

Omit `--operation-id` to process the available managed external-operation queue. Repeat `--operation-id` to limit the pass to several listed IDs. Use the following command for a separate long-running process.

```sh
uv run --frozen python manage.py reconcile_effects --batch-size 10 --poll-interval 2
```

All processes must use the same application version and database. The payload is fixed before the first network request. Recovery uses the original key and message content.

A pass considers operations due at its start in creation order, with the UUID breaking ties. On PostgreSQL, a coordinator that encounters a locked row or a stale version moves forward within the requested scope. A busy claim logs `external_operation_busy`. Each pass considers each ID at most once. The batch limit (1–100, default 5) counts processed operations. A skipped claim or an exhausted lookup budget leaves room for the next candidate. Up to 1,000 `--operation-id` values are accepted.

A coordinator commits one lease before contacting the provider. Other operations remain available to other coordinators during that request. An expired dispatch goes through reconciliation in the same pass. Under the strict policy an inconclusive lookup keeps the operation in review. An operator cannot authorize a resend while acceptance remains possible.

## API and review screen

Enabling the feature exposes these entry points.

- `/api/v1/external-operations/` — Token API to create an intent or read operations you own.
- `/api/v1/external-operations/<operation_id>/` — State, attempts and evidence for one operation.
- `/api/v1/external-operations/<operation_id>/decisions/` — Queue a review decision.
- `/api/v1/external-operations/<operation_id>/revocations/` — Withdraw a specific approval.
- `/api/v1/external-operations/<operation_id>/transitions/` — Read the transition journal using the state-version cursor.
- `/api/v1/external-operations/<operation_id>/timeline/<kind>/` — Paginate through an owned operation's `attempts`, `evidence`, `decisions`, `revocations` or `transitions`.
- `/api/v1/external-operations/metrics/` — Metrics for your own operations.
- `/console/api/external-operations/` — The same operations through a Django session with CSRF protection for writes.
- `/console/side-effects/` — The external-operation review screen.

These entry points return `404` while the feature is disabled. All users, including staff, see only operations they own. Decisions additionally require `side_effects.review_externaloperation`. Grant it explicitly through Django permissions or a group. Read access and staff status do not grant this permission.

After you enable the feature, the main console links to external operations. The screen shows the human-readable state alongside its technical code, the snapshot time and a refresh control. The latest provider observation can be non-authoritative or have an UNKNOWN finding. The screen distinguishes it from the latest authoritative evidence. The age of the page says nothing about the freshness of the provider's ledger.

The API keeps the compatible `last_evidence_at` field and adds explicit `last_observation_at`, `last_authoritative_evidence_at` and the age of the authoritative evidence. `review_options` gives each action's availability and explanation for the displayed snapshot. These are guidance for the operator. The server makes the dispatch decision using current evidence and policy.

Creation accepts a reference to your active run, a `TOOL_EXEC` node whose run snapshot uses `record_demo_email_intent` and a synthetic payload. A completed, cancelled or failed run is ineligible for new intents. In this example, replace `YOUR_RUN_UUID` with a real UUID for your active run and use the `node_id` of an eligible node.

```json
{
  "run_id": "YOUR_RUN_UUID",
  "node_id": "notify",
  "payload": {
    "recipient_ref": "demo-recipient-es001",
    "template_id": "demo_notification_v1",
    "correlation_id": "demo-case-es001"
  }
}
```

The server selects the provider, policy and intent key. Submitting the same key with the original payload returns the same logical operation. Reusing that key with a changed payload is rejected. Subsequent independent notifications require separate intents even when the recipient is the same.

To use the tool from a workflow, choose a dedicated node to execute `record_demo_email_intent` and pass the same synthetic fields. Create a new workflow or workflow version to preserve previous run snapshots. The workflow process records the intent. The separate coordinator handles any network dispatch.

A reviewer submits `approve`, `retry`, `hold` or `reconcile`, a reason and the state version they read.

```json
{
  "decision": "reconcile",
  "reason": "Check the delayed test-provider evidence",
  "expected_state_version": 3
}
```

Take `expected_state_version` from the latest API response. Duplicate clicks, stale tabs and concurrent reviewers must not queue the same transition twice. A stale decision receives `409 Conflict`. The button records an authorization request for the coordinator and makes no provider call.

After an error or conflict, the form keeps the entered reason and shows the previous action for comparison. Following a `409`, read the latest evidence and explicitly choose an action again. The server leaves the meaning of the stale decision intact. A success banner refers to the specific saved decision for this owner and operation and presents holds as holds. The URL parameter `queued=1` alone does not establish success.

The worker checks the state, version, policy and provider evidence again when applying the authorization. Late evidence of acceptance cancels a pending retry. Non-acceptance requires provider evidence. A human decision alone leaves the outcome unknown and, under strict policy, the operation stays held or in review.

A `retry` request asks the coordinator to recheck the operation and conditionally authorize a retry. The server must still check the conditions described by the interface warning. If new evidence arrives after the worker claims the attempt and invalidates the earlier basis for retry, the final check blocks dispatch and returns the operation to reconciliation or review.

## Approve or withdraw one send

The server freezes `SIDE_EFFECTS_REQUIRE_INITIAL_APPROVAL` when the tool or API creates an intent. With `false`, an ordinary first send keeps the existing path. With `true`, a new intent starts in `held` and waits for a decision. Changing the setting or recording the same intent again preserves the original rule. To approve, POST the following fields to the operation's `decisions/` endpoint using the current version.

```json
{"decision":"approve","reason":"Reviewed the synthetic notification","expected_state_version":0}
```

A `202` response records the decision. Use its `decision.id` or the operation's `approval_id` for withdrawal. `retry` also creates a revocable approval in both modes. Each approval applies to one attempt with the same operation, recipient, payload hash and provider binding.

Open `/console/side-effects/` and choose **Revoke approval** for the exact decision, including while a worker owns a claim or is reconciling. You can also POST to `/api/v1/external-operations/<operation_id>/revocations/` with a token, or to `/console/api/external-operations/<operation_id>/revocations/` with a session and CSRF protection.

```json
{"approval_id":"b51edb0a-31d9-45f1-8322-08d83144d563","reason_code":"changed_mind"}
```

Use the real decision UUID. Allowed reasons are `changed_mind`, `incorrect_content`, `incorrect_recipient` and `other`. Only the active owner who issued the approval and still has review permission may withdraw it. This action consumes no send quota and does not contact the provider. It leaves the workflow, account and other approvals intact.

| Response | Operator action |
| --- | --- |
| `201` | Save `revocation_id` and `revocation_state_version`. Check the local effect and provider outcome separately. |
| `200` | The same withdrawal already exists. Its ID and reason are unchanged. Read the current state, which may have advanced. |
| `409` | The reason conflicts or the decision has been replaced. Refresh and explicitly choose the intended approval. |
| `400`, `401`, `403`, `404` | Check the fields, authentication, personal workspace, permission and operation. A hidden operation, unrelated decision or disabled feature is unavailable. |

A withdrawal uses the exact approval ID even when the worker has advanced `state_version`. A replay for A never withdraws a replacement B. The response includes `boundary=local_dispatch_commit` and `can_dispatch_with_this_approval=false`. One already authorized request may still reach the provider.

| Local effect | What to do |
| --- | --- |
| `blocked_before_dispatch` | This grant cannot send. A stopped claim remains in history as `not_sent`. Check earlier attempts separately. |
| `revoked_after_dispatch` | The local send permission was committed. Check `provider_outcome`, then reconcile or review an unknown outcome. |
| `prior_outcome_uncertain` | Historical data cannot establish the dispatch phase. Keep the operation under review. |
| `already_accepted` | The provider confirmed acceptance. Keep its receipt and the withdrawal. Delivery remains unverified. |

The EN, ES and RU screens show both facts. Lists and details expose `requires_initial_approval`, `awaiting_initial_approval`, `can_approve`, `approval_id`, `can_revoke`, `has_revocations`, `revocation`, `provider_outcome` and `requires_human_attention`. Details include `revocations` and the paginated `timeline/revocations/` retains earlier events. Each event records the actor, reason, time, phase and linked attempt when one exists. Use `attempt_id` and `decision_id` in the transition history. Compare `claimed_at` with `dispatch_authorized_at`. The legacy `sent_at` records creation of the attempt. Neither timestamp proves HTTP delivery. A receipt observed after withdrawal may describe an earlier external event.

If no send was ever authorized, issue a fresh `approve` when offered. After a possible send and withdrawal, even an active idempotency window cannot authorize a repeat. Require a definitive rejection, a new `retry` decision and a fresh authoritative lookup covering the same full intent. A negative snapshot cannot exclude a delayed request from a worker that lost its lease after local authorization. Keep such cases under review. Preserve the existing key and hashes. A changed recipient or separate action needs a new intent.

### Upgrade and rollback

1. Stop old senders from taking new work. Drain outstanding requests, inventory active leases and arrange reconciliation for uncertain results. Keep old sender processes stopped.
2. Apply `side_effects.0005_approval_revocation` with the schema migration command above. Deploy one compatible version of the API, workflow producers and coordinators. The migration retains old grants when unambiguous and leaves historical timestamps unknown.
3. On isolated synthetic operations check both initial policies, withdrawal before authorization and recovery after it. Resume processing only with compatible workers.
4. For rollback, pause dispatch and preserve the schema, decisions, withdrawals, evidence, counters and leases. Resume only on code that enforces the stored withdrawals. If the old release cannot do so, deploy a compatible forward fix. Reconcile uncertain outcomes first.

### Verify locally

Use an isolated PostgreSQL 16 test database and the project's Chromium setup. The following tests include real child process termination against the loopback fixture. The v1 offline evidence collector continues to verify its original five scenarios separately.

```sh
export DJANGO_SETTINGS_MODULE=config.settings.test
export CONSOLE_BROWSER_TESTS=1
uv run --frozen --all-extras pytest -ra \
  tests/integration/test_side_effect_approval_revocation.py \
  tests/integration/test_side_effects_crash.py \
  tests/integration/test_side_effect_revocation_compatibility.py \
  tests/integration/test_side_effect_approval_migration.py \
  tests/integration/test_side_effects_api.py \
  tests/integration/test_side_effects_browser.py
```

## Handling conflicting receipts and holds

When dispatch or reconciliation encounters a reused provider event ID with different evidence, the worker preserves the original evidence, records `provider_evidence_conflict`, and moves only that operation to `review_required`. A pending retry is denied. The worker continues with unrelated operations. Compare the operation, event ID and provider record before requesting another reconciliation. Never infer rejection from the conflict.

Internally generated evidence uses UTC for the event instant. For example, `2026-12-15T09:00:00+09:00` and `2026-12-15T00:00:00Z` match. Older internal records can still be replayed with the original offset. For provider-supplied digests the exact bytes still matter. Do not rewrite stored evidence to resolve a difference.

- If an earlier sender may still complete, the console, API and review metrics count the outcome as unknown, even for older records. Taking a reconciliation lease does not reset the age of the case.
- For a voluntary hold before the first send in a workflow without initial approval, reconcile first. After definitive non-acceptance, request an explicit `retry`. The worker checks again before sending. Existing approval and withdrawal rules still apply.
- Once the dispatch budget is spent, retry is unavailable. Only attempts proven `not_sent` are free. A timeout consumes an attempt.

Before rollout, stop old senders and apply `side_effects.0006_provider_evidence_conflict`. To roll back, drain workers, inspect unresolved operations, then run `python manage.py migrate side_effects 0005` with the newer code before restoring the previous version. This changes Django’s allowed reason codes and leaves the journal intact. Older workers may not recognize the new reason. Keep disputed operations under review.

## Metrics and operations

Metrics cover the number of operations by state, unknown outcomes, the review backlog, the age of the oldest unknown outcome, reconciliation counts and overdue outcomes based on `SIDE_EFFECTS_REVIEW_SLA_SECONDS`. This local threshold tells the operator when to review a case. It provides no service-level or provider-availability guarantee. Expiry itself gives no authorization to retry and makes no request.

The JSON response defines the following fields.

| Field | What it measures |
| --- | --- |
| `authoritative_resolution_count` / `authoritative_resolution_percent` | Count and percentage of current `accepted` and `not_accepted_proven` operations with qualifying authoritative evidence |
| `unknown_outcome_count` / `unknown_outcome_percent` | Count and percentage of unresolved operations in the selected scope |
| `evidence_counts_by_completeness` | Counts of recorded scopes `none`, `intent` and `other`. These describe the evidence's declared scope. Completeness still requires verification |
| `reconciliation_count` | Total reconciliations in the selected scope |
| `resolution_duration_seconds` | Time from intent creation to the first acceptance observation. Includes count, sum, min, max, mean and cumulative buckets of 30, 300, 3600 and `+Inf` seconds |

The denominator for percentages is every operation in the selected scope. An empty scope returns `null` for the percentage. New or in-flight operations can fall outside both the resolved set and the unresolved review backlog, so the percentages may sum to less than 100.

Durations include accepted operations with a journal starting at version 0 in `intent_recorded`. A migrated baseline leaves the earlier duration unknown. `accepted_without_measured_history` counts accepted operations lacking measurable history. The interval includes local queueing and review and measures neither SMTP latency nor time to read the message. The Prometheus format reports the same cumulative buckets, counts and sums without high-cardinality labels.

Run one read-only monitoring pass with the following command.

```sh
uv run --frozen python manage.py monitor_effects --format json --limit 100
```

Use `--owner-id` to restrict the pass to one owner. Without this flag, the server-side command reads the shared queue and requires corresponding access to the application environment. The HTTP API continues to expose per-owner metrics only. There is no public metrics endpoint for the shared queue.

```sh
read -r -p "New absolute path for the monitoring output: " EFFECTS_MONITOR_FILE
uv run --frozen python manage.py monitor_effects \
  --format prometheus --fail-on-overdue --output "$EFFECTS_MONITOR_FILE"
```

`--output` creates a new file only. It helps automation keep the report separate from other components' diagnostic output on stdout during Django startup. `--fail-on-overdue` returns exit status 1 when there are overdue operations. While the feature is disabled, the command returns a disabled state without reading the queue. Prometheus metrics use low-cardinality state and policy labels and exclude operation IDs, recipients, reasons and secrets from labels.

The command sends nothing to external channels. Operators can connect its output to their monitoring systems and configure Alertmanager, email or Slack notifications, on-call coverage and service-level commitments separately.

For investigation, use the operation ID, original run and node, versions, attempts, original provider reference and evidence and decision history. The API and screen show an opaque masked recipient hint and omit the payload, secrets and provider exception text. The review reason is part of the audit. Keep customer messages, addresses and credentials out of that field. The observation time can differ from the provider event time. Account for delayed visibility in the provider ledger.

The free-text reason is available in authorized audit views and excluded from application logs. Personal data in it is not scrubbed automatically. Enter reasons carefully even when the interface offers a hint and enforces a length limit.

The transition journal records versions, previous and new states, reasons and timestamps separately from the current operation row. For new intents, it begins at `intent_recorded`. For operations predating the migration, `baseline_imported` marks where available history begins.

The history response has a size limit and reports `timeline_has_more` for attempts, evidence and decisions. A `true` flag indicates an incomplete page. Use pagination or an export and preserve the original ledger for investigation. A page limit gives no evidence of non-acceptance by the provider.

The history endpoint uses an `after` cursor on `state_version` for `transitions` and `offset` for the other collections. The server bounds `limit` and returns the next cursor or offset and `has_more`. Pages can reflect different states as the operation changes between requests (`snapshot_consistent=false`). Record each response's version and time in an investigation and preserve any gaps when drawing conclusions. `baseline_imported` explicitly marks unavailable pre-migration history.

Update `runworker` with the intent producers. Keep its current outbox lease settings. The separate coordinator handles only managed external operations. To test crash recovery, use a separate test database and terminate only the process your test started.

## What to verify

The existing PostgreSQL outbox and triage tests are the regression baseline. The new tests must count actual HTTP requests to the fake provider and accepted receipts independently, including these cases.

1. Concurrent creation of the same intent and rejection of a changed payload under the same key.
2. Provider acceptance, followed by `SIGKILL` of the test's own worker before its checkpoint, actual lease expiry and reconciliation of the same operation.
3. A delayed provider ledger or unavailable API leaves the outcome unknown and prevents another send.
4. Authoritative evidence of non-acceptance permits one authorized retry.
5. Acceptance observed after the review decision and before dispatch prevents an additional send request.
6. A stale worker, two concurrent reviewers and replay of the same evidence.
7. Public outcomes and error logs omit content, personal data and secrets.

The number of PostgreSQL rows in the application measures local state. Count requests and receipts at the external test provider to rule out duplicate effects in the test. A passing fake-provider run establishes only that provider's contract. A real email pilot needs a separate adapter and observation at an independent receiving mailbox.

Prepare PostgreSQL for tests with the [repository instructions](https://github.com/Artem7898/ai-agents-platform/blob/main/README.md#checks). The role must be allowed to create the test database. Verify existing behavior with the following command.

```sh
DJANGO_SETTINGS_MODULE=config.settings.test \
  uv run --frozen --all-extras pytest -q \
  tests/integration/test_outbox.py tests/integration/test_triage_harness.py
```

Run the new layer's tests with this command.

```sh
DJANGO_SETTINGS_MODULE=config.settings.test \
  uv run --frozen --all-extras pytest -q \
  tests/unit/test_side_effect*.py tests/integration/test_side_effect*.py
```

Successful crash-recovery evidence requires the PostgreSQL and subprocess tests to run. In the final report, record the exact Git SHA, command, test outcome, actual requests to the test provider and accepted receipts.

The primary subprocess scenario is in `tests/integration/test_side_effects_crash.py`. It writes `side-effects-crash-evidence.json` and `killed-worker.log` into its temporary pytest directory. To keep them, choose a fresh `--basetemp` and create its parent directory first. Retain the identification of the fake provider and the independent request and receipt counts in the evidence.

For a new verifiable bundle, use `prove_effects_recovery` followed by the offline `scripts/verify_effects_evidence.py`. Follow the [step-by-step walkthrough](recovery-evidence-demo.md). The verifier checks the manifest, consistency of request and receipt lists, original identities, the crash, lease and restart chronology, and the transition journal. An unsigned bundle does not provide external attestation.

## Status against the proposed plan

The historical PR #17 run is recorded in the [evidence bundle](https://github.com/Artem7898/ai-agents-platform/blob/main/docs/evidence/side-effects/README.md). It covered 1,291 Python tests, including 198 new checks, and 38 frontend tests on the revision named in the bundle. It provides no results for later changes or real email delivery. See the [audit covering the three workstreams](audits/recovery-evidence-ux.md) for the follow-up status.

| Proposed stage | Scope of this version | Follow-up |
| --- | --- | --- |
| 0 / P0: specification and regression checks | ADR, invariants and compatibility checks | Record commands and results for each release |
| 1 / P0: intent ledger | Operations, attempts, evidence, decisions, unique intents and payload conflicts | Assess risks separately before adding tool types |
| 2 / P0: recovery and reconciliation | Strict handling of unknown outcomes and an independent fake provider | Document the real provider's contract |
| 3 / P1: human review | API and UI, RBAC, CSRF, version checks and deferred authorization | Have the team independently review the operational workflow |
| 4 / P1: observability and pilot | Transition history, backlog, age and overdue metrics, a read-only alert and metrics command | Connect external alerting, define operational service levels and run an email pilot |
| 5 / P2: external verification | Fresh proof collector, standalone verifier, English walkthrough and KumoMTA research | Have a third-party engineer review it and demonstrate real email separately |

The layer covers synthetic intents and reconciliation. It provides no real payments, universal rollback of external effects or guarantee of exactly-once email delivery. Subscription and billing accounting keep their current behavior. Evidence of acceptance can arrive between the final local check and the network call. A safe retry in that interval requires external idempotency or another documented provider guarantee.

The user deferred the real Resend/Mailosaur pilot. Before starting it, record the key retention period, exact meaning of acceptance and delivery, completeness of lookups, event redelivery behavior and how to count distinct messages. Expiry of an idempotency window leaves unauthorized retries on hold. The [KumoMTA research](research/kumomta-evidence-completeness.md) describes the limits of the official sources. Running a real MTA and obtaining feedback from external partners remain future work.
