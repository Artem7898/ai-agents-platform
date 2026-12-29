# Production Compose deployment

English · [Русский](README-ru.md)

This deployment runs web and worker from the same verified image. Only web is published, on host loopback behind a TLS reverse proxy. Provision the PostgreSQL database, Redis cache, TLS certificate and secret storage separately. The supplied configuration leaves local SaaS, billing, demo triage, helpdesk, external operations and the commercial triage pilot disabled.

The profile enables `LLM_MASK_CONTACTS_FOR_ALL_CALLS` so outbound model requests mask recognizable email addresses and phone numbers. Review other sensitive data and the provider's retention policy before permitting customer traffic.

The worker starts with automatic LLM reservation recovery disabled. Rehearse the [dry run, accounting checks and rollback](../../docs/llm-usage.md#recovery-after-worker-loss) on an isolated database first. To opt in, set `LLM_RECOVERY_ENABLED=true` in the deployment environment and recreate the worker. To stop automatic changes, set it to `false` and recreate the worker again.

## Prepare the deployment

- Pull or load the verified release image before startup. Use its registry digest in `APP_IMAGE`. A locally built immutable image ID is also accepted. Set `APP_RELEASE_SHA` to the verified source revision for the deployment report and console. Optionally set `APP_DEPLOYED_AT` to the recorded rollout time in ISO 8601 with a time zone. **Settings → Profile → Build information** shows this metadata and displays the rollout date in UTC.
- Create a dedicated PostgreSQL database with a migration login and a restricted application login. Set their passwords through the database provider's secret workflow. Use authenticated TLS with `sslmode=verify-full` for both URLs. Both long-lived services use the same restricted login. [PostgreSQL role provisioning](../postgres/README.md)
- Provision shared Redis on a private network with an authenticated `rediss://` URL. The profile requires certificate and hostname verification. PostgreSQL uses the CA bundle in the application image. Install any private service CA as a trusted CA in the image and retain system trust.
- Configure a TLS reverse proxy on the Docker host and restrict direct access to the application port. Replace the sample hostname and certificate paths. The proxy overwrites forwarding headers and passes only the intended hostname. Review host firewall, trusted local users and Docker network access. [Nginx example](nginx.example.conf)

Copy [`.env.example`](.env.example) to an owner-only file outside the checkout. Fill `SECRET_KEY` with a generated value of at least 50 characters, `APP_DATABASE_URL` with the application login, `REDIS_URL` with the Redis login, and the exact HTTPS hosts and origins. Values containing dotenv interpolation characters can be single-quoted. Use a secret manager in a real deployment and keep migration credentials separate from the web/worker file.

The sample uses fictitious values.

```dotenv
APP_IMAGE=registry.example.test/agents@sha256:REPLACE_WITH_VERIFIED_DIGEST
APP_DATABASE_URL='postgresql://agents_app:REPLACE_WITH_SECRET@db.example.test/agents?sslmode=verify-full'
REDIS_URL='rediss://agents_cache:REPLACE_WITH_SECRET@cache.example.test:6379/0'
ALLOWED_HOSTS='["agents.example.test"]'
CSRF_TRUSTED_ORIGINS='["https://agents.example.test"]'
```

The proxy connects to `127.0.0.1:18080` by default. If it changes, update both `APP_LOOPBACK_PORT` and the proxy. If the deployment needs per-client IP limits, set `FORWARDED_ALLOW_IPS` to the actual trusted upstream proxy source addresses as seen by Uvicorn. The empty default trusts no upstream address for client IP rewriting. Preserve app-level HTTPS forwarding through the trusted proxy.

## Migrate and start

Run from the repository root. Keep the Compose project name stable for the deployment.

```sh
agents_config="$HOME/.config/ai-agents-platform/production.env"
production() {
  docker compose --project-name ai-agents-production \
    --env-file "$agents_config" -f deploy/production/compose.yaml "$@"
}
production config --quiet
production run --rm --no-deps --pull never web python manage.py check --deploy
```

Load `DATABASE_URL` from the **migration** credential in the release process only. Use an isolated release shell so the credential is not retained in a long-lived operator environment.

```sh
(
  set -e
  : "${DATABASE_URL:?Load the migration DATABASE_URL}"
  export DATABASE_URL
  production run --rm --no-deps --pull never -e DATABASE_URL web \
    python manage.py migrate --noinput
  unset DATABASE_URL
  production up -d --no-build --pull never --wait --wait-timeout 120
)
unset DATABASE_URL
```

Verify the external HTTPS `/health/` and `/ready/` endpoints, then exercise a harmless workflow and check that the worker consumed its command. The web healthcheck exercises local database readiness. Web and worker check their role privileges and refuse to start while migrations are pending. Confirm proxy trust, Redis access, private-network rules and restore operation in the target environment. Apply reviewed configuration overlays to enable a separately qualified pilot or any external integration. [Security operations](../../docs/security-operations.md)

## Qualify a commercial triage pilot

The base deployment keeps the pilot off. After reviewing the target provider, validating the real model against the agreed thresholds and passing the paired regression check, add a deployment-specific Compose overlay. Mount the approved qualification report and its independently trusted baseline read-only for web and worker. Give the application user read access to both protected files and pin their exact byte SHA-256 values. Configure the approved model and runtime endpoint for the target deployment. [Evaluation and rollback procedure](../../docs/triage-v2-evaluation.md#deployment-admission-and-rollback)

One possible overlay is shown below. Use it only when the report and the release have been accepted for the deployment.

Production requires a third read-only file for new pilot work. Follow the [controlled deployment drill](../../docs/commercial-pilot.md#controlled-deployment-drill) before enabling intake. Keep the [disabled policy template](pilot-policy.example.json) outside any live mount. Supply the independently verified policy pin, an agreed Ollama endpoint in `LLM_ALLOWED_BASE_URLS` and both report pins to web and worker. Loopback inside a container refers to that container.

```yaml
x-approved-pilot: &approved-pilot
  environment:
    TRIAGE_COMMERCIAL_PILOT_ENABLED: "true"
    TRIAGE_COMMERCIAL_PILOT_MODEL: qwen2.5:7b
    TRIAGE_COMMERCIAL_PILOT_POLICY_FILE: /run/pilot/policy.json
    TRIAGE_COMMERCIAL_PILOT_POLICY_SHA256: ${PILOT_POLICY_SHA256:?}
    TRIAGE_COMMERCIAL_PILOT_QUALIFICATION_FILE: /run/pilot/qualification.json
    TRIAGE_COMMERCIAL_PILOT_QUALIFICATION_SHA256: ${PILOT_REPORT_SHA256:?}
    TRIAGE_COMMERCIAL_PILOT_BASELINE_FILE: /run/pilot/baseline.json
    TRIAGE_COMMERCIAL_PILOT_BASELINE_SHA256: ${PILOT_BASELINE_SHA256:?}
    TRIAGE_COMMERCIAL_PILOT_THRESHOLDS: ${PILOT_THRESHOLDS_JSON:?}
  volumes:
    - "${PILOT_POLICY_PATH:?}:/run/pilot/policy.json:ro"
    - "${PILOT_REPORT_PATH:?}:/run/pilot/qualification.json:ro"
    - "${PILOT_BASELINE_PATH:?}:/run/pilot/baseline.json:ro"
services:
  web:
    <<: *approved-pilot
  worker:
    <<: *approved-pilot
```

Add the overlay after the base Compose file and rerun the configuration and release checks. Keep both report pins and the same thresholds in both processes. A failed or stale qualification requires fresh evidence before starting new pilot work. Billing, local signup, helpdesk and external operations retain their baseline settings unless separately accepted and configured.

## Rehearse backup and restore with synthetic data

With Docker and Python 3 available, build or load the application image under test and pull the pinned PostgreSQL 16 image. Supply the local application image reference as `--app-image`. The rehearsal uses already available images and performs no image pulls.

```sh
docker pull postgres:16-bookworm@sha256:cd0e9518bda5f2ea667ff84d22795d089720c883f288e215d97ce57437e8ef37
python3 deploy/production/restore_rehearsal.py --app-image YOUR_LOCAL_APP_IMAGE
```

The script creates a disposable PostgreSQL container with an in-memory data directory and no external network. It provisions separate source and restore databases with migration and application roles, migrates the source, executes a condition workflow through the outbox worker and writes a synthetic local receipt. It runs `pg_dump` and `pg_restore`, compares retained migration history, run state, checkpoint, events, outbox and receipt, then verifies that a replay returns the same receipt. It prints a short JSON report and removes the disposable container. No live database URL, real model, customer record or external delivery is used. This validates a local logical round trip, and the elapsed time does not establish a production recovery objective.

For a deployment rehearsal, use an approved snapshot or encrypted custom-format archive and restore it into a newly provisioned private target, with web, worker and integrations disconnected. Verify migrations, ownership, role privileges and application records. Keep backup retention in the operator's approved policy, typically 30–90 days. Before using restored data, reapply recorded deletions and retention to the copy, revoke any restored credentials that must remain revoked, and reconcile external deliveries before enabling workers. Validate encryption, access, PITR, RPO and RTO on the actual deployment. [Backup and restore operations](../../docs/operations.md#postgresql-backup-and-restore)
