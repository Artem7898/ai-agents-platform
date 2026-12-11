# Recovery safety, independent evidence, and human-centered UX audit

English · [Русский](recovery-evidence-ux-ru.md)

The follow-up review used `main` after [PR #17](https://github.com/Artem7898/ai-agents-platform/pull/17),
at commit `e1c614d54b2699700d577142b75bcef866b51c60`. The source audit has SHA-256
digest `d1066dbd0fb3db011e2f6383054f462eec0380e2fcc6b169389e17fb62742a23`.
The digest identifies the submitted document. Its claims require independent
verification.

By this review, `main` already had much of the proposed design, including a
separate external operation ledger, `outcome_unknown`, a strict policy, provider
reconciliation, versioned human review, and an independent HTTP receiver. The
follow-up addresses specific gaps and extends the evidence and the interface.
The existing outbox stays in place.

The user chose to keep the local provider. A live email pilot, its accounts, and
the receiving mailbox are outside the scope of this version.

**1,426 Python tests and 40 frontend tests passed**, including browser scenarios.
A new evidence bundle for five failure checks was built from a clean commit and
validated by the standalone CLI. The
[verification bundle](https://github.com/Artem7898/ai-agents-platform/blob/main/docs/evidence/recovery-audit/README.md) records the exact
SHA, JUnit results, transition history, independent counters, and pinned
manifest digest. It verifies the local contract. External attestation and real
email delivery require separate evidence.

## Baseline and follow-up changes

| Original audit item | Existing on `main` | Follow-up result |
| --- | --- | --- |
| 0 / P0: Unknown outcome semantics | [ADR](../adr/side-effect-outcome-uncertainty.md), typed findings, states, and policies, and focused invariant tests | UNKNOWN and FAILED remain distinct. A missing record cannot establish non-acceptance |
| 1 / P0: Separate logical intent | `ExternalOperation`, `ExternalAttempt`, a unique key, immutable hashes and identities, provider binding, and migration `0001` | An append-only transition journal records versions, states, and reasons. A new migration extends the schema |
| 1 / P0: Concurrency and data conflicts | Intent uniqueness, row locking and compare-and-swap, conflicting payload detection, and checks against the frozen run and node | These boundaries remain required regression checks |
| 2 / P0: Crash, UNKNOWN, and reconciliation | Separate coordinator, fencing, heartbeat, bounded HTTP reconciliation, and an actual SIGKILL | Fixed the final guard when a new observation arrives between claim and send. An operation with an exhausted reconciliation budget no longer blocks the head of the queue |
| 2 / P0: Evidence completeness | An empty or delayed log returns UNKNOWN. Authoritative negative evidence requires the exact intent scope | Waiting, a grace period, and absent delivery evidence still cannot authorize a send |
| 3 / P1: Human review | Ownership and RBAC, CSRF, expected version, 409 conflicts, append-only decisions, and a fresh authorization check before sending | The interface confirms the exact result of a decision, stores its rationale, and displays the previous action. A version conflict requires a new explicit choice |
| 3 / P1: Late acceptance | Acceptance cancels a pending retry. An existing test shows the race that remains after the final local guard | The transition journal and new proof artifacts preserve this ordering. Exactly-once delivery still depends on provider guarantees |
| 3 / P1: Accessible, understandable review screen | Separate SSR page, masked recipients, raw codes, and desktop and mobile browser tests | Added entry from the main console under the feature flag, clearer states and next actions, and explicit freshness and refresh controls |
| 4 / P1: Observability | State counts, age of unknown outcomes, and reconciliation counts | Added an overdue threshold, local alert and metrics views, shares of currently resolved and uncertain operations, declared evidence scopes, and a time-to-first-acceptance distribution for complete new histories |
| 5 / P2: Independent observations | Real HTTP receiver with SQLite outside the application's PostgreSQL database, including requests, receipts, and a negative control | The receiver's storage remains independent. New artifacts record a verifiable sequence of events and the worker log hash |
| 5 / P2: Reproducible bundle | English README and static JSON, JUnit, and manifest from PR #17 | Added a collector for a fresh run and a standalone verifier for files, identities, counters, history, and crash, lease, and restart ordering |
| P2: KumoMTA research | Tracked as a separate investigation | The [official source review](../research/kumomta-evidence-completeness.md) documents event semantics and completeness limits without using live SMTP |
| Live email provider and mailbox | Pending | Deferred at the user's request. The local run verifies only the local contract |
| External engineer or design partner | Pending | Remains a separate external check. Community comments and likes do not establish an adoption outcome |
| Real money and payment effects | The new layer does not execute them | Outside the scope of this work. Existing subscription and billing accounting stays in place |

## Verification sources in the code

- [Models](https://github.com/Artem7898/ai-agents-platform/blob/main/src/side_effects/models.py) and [transactional services](https://github.com/Artem7898/ai-agents-platform/blob/main/src/side_effects/services.py) define immutable intent, attempts, evidence, decisions, and transition history.
- The [state machine](https://github.com/Artem7898/ai-agents-platform/blob/main/src/side_effects/state_machine.py) and [coordinator](https://github.com/Artem7898/ai-agents-platform/blob/main/src/side_effects/worker.py) cover UNKNOWN, bounded reconciliation, and the final send authorization check.
- The [local provider adapter](https://github.com/Artem7898/ai-agents-platform/blob/main/src/side_effects/providers/fake_email.py) uses an operator-configured URL, bounds responses, verifies the original key and hash, and requires explicit evidence for a negative finding.
- The [API](https://github.com/Artem7898/ai-agents-platform/blob/main/src/side_effects/api.py), [SSR page](https://github.com/Artem7898/ai-agents-platform/blob/main/src/side_effects/views.py), and [template](https://github.com/Artem7898/ai-agents-platform/blob/main/src/side_effects/templates/side_effects/review.html) enforce owner separation, safe field projections, and versioned actions.
- Regression suites cover the [services](https://github.com/Artem7898/ai-agents-platform/blob/main/tests/integration/test_side_effect_services.py), [coordinator](https://github.com/Artem7898/ai-agents-platform/blob/main/tests/integration/test_side_effect_worker.py), [API](https://github.com/Artem7898/ai-agents-platform/blob/main/tests/integration/test_side_effects_api.py), and [browser](https://github.com/Artem7898/ai-agents-platform/blob/main/tests/integration/test_side_effects_browser.py).
- The [independent crash harness](https://github.com/Artem7898/ai-agents-platform/blob/main/tests/integration/test_side_effects_crash.py) checks requests and acceptance through an independent provider as well as ORM state.
- The [additional recovery regressions](https://github.com/Artem7898/ai-agents-platform/blob/main/tests/integration/test_recovery_safety_audit.py) cover observations after claim, fairness when reconciliation reaches its limit, and append-only transitions.
- The [monitoring checks](https://github.com/Artem7898/ai-agents-platform/blob/main/tests/integration/test_recovery_monitoring.py) verify signals without sends. The [standalone verifier checks](https://github.com/Artem7898/ai-agents-platform/blob/main/tests/unit/test_effects_evidence_verifier.py) reject damaged or inconsistent bundles.

## Required checks

The names in the source audit describe requirements. The corresponding tests may
have different names.

| Requirement | Verification |
| --- | --- |
| Creating the same intent twice yields one operation | `test_duplicate_intent_concurrency_creates_one_row` |
| A different payload for the same key is rejected before sending | `test_same_intent_different_payload_rejected_before_attempt` |
| A crash after acceptance triggers reconciliation before any resend | `test_provider_accepted_then_sigkill_reconciles_without_resending` |
| A delayed log cannot serve as negative evidence | `test_delayed_provider_lookup_never_becomes_permission_to_resend` |
| Authoritative non-acceptance permits only the reviewed retry | `test_authoritative_non_acceptance_allows_only_the_reviewed_retry` |
| Late acceptance cancels a pending retry | `test_late_acceptance_before_final_guard_prevents_an_extra_send` |
| A race after the final guard requires a provider guarantee | `test_acceptance_after_final_local_guard_needs_provider_idempotency` |
| A double-click or two reviewers yield a single authorization | `test_double_click_and_two_reviewers_queue_one_authorization` |
| An old worker cannot finish a new claim | `test_old_worker_cannot_finish_or_heartbeat_expired_claim` |
| Public results exclude payloads and secrets | `test_no_payload_or_recipient_in_audit_evidence`, `test_read_redacts_payload_recipient_and_worker_fence` |
| The provider counter detects duplicate deliveries | `test_independent_provider_negative_control_observes_two_simulated_deliveries` |

New checks also cover evidence that changes after a retry claim, queue fairness
after reconciliation is exhausted, append-only history and accurate backfill,
damaged evidence bundles, a truthful post-redirect-get banner, form preservation,
and access to the review page from the console.

| Follow-up gap addressed | Verification |
| --- | --- |
| A new observation after claim removes the basis for a retry | `test_evidence_invalidated_after_retry_claim_stops_the_final_send`, `test_invalidated_retry_does_not_reach_the_provider_transport` |
| An operation that has reached its reconciliation limit does not block new intents | `test_automatic_budget_exhaustion_after_crash_does_not_starve_new_intents` |
| Transitions are stored atomically with state and cannot be rewritten | `test_every_state_version_has_one_ordered_transition_without_payload`, `test_transition_failure_rolls_back_state_and_dispatch_attempt`, `test_transition_history_is_append_only_and_unique_per_version` |
| The migration records a baseline without inventing older history | `test_migration_imports_one_honest_baseline_without_inventing_earlier_history` |
| Passing the overdue threshold leaves state unchanged and does not trigger sending | `test_sla_boundary_is_advisory_and_preserves_operation`, `test_command_can_fail_health_gate_without_dispatching` |
| Matching hashes cannot conceal conflicting claims | `test_self_consistent_hashes_cannot_hide_false_semantic_claims` |
| The verifier runs without Django outside the checkout | `test_offline_script_runs_outside_checkout_without_django_configuration` |

## Evidence limits

The existing [PR #17 bundle](https://github.com/Artem7898/ai-agents-platform/blob/main/docs/evidence/side-effects/README.md) records the
results of a historical revision. To collect and check a fresh bundle, follow
the [reproduction guide](../recovery-evidence-demo.md). Interpret the test results
alongside their exact revision SHA and CI run.

The test receiver has independent storage. Hashes and the verifier check bundle
integrity and consistency. Author identity and external attestation require
separate verification. An attacker can alter the data and recompute an unsigned
manifest. An externally trusted digest identifies exact bytes. It cannot prove
that an actual email reached its recipient.

For existing operations, the migration records the start of available history.
Transitions before journal installation are excluded. The interface and export
must show that earlier history is incomplete.

Enabling observability, reaching the review threshold, selecting retry, and
finding no record cannot establish non-acceptance. A live provider requires its
own idempotency contract, account, tenant, and region binding, an independent
receiving mailbox, and separate pilot approval.

Metrics measure the current scope. Percentages have explicit denominators, old
baselines are excluded from duration calculations, and a declared completeness
scope by itself cannot establish journal completeness. The operator must agree
on thresholds and external alert channels. This version sends no notifications
and makes no business SLA commitment.
