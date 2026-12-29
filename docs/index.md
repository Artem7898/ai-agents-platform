# AI Agents Platform documentation

English · [Русский](index-ru.md)

English is the primary language. Each guide links to its Russian translation.
See the [project README](https://github.com/Artem7898/ai-agents-platform#readme)
for local setup and API examples.

## Guest demo

**Launch the demo on GitHub Pages** · [English](https://artem7898.github.io/ai-agents-platform/#lang=en) · [Español](https://artem7898.github.io/ai-agents-platform/#lang=es) · [Русский](https://artem7898.github.io/ai-agents-platform/#lang=ru)

- [Run a synthetic ticket](console.md#interactive-platform-demo) and play the two-minute video with English, Spanish or Russian subtitles.
- [Check recovery and evidence](guest-review.md) after a lost response. Compare the dispatch count before and after reloading.
- [Host the demo over HTTPS](sandbox-hosting.md) and keep the database-backed exercises private.

## Setup and operations

- [Browser console](console.md) covers the UI, permissions and local development.
- [Video tutorial](agentops-video-guide.md) walks through the customer and administrator interfaces with English and Russian subtitles.
- [Windows 11 installation](windows-11.md) covers native PowerShell setup and web/worker verification.
- [Operations and recovery](operations.md) covers releases, migrations, workers, backups and recovery.
- [Portable GGUF pilot](cloud-gguf.md) covers model artifacts and validation for the local and cloud deployments.

## Security and privacy

- [Security policy](https://github.com/Artem7898/ai-agents-platform/blob/main/SECURITY.md) explains private vulnerability reporting and supported versions.
- [Security roadmap audit](audits/security-roadmap-2026-12-09.md) records implemented controls, acceptance evidence and external prerequisites.
- [Dependency and image checks](security-dependency-checks.md) covers pinned components, scans and their scope.
- [Production security operations](security-operations.md) covers database roles, host configuration and recovery rehearsal.
- [Commercial pilot security report](commercial-pilot-security.md) covers the customer-facing control review and acceptance checks.
- [SQL query safety](sql-query-safety.md) covers the static SQL check and database object permissions.
- [Knowledge access](knowledge-security.md) covers owner-scoped search profiles and bounded responses.
- [Data retention](data-retention.md) covers diagnostics without user content, minimization and run-content erasure.
- [Secret management](secret-manager.md) covers supported backends and key rotation.
- [Security roadmap evidence](https://github.com/Artem7898/ai-agents-platform/blob/main/docs/evidence/security-roadmap/README.md) collects the verification reports and checksums.

## Models, workflows and usage

- [LLM runtimes](llm-runtimes.md) covers endpoint, model and credential configuration.
- [Provider connections](provider-connections.md) covers BYOK, model catalog and fallback.
- [Schema-first tools](schema-first-tools.md) covers registered tools, validation and bounded repairs.
- [Structured results](structured-results.md) covers output schemas and persisted results.
- [LLM usage and quotas](llm-usage.md) covers metering, quotas and reconciliation.
- [Parallel workflows](parallel-workflows.md) explains bounded fan-out, joins, approval and recovery.
- [Policy comparison](shadow-policies.md) compares candidate rules and limits against committed workflow events.

## Accounts and billing

- [Local SaaS and trials](local-saas.md) covers local onboarding, invitations, workspace roles and trial limits.
- [Subscriptions and overage](subscriptions-billing.md) covers periods, invoices and metering.
- [Local commercial plan audit](audits/local-commercial-plan-2026-12-10.md) records implementation and verification.

## Triage and external operations

- [Supervised commercial pilot](commercial-pilot.md) covers model admission and how to measure operator and financial outcomes.
- [Ticket triage demo](triage-demo.md) walks through the demo and worker-crash proof.
- [Operator queue and team grants](triage-operator-queue.md) covers stable queues, explicit grants and live revocation.
- [Triage V2 and evaluation](triage-v2-evaluation.md) covers independent outcomes and evaluation on held-out data.
- [Local helpdesk contract](local-helpdesk-contract.md) covers signed inbound events, atomic writes and deduplication.
- [External-operation recovery](side-effects.md) covers the opt-in synthetic-provider pilot, unknown outcomes and operator reconciliation.
- [External-outcome ADR](adr/side-effect-outcome-uncertainty.md) records safety and compatibility decisions.
- [Recovery, evidence and UX audit](audits/recovery-evidence-ux.md) records implemented items, regressions and remaining limits.
- [Reproduce independent recovery evidence](recovery-evidence-demo.md) covers the local proof and offline verifier.
- [Recovery audit evidence](https://github.com/Artem7898/ai-agents-platform/blob/main/docs/evidence/recovery-audit/README.md) and [external-operation evidence](https://github.com/Artem7898/ai-agents-platform/blob/main/docs/evidence/side-effects/README.md) contain the published verification bundles.
- [KumoMTA evidence research](research/kumomta-evidence-completeness.md) records findings from a pinned source revision.

The development server exposes generated API schemas at `/api/v2/docs`.
Domain contracts live in `src/agents/schemas.py`, `src/workflows/schemas.py`
and `src/runs/schemas.py`.

The platform persists workflow execution and its inspection data. External
effects require idempotent tools. Each deployment must validate its own
latency and availability. External effects have no general rollback API.
