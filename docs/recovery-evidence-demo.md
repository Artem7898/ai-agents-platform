# Reproduce recovery safety and inspect independent evidence

English · [Русский](recovery-evidence-demo-ru.md)

This walkthrough uses the platform's local synthetic HTTP provider. It does not send real email, certify an email service, or require paid-service credentials. Provider observations are stored outside the application PostgreSQL database.

A [reviewed sample bundle and validation results](https://github.com/Artem7898/ai-agents-platform/blob/main/docs/evidence/recovery-audit/README.md) are published for application revision `cc7365da400732ba22be6998a9b14d29f9b03567`. Use the commands below to generate your own fresh observations; do not treat the sample as a new run of a different revision.

The fixture accepts one logical request, withholds its HTTP response, and lets the test terminate only its own child worker with `SIGKILL`. Recovery waits for the actual persisted lease and reconciles the same operation. An independent receiver records request and receipt lists; the negative control demonstrates that it can count two simulated effects.

## Prepare the test environment

Follow the [repository checks](https://github.com/Artem7898/ai-agents-platform/blob/main/README.md#checks) to install locked Python dependencies and configure PostgreSQL. The database role must be allowed to create the isolated pytest database. Keep `DATABASE_URL` in your local environment or ignored configuration.

```sh
uv sync --frozen --all-extras
```

Use a fresh output directory outside the checkout, or an explicitly ignored evidence directory. The collector must not overwrite earlier reports.

## Collect a fresh proof

```sh
read -r -p "Fresh absolute evidence directory: " EFFECTS_PROOF_DIR
DJANGO_SETTINGS_MODULE=config.settings.test \
  uv run --frozen --all-extras python manage.py prove_effects_recovery \
  --output "$EFFECTS_PROOF_DIR" --timeout 180
```

The command runs the five provider-side recovery scenarios, records the exact Git/source identity and command, and assembles their JSON, JUnit and worker-log artifacts. It must fail rather than publishing a successful proof if a scenario fails, is skipped, changes source identity during execution, or produces inconsistent data.

The cases cover acceptance followed by a worker crash, empty/unknown delayed lookups, authoritative rejection followed by a reviewed retry, and an unsafe direct-replay negative control. A safe case containing one request is meaningful only alongside a negative control capable of observing two effects.

## Verify without starting Django

The standalone verifier uses the Python standard library and performs no database or network calls:

```sh
python scripts/verify_effects_evidence.py "$EFFECTS_PROOF_DIR"
```

If you obtained the manifest digest through a separately trusted channel, pin it:

```sh
read -r -p "Trusted manifest SHA-256: " EFFECTS_MANIFEST_SHA256
python scripts/verify_effects_evidence.py "$EFFECTS_PROOF_DIR" \
  --expected-manifest-sha256 "$EFFECTS_MANIFEST_SHA256"
```

The equivalent Django wrapper is available when the application environment is already installed:

```sh
uv run --frozen python manage.py verify_effects_evidence "$EFFECTS_PROOF_DIR"
```

The checks cover file hashes and bounded paths, case/JUnit consistency, operation/run/intent identities, the original payload hash, actual request and receipt lists, the crash/lease/restart chronology, worker-log identity and transition history. A changed counter with an unchanged request list is not a valid proof. A matching manifest alone is insufficient.

Each run generates new UUIDs, times and report hashes. Compare the invariants and source revision instead of expecting byte-identical reports from separate executions. The existing [PR #17 snapshot](https://github.com/Artem7898/ai-agents-platform/blob/main/docs/evidence/side-effects/README.md) remains historical evidence; it is not silently rewritten into a fresh run.

## Review the operator flow

Enable the optional feature only for an isolated synthetic workflow, following the [operator guide](side-effects.md). From the console's external-operations entry, inspect the human-readable state, snapshot freshness, provider evidence and allowed next steps. A decision records an authorization request; it does not directly dispatch a request.

Open two tabs on the same operation, submit one decision, then submit the old version in the other tab. The stale command must receive `409`, preserve the operator's text and display the previous choice together with the current version. It must require a new explicit choice instead of silently submitting another action. A successful banner must refer to an actual decision owned by that operator and operation. A hold must be shown as a hold, not as a queued send.

## Interpret the result

- `UNKNOWN` means acceptance and non-acceptance have not been established. A timeout, lease expiry or missing log cannot authorize a strict retry.
- Provider acceptance, next-hop delivery and reading are separate claims. This fixture proves only simulated acceptance.
- The transition journal starts with new operations. Existing operations imported by migration have an explicit history baseline; earlier events are not reconstructed from guesses.
- A final local check cannot close the distributed race before the provider receives a request. An external guarantee is needed for that interval.
- The receiver's storage is independent of application PostgreSQL. The report is still produced by the test operator; an unsigned manifest is not external attestation.

Real-provider delivery checks and review by another engineer remain separate stages. See the [audit status](audits/recovery-evidence-ux.md) and [KumoMTA evidence research](research/kumomta-evidence-completeness.md).
