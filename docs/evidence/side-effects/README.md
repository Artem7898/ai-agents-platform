# External-operation recovery verification

Application revision: [`0ab6edc44ff147621e746859e8dfc9e518420ac8`](https://github.com/Artem7898/ai-agents-platform/commit/0ab6edc44ff147621e746859e8dfc9e518420ac8).

The application bytes in this revision passed **1291 PostgreSQL tests**, including **198 new side-effect tests**, with all browser checks enabled and no skips. The frontend passed 38 tests, its build/typecheck and formatting. Ruff, Pyright, Django checks, migration consistency and isolated wheel base/cloud-extra/opt-in imports also passed. [Verification summary](verification.json), [pytest results](pytest-results.xml), [file hashes](manifest.json).

The [five failure scenarios](crash-proof.json) observe a separate synthetic HTTP provider. Its requests and simulated deliveries are committed to SQLite outside the worker and application PostgreSQL. They are not real email deliveries or evidence about an external email service.

| Scenario | Provider send requests | Provider lookups | Simulated deliveries |
| --- | ---: | ---: | ---: |
| Accepted, worker SIGKILL, lease expiry, recovery | 1 | 1 | 1 |
| Empty delayed lookup, queued retry, late acceptance | 1 | 3 | 1 |
| Unknown delayed lookup, queued reconciliation, late acceptance | 1 | 3 | 1 |
| Authoritative rejection, reviewed retry | 2 | 1 | 1 |
| Negative control: direct replay without provider deduplication | 2 | 0 | 2 |

The crash case records process return code `-9`, the original operation/run/intent identities and actual lease expiry. Tests do not rewrite application statuses or lease timestamps to make recovery appear successful. The negative control confirms that the independent receiver can actually count duplicates.

## Reproduce

Use the repository's locked Python environment and a PostgreSQL test role allowed to create its test database. Build the frontend and install Chromium using the [normal checks](../../../README.md#checks), then run:

```sh
CONSOLE_BROWSER_TESTS=1 DJANGO_SETTINGS_MODULE=config.settings.test \
  uv run --frozen --all-extras pytest -q --junitxml=pytest-results.xml
```

For the provider-side crash observations alone:

```sh
DJANGO_SETTINGS_MODULE=config.settings.test \
  uv run --frozen --all-extras pytest -q tests/integration/test_side_effects_crash.py
```

The test creates isolated fictional users, workflows and recipients, starts its own local provider, and kills only its own child worker. Per-scenario JSON and worker logs are written to the pytest temporary directory. UUIDs, timings and hashes of newly generated reports will differ between runs. No real email credentials are needed.

## Limits

The feature remains disabled by default, and the old workflow outbox, executor, triage, billing and React source are unchanged. Provider acceptance is distinct from delivery and reading. The remaining race between a final local check and a provider request requires a provider guarantee to close; this package does not claim universal exactly-once effects. See the [operator guide](../../side-effects.md) and [ADR](../../adr/side-effect-outcome-uncertainty.md).
