# Operational acceptance before processing customer data

English · [Русский](security-operations-ru.md)

Use this runbook for the target deployment. Verify TLS, MFA, encryption, cloud
accounts, and backups on that deployment. Record the owners and results of the
checks below before admitting customer data.

## Data inventory and configuration

Record the organization and owner, ingress channel, allowed fields, languages,
model and revision, processing location, search provider, and helpdesk. List
PostgreSQL, runs and checkpoints, the model, search index, helpdesk, telemetry,
cache, exports, and backups separately. Every copy needs an owner, a retention
period, and a way to delete it. The test HTTP destination verifies the local
contract. A real helpdesk and email service need their own acceptance checks.

Prepare the production environment.

1. Use the same immutable image for web and worker. Record its ID or digest, Git
   SHA, `uv.lock` hash, and actual Django version in **both** processes. Run
   migrations separately with the migration credential. Give long-lived processes
   the restricted database role. [PostgreSQL roles](https://github.com/Artem7898/ai-agents-platform/blob/main/deploy/postgres/README.md)
2. Place PostgreSQL and Redis on a private network. Require TLS, restrict
   ingress, and verify volume and backup encryption and Secret Manager key access.
3. Enable MFA for privileged accounts at the chosen IdP or administrative
   access layer. Django Admin alone supplies no MFA. Verify session and key
   revocation on a real account.
4. Expose web through a TLS proxy. Enable `TRUST_PROXY_HEADERS` only when the
   proxy overwrites the header and direct access to web is blocked. Verify
   ALLOWED_HOSTS, narrow CORS and CSRF origins, secure cookies, HTTPS redirection,
   and HSTS. Agree on HSTS preload for the specific domain and subdomains before
   enabling it.
5. Use shared Redis for limits with multiple processes. Check login and API
   admission from multiple web workers, the request body limit, and token
   budgets. Verify the distributed limit directly even if requests show no errors.

Run the commands with the target deployment's credentials and keep the secret
values out of output.

```sh
uv run --frozen python manage.py check --deploy --settings=config.settings.prod
uv run --frozen python -m django --version
uv run --frozen python manage.py deployment_security_report --process-label web --fail-on-unsafe-role
# Repeat from the worker runtime or image using its application credential.
uv run --frozen python manage.py deployment_security_report --process-label worker --fail-on-unsafe-role
```

The read-only `deployment_security_report` reports actual versions, safe
configuration flags, and the privileges of the current PostgreSQL role. Database
URLs, passwords, ticket contents, and the Redis address stay out of the report.
`--fail-on-unsafe-role` rejects superuser privileges, DDL or object ownership,
CREATE or TEMP privileges, and membership in privileged roles.
`APP_RELEASE_SHA` can come from a verified release manifest and serves as an
external label. Cryptographic attestation requires separate evidence. The PID
belongs to the command itself. The operator sets `--process-label`, so use
output from each actual runtime to verify each process.

Assign every warning an owner, an applicability assessment, and a remediation
deadline. Assess access to the vulnerable code path separately from verifying
the installed package version.

## Controlled rollout of external writes

Start in observation mode with external writes disabled. Once the chosen
helpdesk sandbox is ready, verify its webhook signature, key scope,
account/tenant/region, idempotency TTL, and reconciliation method. Exercise a
duplicate event and a new ticket revision. If the response is lost, verify
the provider receipt or confirm the operation remains `unknown`. An operator's
rejection must result in zero external writes. A change to the payload, target
object, or version after approval requires a new decision.

Give the operator a way to suspend writes for the affected organization. After
revoking the permission or key, verify zero calls at the actual destination.
The UI and a shared feature flag provide no tenant-specific revocation
guarantee on their own. A future vendor adapter needs selective tenant
suspension and an acceptance test before it can go live.

## Incident recovery and reapplying deletions

Run the drill on an **isolated copy**. Restore into a separate database and keep
the restored worker disconnected from the real helpdesk until reconciliation
is complete.

1. Record when the incident started and its cause. Stop admitting new writes
   for the affected organization or connector. Revoke its write secret and
   keep a separate read-only credential for reconciliation. Use the agreed
   mechanism to stop only the affected workers while preserving queues and
   checkpoints.
2. Restore the backup or use point-in-time recovery (PITR) in a new private
   database. Use the same release, schema, encryption keys, and allowed
   endpoints. Record the recovery point and known data loss. Confirm that the
   backup can be restored with a restore test.
3. Before reconnecting search, caches, or exports, apply the agreed erasure log
   and retention policy to the restored data. Check for a synthetic marker in
   the database, index, caches, and exports. Restrict access to old backups
   until they rotate out. Delete external copies using their own procedures.
4. Reconcile unfinished external operations using their original operation or
   idempotency key and provider binding. An older outbox command can repeat
   after restore. Keep `unknown` until reconciliation provides evidence. A
   replacement run can create a second external write.
5. Restore an approved active workflow using its saved version. Exercise a
   rejected decision, competing decisions, and a revoked operator. Send a safe
   control request from each process.
6. Record the actual RTO and RPO, the results of erasure and reconciliation,
   and who authorized reopening. Restore the write credential and admission
   after reconciliation, then monitor actual receipts. An exactly-once claim
   requires evidence beyond one local run.

## Signals and quality

Set up external alerts and an on-call owner for the age of the oldest waiting
ticket, age of `unknown` operations, expired leases, authorization failures,
and budget overruns. `monitor_effects --format json|prometheus` supplies local,
read-only signals. Configure the notifications separately. Crossing the
overdue threshold leaves retry authorization unchanged.

Before automating customer decisions, agree on an independent sample, a
baseline, macro-F1 and critical recall by language, the human handoff rate,
and cost including retries. Measure operator time during their work. The
roadmap's 0.85, 0.95, and 25% targets are acceptance criteria for the pilot.
Measure the platform against them. Keep a weak category in manual mode. The
backend team, operations team, data owner, and support lead sign off on
admission.
