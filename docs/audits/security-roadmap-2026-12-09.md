# Security roadmap review and implementation

English · [Русский](security-roadmap-2026-12-09-ru.md)

The review took place on December 9, 2026, against `main` at commit
`1b9a7837078fb18769ed9e11ac739440848b818b`, which includes PR #18. The input
document was `ai-agents-platform-security-roadmap-ru.docx`, SHA-256
`77bd60b8d84684368cc497280c26142c469ae154d7c8f155d4b8b8ea106c26c1`.
The document supplied requirements. Verification and quality claims for this
implementation require their own measurements.

The full test run from a clean checkout of
`acf434ecfcc8a1184b951d585ee0b0c59918bb6d` passed **1,747 Python tests and 44
frontend tests**, with zero failures, errors, or skips. Ruff, Pyright, the
SQL gate, migration checks, frontend build, and isolated wheel installation
passed. The final runtime image passed running web and worker checks. The
recorded Trivy database reported **0 HIGH / 0 CRITICAL**, including unfixed
advisories. The evidence bundle contains JUnit results, the exact SHA and image
ID, dependency reports, and verification limits. [Results and hashes](https://github.com/Artem7898/ai-agents-platform/blob/main/docs/evidence/security-roadmap/README.md)

The user selected the local helpdesk contract and deferred the real provider
and sandbox. New commits are authored by Artem7898 without adding the prior
coauthor. Evidence from previous releases is preserved.

## Existing protections

The main branch already included authentication for both APIs, owner-scoped
CRUD, versioned workflow, agent, runtime, and schema snapshots, PostgreSQL
outbox, leases and fencing, human-in-the-loop (HITL), the V1 demo, and a local
idempotent sink. It also had LLM call accounting and quotas, Secret Manager
and rotation, a separate external operation ledger with `unknown` outcomes,
reconciliation, an independent test receiver, and a recovery evidence
bundle. The new connector continues to use these safeguards.

## Implementation matrix

| Requirement | Status and verified result |
| --- | --- |
| Patched Django 5.2.x | The lower bound and lock are both 5.2.20. The review verified the official release and CVE. SQL injection reachability through the API remains unconfirmed. |
| Other vulnerable dependencies | Package audits found vulnerable DRF and `ws` versions. The project updated them to DRF 3.18.2 and `ws` 8.23.1. Full CI covers compatibility. |
| Python, npm, image, and secret checks in CI | Added independent checks and reports with weekly and manual runs. External Actions pin their SHAs. The inventory identifies the Nova Git dependency as outside PyPI advisory coverage. |
| One version for web and worker | Both use one Docker image. The smoke test reads the versions from the running processes and compares image IDs. The native Windows manifest checks the source, lock, and versions. |
| Static SQL analysis | The AST gate covers raw, RawSQL, extra, and cursor.execute and rejects dynamic SQL and interpolation. It supplements code review and provides no comprehensive SQL injection analysis. |
| Apostrophes, Unicode, and other owners' records | PostgreSQL regression tests send these characters as ORM data. Lists, IDs, and events remain scoped. Allowed status filters come from a server-side set. |
| Ownership protection | Model validation prevents reassigning an already-owned Agent or Workflow. Run reads also check the frozen billing owner to account for historical drift. |
| Migration and application roles | A dry-run-first provisioner for an empty isolated database, separate roles, and a read-only inspector. Tests exercise real PostgreSQL CRUD and sequences and rejection of DDL and privilege escalation. Configuration on the target database remains pending. |
| Separate run limits | ASGI command byte and read-time limits apply before parsing. The service limits serialized JSON, and PostgreSQL locks the owner on creation to enforce shared rate and backlog limits. An idempotent replay consumes no new slot. LLM quotas remain separate. |
| Pending queue | Separate queue and history, a stable signed cursor ordered by wait time and ID, and scope selection before filtering. Fifty recent completions leave older pending entries visible. |
| Team collaboration | Explicit teams, memberships, and assignments, plus a minimal append-only decision log with the actor and hash. The worker rechecks the permission and exact input. A revoked operator cannot resume a run. |
| Handoff and rejection | V2 contracts distinguish classify/handoff/reject and confirm/handoff/reject. Only confirmation permits a local write. V1 and existing paused snapshots stay supported. |
| Model evaluation | The CLI uses separate held-out inputs, labels, and predictions. It records provenance, ES/EN/RU results, macro-F1, critical recall and support, baseline, escalations, retries, token use and cost, and paired timings. A synthetic fixture exercises the evaluator contract. Real model quality still needs measurement. |
| Helpdesk ingress | Opt-in local HMAC signatures with bounded age, uniqueness by source/event/revision, a hash, and an atomic event, run, and outbox write. An invalid signature, changed secret binding, or conflicting data prevents run creation. |
| Observation → confirmed writes | The server controls the mode and allowed tools. Enabling writes leaves an observation snapshot's permissions intact. The source and write controls take effect live. The user deferred a real vendor adapter. |
| Permissions for explicit and model-proposed tools | Both paths check the live owner, account, and agent, the frozen node, and current tool IDs. Revocation before dispatch results in zero actual requests. |
| Revocation before LLM requests | Before reserving usage and before dispatch, check the active owner and permissions for the executable frozen node. Recheck between retries. Keep any previous unresolved usage. |
| Search and response limits | Server-side profiles by owner, a separate read alias, owner_only_v1, document ID and version, byte, fragment, and timeout limits, and rejection of redirects and other owners' data. The old shared URL alone grants no access. |
| Full document-level RAG ACL | Partial coverage. The platform checks the owner scope of the response. The external index must enforce ACLs before returning fragments. A shared index and instant revocation of previously saved fragments remain unimplemented. |
| Untrusted text and permissions | React renders text as text. Narrow server-side tools and immutable context prevent prompt text from assigning privileges. Arbitrary SQL, OS, and URL tools remain outside this change. |
| Data minimization | New V2 inputs and webhooks accept allowed bounded fields and mask recognized email addresses and phone numbers before storage or model calls. Regex covers only some PII. Existing user prompts keep their original text. |
| Diagnostic logs and traces | Allowlisted metadata, removal of exception messages and locals, safe span errors, and a separate metadata-only export. Synthetic markers verify that content stays out of these channels. Authorized run and event views still carry operational data. |
| Retention | Explicit dry-run and apply modes for terminal-run content, locks, and a tombstone. Active, leased, pending, reserved, and unknown records are protected. Receipts, financial accounting, and deduplication identity are retained. |
| Erasure across all systems | Incomplete. Independent provider payloads, immutable ledgers, indexes, caches, old exports, and backups need coordinated lifecycles. The command reports `run_content_only`. |
| Production admission | Added deployment checks for shared Redis and HTTPS origins, a runtime role and version report, and a runbook. Verify TLS and proxy configuration, MFA, encryption, networking, retention, and restore RPO/RTO on the target deployment. |
| Windows 11 installation | Native PowerShell setup and startup, separate loopback Docker Desktop infrastructure, frozen dependencies, a runtime manifest, and Windows CI. Windows runner checks and manual acceptance on Windows 11 with Docker Desktop are separate. |
| Signals and incidents | Existing queue, unknown, and budget metrics remain available. A log and commands support local write suspension. Connecting external alerts and measuring a restore drill remain operational tasks. |

## Three gaps in the original roadmap

1. Macro-F1, recall, and time-saving targets require independent data, enough
   examples per class, and measurements of real operator work. A synthetic
   run cannot establish that those targets were met.
2. A real connector depends on the provider, sandbox, and idempotency contract.
   Local protocol tests verify the local contract. Verify the real service's
   guarantees separately.
3. The production checklist covers both code and deployment concerns. Verify
   MFA, encryption, backup erasure, and recovery with measured RPO and RTO
   on the deployed system.

## Verification and reproduction

Run the full suite against dedicated PostgreSQL without customer data.

```sh
uv sync --frozen --all-extras
npm --prefix frontend ci
npm --prefix frontend test
npm --prefix frontend run format:check
npm --prefix frontend run build
uv run --frozen --all-extras ruff check .
uv run --frozen --all-extras python scripts/audit_sql.py src config
uv run --frozen --all-extras pyright
uv run --frozen --all-extras python manage.py check
uv run --frozen --all-extras python manage.py makemigrations --check --dry-run
CONSOLE_BROWSER_TESTS=1 uv run --frozen --all-extras pytest --junitxml=test-results.xml
uv build --wheel
uv run --frozen --all-extras python scripts/wheel_smoke.py
```

Set `DJANGO_SETTINGS_MODULE=config.settings.test` and the dedicated test
PostgreSQL `DATABASE_URL` before running pytest. Install Chromium according
to the repository's browser instructions. The triage evidence script checks
source identity, so run the full suite after committing the reviewable source.
The Python run had 223 WhiteNoise warnings about the missing `staticfiles/`
directory in the test installation. Functional checks, browser checks, and
asset packaging passed. The acceptance bundle contains the observed counts,
SHA, and scanner results. [Acceptance bundle](https://github.com/Artem7898/ai-agents-platform/blob/main/docs/evidence/security-roadmap/README.md)

New checks live in `test_execution_security.py`, `test_local_helpdesk.py`,
`test_command_body_limit.py`, `test_knowledge_security.py`, `test_privacy_*`,
`test_database_role_boundaries.py`, `test_deployment_security_report.py`,
`test_triage_v2.py`, `test_triage_evaluation.py`, `test_sql_audit.py`, and
`test_windows_installation.py`. Existing outbox, recovery, billing, secret,
frozen-schema, and browser suites remain part of the full run.

## Upgrade procedure

1. Release one image from the verified SHA. Record its digest and the versions
   of both running processes. Before the upgrade, stop accepting new commands
   and shut down the existing workers gracefully. Keep workers on one version
   because older workers skip the new team and source authorization checks.
   Leave leases, `unknown` operations, and queue statuses under application control.
2. Take a verified backup and apply migrations `core/0001`, `triage/0002`, and
   `helpdesk/0001` using the migration role. Start web and worker from one new
   image. Verify the versions and V1 resume behavior before granting new team
   roles or enabling a source. Resume command admission after reconciliation.
3. Configure an explicit owner profile for the previous search integration.
   Verify scope and ACLs with the test search before sending restricted
   documents. [Owner search profile](../knowledge-security.md)
4. Enable local observation first. Then enable a separate source with confirmed
   writes after validation. Keep secret values out of Git and reports.
5. Run the target deployment checks and assign owners and deadlines for new
   warnings. Schedule separate acceptance for the real helpdesk, model
   evaluation sample, and external environment. [Deployment checks](../security-operations.md)

[Dependency checks](../security-dependency-checks.md) ·
[SQL safety](../sql-query-safety.md) · [Operator queue](../triage-operator-queue.md) ·
[V2 and evaluation](../triage-v2-evaluation.md) · [Helpdesk](../local-helpdesk-contract.md) ·
[Minimization and retention](../data-retention.md) · [Windows 11](../windows-11.md)
