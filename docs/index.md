# AI Agents Platform documentation

Start with the repository [README](https://github.com/Artem7898/ai-agents-platform#readme) or [Russian setup guide](https://github.com/Artem7898/ai-agents-platform/blob/main/README_RU.md).

- [Operations and recovery](operations.md): release, worker, backup and recovery procedures.
- [Security roadmap audit](audits/security-roadmap-2026-12-09.md): uploaded plan, implemented controls, acceptance evidence and external prerequisites.
- [Dependency and image checks](security-dependency-checks.md): fixed packages, scans, pinned Actions and coverage limits.
- [SQL query safety](sql-query-safety.md): static gate and separate object-permission checks.
- [Operator queue and team grants](triage-operator-queue.md): stable waiting queue, explicit grants and live revocation.
- [Triage V2 and evaluation](triage-v2-evaluation.md): independent outcomes and held-out scoring without invented quality claims.
- [Local helpdesk contract](local-helpdesk-contract.md): signed, atomic and deduplicated inbound events; real vendor deferred.
- [Knowledge access](knowledge-security.md): owner-scoped search profiles and bounded responses.
- [Data retention](data-retention.md): content-free diagnostics, minimization and explicit run-content erasure.
- [Production security operations](security-operations.md): least-privilege roles, host checks and recovery rehearsal.
- [Windows 11 installation](windows-11.md): native PowerShell setup, web/worker version binding and verification limits.
- [External-operation recovery](side-effects.md): opt-in intent ledger, unknown outcomes, provider reconciliation and authorized review; fake-provider pilot only.
- [External-outcome ADR](adr/side-effect-outcome-uncertainty.md): safety invariants, evidence semantics and compatibility boundaries.
- [Recovery/evidence/UX audit](audits/recovery-evidence-ux.md): implemented items, remaining boundaries and regression references.
- [Reproduce independent recovery evidence](recovery-evidence-demo.md): a fresh local proof and offline consistency verification.
- [KumoMTA evidence research](research/kumomta-evidence-completeness.md): pinned-source findings and limits; no live MTA integration.
- [AgentOps EN/RU video guide](agentops-video-guide.md): a silent 9:34 walkthrough of the customer and legacy administrator interfaces, workflow setup and saving after human review; synthetic LLM/provider replies, with a downloadable player and English/Russian subtitles.
- Generated development API schemas: `/api/v2/docs`.
- Domain contracts: `src/agents/schemas.py`, `src/workflows/schemas.py`, `src/runs/schemas.py`.

The application provides persisted workflow execution and inspection. External effects require idempotent tools. There is no arbitrary rollback API and no verified deployment-specific latency or availability guarantee.
