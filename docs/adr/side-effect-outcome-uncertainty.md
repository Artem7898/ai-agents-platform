# ADR: preserve uncertainty when recovering external operations

English · [Русский](side-effect-outcome-uncertainty-ru.md)

Status: accepted for the opt-in fake-provider pilot.

## Context

The baseline is commit `6d3517b4e5586d6051218ab981ff8cfc631057c6`. The existing transactional outbox leases and fences workflow commands, while executor checkpoints preserve graph progress and stable tool identities. A worker can nevertheless die after another system accepts a request and before the executor saves the result. Reclaiming a command establishes permission to execute locally; it does not establish that the remote request was rejected.

The ticket-triage destination already handles its own atomic receipt key. Its recovery proof remains useful for that controlled destination. It does not establish email delivery, inbox placement, payment settlement, or equivalent behavior at an arbitrary provider.

## Decision

Add a separate `side_effects` application for managed external operations. Keep the workflow outbox, existing executor, run snapshots, triage destination and existing tools' contracts intact. Existing subscription and billing accounting also stays outside this layer. Enable the new path explicitly with `SIDE_EFFECTS_ENABLED`; its default is false. The first adapter is a local fake-email protocol with synthetic identifiers. It does not send email.

The `record_demo_email_intent` workflow tool records an intent without completing the external effect. The separate `reconcile_effects` worker dispatches and reconciles it. Consumers must inspect the external operation to distinguish recorded intent, provider acceptance and unresolved outcome. A completed workflow command is not evidence of provider acceptance.

## Vocabulary and evidence

| Finding | Meaning | Consequence |
| --- | --- | --- |
| Accepted | Authoritative evidence identifies the accepted logical request. | Preserve the provider reference and stop dispatching that intent. |
| Non-acceptance proven | Authoritative evidence covers this exact request and establishes that it was not accepted. | A retry can be considered under the operation's policy. |
| Unknown | Acceptance and non-acceptance have not been established. | Reconcile or hold for review; do not reinterpret it as a failed send. |

`ACCEPTED`, `DELIVERED_TO_NEXT_HOP` and `READ` describe different claims. A missing delivery webhook, an unopened tracking pixel, a timeout, an empty lookup or a grace-period expiry cannot prove non-acceptance. Negative evidence needs both provider authority and a completeness scope covering the exact intent and relevant observation period. An adapter that cannot establish those properties returns unknown.

An internal attempt can have a transport failure while the external operation remains unknown. No terminal transport status is allowed to manufacture remote non-acceptance.

## Invariants

1. Commit the logical intent, canonical payload hash and fixed identity before any provider call. Concurrent creation of the same intent returns one operation. Reusing the key with different content or identities fails before dispatch.
2. One intent represents one logical message, not every message to a recipient. Follow-up messages require distinct intents. The stable tool key identifies the workflow run, node and call; payload hashes and SMTP `Message-ID` headers do not themselves provide provider-side deduplication.
3. Use short PostgreSQL row-lock/CAS transactions to claim work and issue fencing tokens. Do not retain a transaction or row lock across a network request.
4. An expired dispatch lease with no committed outcome becomes unknown. It does not become a fresh initial send. Only an active current token can finish its attempt or change the operation as its worker.
5. Record provider evidence and human decisions as append-only history. Deduplicate replayed evidence by the provider's external event identity. Reject inconsistent reuse rather than overwriting the earlier evidence.
6. Provider acceptance wins over a pending retry authorization. Immediately before any retry, check current state, version, policy and newly obtained provider evidence again. A reviewer click queues a decision; it never invokes the network sender.
7. Human permission is not evidence that the first request was rejected. Strict policy keeps an unresolved operation held for review. The provider-idempotent policy needs a documented scope and unexpired retention window; it cannot inherit unlimited safety from a boolean capability flag. The pilot requires more than its full 10-second request timeout to remain before expiry. `SIDE_EFFECTS_DEMO_IDEMPOTENCY_WINDOW_SECONDS=0` is the default and advertises no idempotency guarantee.
8. A late receipt between the final local check and the remote call remains a distributed race. Local fencing cannot fence a provider that has not agreed to enforce that token or intent key. The pilot must not claim universal exactly-once effects.
9. Public API/UI output exposes operation identities, opaque recipient hints, hashes, typed outcomes and timestamps. Do not expose stored payloads, credentials or provider exception text. The fake payload schema excludes real email addresses and free-form customer message content.
10. Existing runs keep their frozen definitions. Introducing a new tool, workflow or opt-in feature does not rewrite old run snapshots or change the old triage contract.

## Withdrawing a specific approval

On creation, the server fixes `requires_initial_approval` for the lifetime of the intent. With `SIDE_EFFECTS_REQUIRE_INITIAL_APPROVAL=true` the first send waits in `held` for `approve`. The default remains `false`. Every `retry` uses the same withdrawal mechanism. The approval UUID identifies an original decision linked to the operation, its reviewed version and the immutable hashes in its transition. A worker claim may advance the version. Withdrawal still targets the exact original UUID.

1. The worker locks the operation, creates a leased `claimed` attempt, retains its authorization and commits. A withdrawal here closes the claim as `not_sent` and preserves the network budget. Expiry in this phase also requires another decision. Previous uncertain attempts still require reconciliation.
2. The final check locks the same row, verifies the prepared bytes, intent, provider, live permissions, lease and retry evidence, then commits `dispatching` once. Only a confirmed outer commit permits the HTTP call. A lost commit acknowledgement leaves recovery to the ledger. A second call with the same token gets no new permission.
3. `ApprovalRevocation` and `revocation_requested` commit together. A later withdrawal preserves the in-flight lease, observed outcome and historical decision. `ProviderEvidence` may arrive independently. The time we see a receipt cannot establish the order of events inside the provider.
4. After withdrawal, even an unexpired idempotency window cannot override uncertainty. A fresh `approve` is possible when all prior attempts stopped locally. Otherwise require a definitive rejection that excludes a delayed POST, a new `retry` and a new exhaustive lookup. Keep the original identity. Pre-migration `dispatching` remains potentially sent.

See the [operator guide](../side-effects.md#approve-or-withdraw-one-send) for rollout, forward recovery and the token and session endpoints.

## Data and boundaries

- `ExternalOperation` stores the logical intent, bound workflow run/node, immutable payload identity, current state/version, policy, provider reference and lease information.
- `ExternalAttempt` identifies a specific claimed dispatch attempt and its fenced transport result.
- `ProviderEvidence` records the source, external event identity, authoritative finding, completeness scope, hash and observation time.
- `HumanDecision` records the reviewer, requested action, reason, expected version and application outcome.

The managed worker coordinates claims, dispatch, reconciliation and queued decisions. Provider-specific adapters supply typed findings; they do not mutate the application's ORM rows. The authenticated create/read/review APIs enforce owner isolation. Review requires the explicit Django permission `side_effects.review_externaloperation`; staff status alone does not replace ownership. Session writes require CSRF protection and stale versions return `409 Conflict`.

The frozen provider binding covers the configured origin, protocol profile and idempotency capabilities/window. Rebinding the endpoint or capabilities holds an existing operation rather than treating another service's missing record as proof. Credentials are not included in the fingerprint. A real provider adapter must additionally bind its tenant/account and region so a credential change to a different account cannot reuse the same URL as if it represented the original ledger.

## Failure proof

The deterministic test provider is outside the application worker and application PostgreSQL state. Tests must inspect its received HTTP requests and accepted receipts, not only application statuses. The important sequence is:

1. Commit one intent and allow the provider to accept it.
2. Hold the provider response and terminate only the test-owned worker with `SIGKILL` before the outcome checkpoint.
3. Wait for the persisted lease to expire without editing timestamps or application statuses.
4. Start a replacement against the same database and operation.
5. Establish the outcome through reconciliation. In strict mode a missing or delayed provider record cannot trigger another send.
6. Verify the provider's accepted receipt count and actual send-request count independently of the application ledger.

Include authoritative rejection, delayed visibility, outage, payload conflicts, concurrent claims, stale fencing, replayed evidence, double review and late-receipt cases. A provider fixture's simulated acceptance is not proof that a real email reached a mailbox.

## Scope and follow-up

This pilot implements the foundation, fake-provider reconciliation and bounded operator review. Metrics expose the current unresolved backlog and reconciliation activity. Existing regression suites remain the compatibility gate; a green new test alone cannot establish preservation of the rest of the platform.

Production email adapters, real-mailbox observation, vendor-specific idempotency expiry, externally verified delivery and payments remain follow-up work. Resend/Mailosaur may be evaluated for an isolated opt-in email pilot; their current guarantees and account configuration must be checked when that adapter is implemented. KumoMTA evidence completeness is a research task, not an implemented guarantee. External partner reviews, live alert integrations and claims of production adoption also remain outside this change.

## Consequences

Uncertainty is visible and may require operator work. That is intentional: a held operation is preferable to an unverified repeated high-risk effect. Adding a provider requires more than mapping HTTP statuses; it requires a documented reconciliation contract and independently observable test results. The operation ledger supplements command delivery without replacing the existing outbox or pretending to roll back an external effect.
