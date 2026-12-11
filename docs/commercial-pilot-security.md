# Security report for commercial pilot customers

English · [Русский](commercial-pilot-security-ru.md)

**Assessment date:** 2026-12-11

**Scope:** AI Agents Platform application, supervised support triage, PostgreSQL state and the production deployment configuration. The release PR identifies the reviewed source revision and automated check results. Production acceptance depends on verification in the customer's environment.

## Controls and verification

| Area | Control | Verification |
| --- | --- | --- |
| Access | Workspace permissions distinguish financial access, membership management and platform accounting. Suspending an account revokes login credentials and invalidates previous access to queued work. A provider operation that has already been dispatched may finish. | API permission regressions, credential and session revocation tests, and worker authorization tests |
| Model data | Managed and triage model dispatch masks recognizable email addresses and phone numbers, including retry and streaming requests. Persistent records and any free-text identifiers outside these patterns need their own data minimization and retention treatment. | Provider transport and workflow tests |
| Decision integrity | The versioned V2 workflow requires an explicit operator decision before a write. Handoff and rejection produce no receipt. Registration and settlement records keep idempotency identifiers for reconciliation. | Worker, operator queue and receipt replay tests |
| Erasure | The account owner can request erasure after password confirmation. An authorized operator can preview and process the request. The workflow revokes access and erases or de-identifies eligible application records. The local report identifies blockers, retained records and separate actions for independent copies. | Account erasure and retention tests and the [retention runbook](data-retention.md) |
| Infrastructure | The production configuration uses an immutable web/worker image, restricted application database access and distinct migration credentials. The documented deployment uses a TLS proxy and authenticated private dependencies. | Production configuration checks and [production operations](security-operations.md) |
| Recovery | PostgreSQL backup and restore are rehearsed against a disposable environment. After restoring a customer backup, reconcile outstanding dispatches and reapply deletions before restoring access. | Isolated dump/restore rehearsal and [recovery instructions](operations.md) |
| Model admission | The optional admission gate checks held-out evidence for the pinned Qwen 2.5 7B model, its prompt, schema and outcome-specific acceptance targets. The feature requires operator approval on each ticket. | Gate and evaluator tests and the [pilot runbook](commercial-pilot.md) |

## Acceptance with the customer

- Identify owners for access reviews, incident response, retention and restore. Inventory the primary database, backup copies, exports, logs, email systems and any provider that can receive customer data.
- Define the allowed intake, models and recipients, network exposure, TLS certificates and key custody. Set the retention schedule and document grounds for retaining financial or contract records separately. Check that operators can carry out erasure in integrated systems and track expiry of earlier copies.
- Approve representative held-out data and outcome thresholds. Confirm the reviewed report, exact live model identity and supervised behavior in the target environment. The repository's synthetic corpus supports rehearsal.
- Exercise restore and deletion reconciliation with representative synthetic data on the intended infrastructure and record actual restore time and recovery point. Review evidence and resolve incomplete checks before granting production access.
- Use the private reporting route in the [project security policy](https://github.com/Artem7898/ai-agents-platform/blob/main/SECURITY.md). Establish escalation contacts and notification timing for the pilot agreement.
