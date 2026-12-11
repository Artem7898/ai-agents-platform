# Dependency and image security checks

English · [Русский](security-dependency-checks-ru.md)

The following updates were verified against official sources on December 9, 2026.

- Django 5.2.20 fixes CVE-2026-132092 and six other security issues. The application uses `django>=5.2.20,<5.3`, and `uv.lock` pins `5.2.20`. The review confirmed the old dependency was installed. Reachability of SQL injection through the platform API remains unconfirmed. [Django 5.2.20 release notes](https://github.com/django/django/blob/5.2.20/docs/releases/5.2.20.txt)
- `pip-audit` found five additional advisories for DRF `3.16.1` (`PYSEC-2026-3827`, `PYSEC-2026-3828`, `CVE-2026-114138`, `CVE-2026-114136`, and `CVE-2026-114137`). The application uses `djangorestframework>=3.18.2,<3.19`, and the lock pins `3.18.2`. That release requires Django 5.2 and changes the list serializer error format from 3.16. API regression tests verify compatibility. [DRF release notes](https://github.com/encode/django-rest-framework/blob/3.18.2/docs/community/release-notes.md)
- `npm audit` found advisory GHSA-37g9-w4hg-h9qr in transitive dependency `ws` `8.22.1`. The sole frontend lock change pins that entry to `8.23.1`, preserving the direct dependency versions. [GHSA-37g9-w4hg-h9qr](https://github.com/advisories/GHSA-37g9-w4hg-h9qr)

After the updates, local `pip-audit 2.10.1` reported **0 known issues across 101 registry pins**, and `npm audit` reported **0 advisories**. These findings reflect the databases on the scan date. Later scans can find new advisories. The inventory flags `django-nova` as a Git-pinned dependency that needs source review outside PyPI coverage. Application source also falls outside package vulnerability databases.

## Reproduce the scans

```sh
uv sync --frozen --all-extras
uv run --frozen python -m django --version
uv run --frozen python scripts/security_inventory.py --output security-reports
uvx --from pip-audit==2.10.1 pip-audit \
  --require-hashes --disable-pip --strict --progress-spinner off --desc off \
  --requirement security-reports/python-requirements.txt \
  --format json --output security-reports/python-audit.json
npm --prefix frontend audit --package-lock-only --audit-level=high --json
```

The inventory lists **every** registry pin in the lock, including extras and other platforms, and retains distribution hashes. `python-coverage.json` records the lock hash and sources outside the PyPI advisory database. The export omits URLs that could contain credentials. `--disable-pip` prevents the scanner from installing dependencies or rebuilding Git packages.

## CI and triage

The workflow runs functional checks and three independent security jobs on push and PR events, on demand, and weekly. [CI workflow](https://github.com/Artem7898/ai-agents-platform/blob/main/.github/workflows/ci.yml)

| Job | Scope | Failure condition |
| --- | --- | --- |
| `security-dependencies` | All Python registry pins via PyPI and the frontend lock via npm | Any known Python advisory, high or critical npm advisory, or data retrieval error |
| `security-secrets` | Current source tree via Trivy `0.77.0` | Secret detected or scanner error |
| `security-image` | Fresh Docker image, running web and worker, full package inventory, and OS and library advisories | Startup failure, different images, high or critical advisory including unfixed issues, scanner error, or incomplete report |

All external Actions are pinned to full, verified commit SHAs, including nested Actions used by the selected Trivy Action. Pinning limits changes caused by a moving tag. Registry access and trusted runners remain prerequisites. CI still runs functional tests, formatting and type checks, migration checks, and wheel smoke tests.

The main CI job checks the syntax boundaries of new raw SQL queries. Object authorization and human review remain separate checks. [SQL AST check](sql-query-safety.md)

CI retains reports for seven days. The secret scanner's custom template reports only the path, line, rule ID, and severity. Secret values stay out of output and artifacts. The scan covers the **current tree**. Review the Git history separately. The image scan requires a vulnerability database and treats an unavailable database as a failure.

The `image-audit` artifact includes `image-audit.json` with all severities and the full package inventory, `image-sbom.cdx.json` with the CycloneDX SBOM generated from the same report, and `runtime.json` with smoke test results. A separate step applies the HIGH/CRITICAL threshold to the full report. The artifact is uploaded even when that threshold fails the job.

A control test used temporary RSA PEM and OpenSSH Ed25519 keys to verify that the scanner detects key material and omits it from the report. Detection is heuristic. Trivy's built-in rules and exclusions can miss data, including secrets in example and test paths. Keep real keys out of fixtures and examples even when the report is empty.

A new significant finding blocks the corresponding job. The repository maintainer, `Artem7898`, assigns an owner and records the advisory ID, affected version, applicability, and remediation deadline in a protected issue tracker. Update the lock if a fix is available and rerun the full CI. An assessment of applicability requires checking reachability. This version uses **no exceptions**, blanket ignores, or automatic risk acceptance. The deployment owner must explicitly accept any risk. Submit sensitive details through a private security report and keep them out of public issues.

## One image for web and worker

```sh
docker build --pull --tag ai-agents-platform:security .
```

Set `DATABASE_URL` to an isolated PostgreSQL database and set `DJANGO_SETTINGS_MODULE=config.settings.dev_postgres`, then run the smoke test.

```sh
python scripts/container_runtime_smoke.py \
  --image ai-agents-platform:security --output security-reports/runtime.json
```

The smoke test runs on Linux with Docker host networking. It allows only loopback PostgreSQL and requires an explicit test database name (`image_smoke*`, `audit_*`, `security_*`, or `test_*`). It runs migrations only in that database. Web passes `/ready/` and the worker starts its outbox loop. PID 1 in both containers records the Django, DRF, and Python versions before starting the application. The report records the immutable image IDs and omits private database settings and application logs. Cleanup removes only containers created by the command.

The smoke test imports grpc, GCP Secret Manager, AWS SDK, OTLP gRPC, and psycopg and checks CRC32C against a known vector. The real HTTP API accepts a safe one-node condition workflow and a separate worker completes it with result `true`. Repeating the same idempotency key returns the same `run_id`. The test verifies the events and exactly one completed outbox command. Its disposable API token stays in the isolated test database and test process memory, outside the report. The test runs without LLM calls or external delivery.

## Final image contents

The first scan of the old Debian 12.15 image found **104 HIGH and 2 CRITICAL** OS advisories. A separate Debian 13 base had **54 HIGH**. Those scans used no exceptions to suppress the findings. The final runtime uses official Python 3.12 on Alpine 3.25, pinned to its OCI digest. The tested container ran Python `3.12.16`, Django `5.2.20`, and DRF `3.18.2`. Native SDK imports and the complete API → outbox → worker smoke passed on amd64. Other architectures require their own acceptance runs.

Git stays in the Debian build stage. `uv --python-platform` selects the pinned musllinux wheels for amd64 and arm64, and the final Alpine process checks their imports. Run developer commands such as `triage_demo proof` and Git provenance checks from a host checkout with Git installed. The image retains the web and worker services and regular management commands. Its base image includes CA certificates. The required `libgcc` and `libstdc++` libraries come from a separate official Node Alpine 3.25 image pinned to its OCI digest. Only three library files and their **exact upstream APK records** are copied into the runtime, with the original symlink restored. Node and npm stay in the donor image. The APK records keep the libraries visible to the OS scanner. Package versions, the source image digest, file hashes, and the symlink are recorded in `/usr/local/share/ai-agents-platform/native-runtime-provenance.json` inside the image.

The final runtime excludes `pip`, `ensurepip`, and `uv`. The smoke test checks the absence of installers, refusal to start with incomplete production settings, and successful startup in local mode.

An independent scan of the Node donor image found **22 HIGH** in its npm `tar` package. Library copying runs without those packages, and they stay outside the final runtime. The two copied OS packages had no such findings. Build and donor images stay out of application deployments and have no clean-scan claim. The final Alpine runtime scan found **0 HIGH/CRITICAL**, including unfixed advisories. A final release scans its exact image ID again and retains the full package inventory. A zero count describes findings on the database date.

On Alpine, `google-crc32c` uses its Python implementation and passes a known CRC32C vector. This checks correctness. C-extension performance requires its own measurement. The build requires no APK downloads and uses approved official container artifacts, PyPI, and Git under the existing Cloud network policy.

The actual deployment also needs production settings, TLS, database privileges, and infrastructure checks. Verify these on the target host separately from the isolated smoke test.
