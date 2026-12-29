# Supervised commercial pilot

English · [Русский](commercial-pilot-ru.md)

Use Qwen 2.5 7B (`qwen2.5:7b` in Ollama) as the primary candidate for customer-support triage. Keep ticket classification and all destination writes under operator review. A validated recommendation can be confirmed, corrected, handed off or rejected. The workflow creates a receipt only after an explicit confirmation authorizes a write. A failed classification can be handed off for manual review.

## Model admission

1. Rehearse with the bundled 360 synthetic English, Russian and Spanish cases. Use a separate development set during prompt iteration. Freeze the model digest, prompt and schema before exposing the model to the held-out set.
2. Collect 300–500 representative cases approved for evaluation by the customer. Assign expected outcomes independently of the model and keep related threads in a single split. Include at least 30 examples of each category and each of the handoff and rejection outcomes. Resolve ambiguous labels before scoring.
3. Record genuine predictions from the pinned model and run the [Triage V2 evaluator](triage-v2-evaluation.md). Review per-category scores, critical-category recall, invalid outputs and separate handoff and rejection precision, recall, F1 and error counts. Agree the acceptance thresholds with the customer before scoring. Repository defaults are engineering targets for initial configuration.
4. Pin the reviewed report in the pilot environment. The opt-in gate verifies the report, thresholds, supervised workflow and live Ollama identity. Synthetic data alone cannot authorize commercial admission. Service operators should limit access to the model instance, the report file and its configuration.

Keep the previous qualified release available. Reassess after changes to the model, prompt, schema or scope of use. Review the deployment checklist in the [customer security report](commercial-pilot-security.md).

## Controlled deployment drill

**Release decision.** Keep real customer traffic off until the data owner approves the specific cohort and use, both real model runs pass review, the operations team completes a drill on the target host and the recipient confirms the handoff. A passing test suite, a public dataset and an Ollama tag cannot establish these facts.

### Run the pinned model twice

Use the [official Ollama 0.6.5 release](https://github.com/ollama/ollama/releases/tag/v0.6.5) in an isolated, authorized environment. On a single host, run `OLLAMA_HOST=127.0.0.1:18286 ollama serve`. In a second shell use `OLLAMA_HOST=127.0.0.1:18286 ollama pull qwen2.5:7b`. Check [the native API](https://github.com/ollama/ollama/blob/v0.6.5/docs/api.md) at `/api/version` and `/api/tags`. The required Q4_K_M digest is `845dbda0ea48ed749caafd9e6037047aa19acfcfd82e704d7ca97d631a0b697e`. A moved tag or unavailable instance blocks the measurement. Keep the endpoint private. In containers use the approved internal address reachable from both services.

For a rehearsal on the application host with the locked environment active, run the following from the checkout. Keep the work directory outside Git.

```sh
umask 077
WORK="$(mktemp -d)"
export LLM_ALLOWED_BASE_URLS='["http://127.0.0.1:18286/v1"]'
export PILOT_OLLAMA_URL=http://127.0.0.1:18286/v1
python manage.py prepare_triage_holdout --output-dir "$WORK/holdout"
python manage.py qualify_pilot --base-url "$PILOT_OLLAMA_URL" \
  --inputs "$WORK/holdout/inputs.json" --labels "$WORK/holdout/labels.json" \
  --development-inputs src/triage/data/evaluation/inputs.json \
  --dataset-kind synthetic --output-dir "$WORK/paired"
```

The 336 synthetic cases cover six outcomes and exclude the previous TR-07 threads. For an independent English engineering check, take `banking_data/train.csv`, `banking_data/test.csv` and the root `LICENSE` from [PolyAI BANKING77](https://github.com/PolyAI-LDN/task-specific-datasets/tree/57ec275d8078af65b7731c2a98be812d844a6d6b) under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Place the three original files together in `$WORK/source` and run `python scripts/prepare_banking77.py --source-dir "$WORK/source" --output-dir "$WORK/bank"`. Use that directory's `inputs.json`, `labels.json`, `development_inputs.json`, a fresh output directory and `--dataset-kind public_engineering` with the same command. Keep the manifest and license with any copy. The four-category mapping of 16 original intents is derived. The 320 test and 80 development utterances have generated thread IDs. No handoff or rejection labels exist. Neither rehearsal can establish commercial readiness.

### Authorize the exact scope

1. Agree four category routes with the process owner. Name the primary reviewer, backup, separate receiving account, response deadline and escalation channel. Create the team and grant membership with [triage_access](triage-operator-queue.md). Record the team UUID and the numeric user IDs, distinct from the membership ID. In managed workspaces the recipient also needs review access.
2. Keep the signed authorization, processing agreement, queue mapping and [retention plan](data-retention.md) with the accountable parties. Record deletion and restore procedures for copies, model outputs, logs and backups. Replace identifiers with opaque values. Remove names, addresses and sensitive details before intake. Phone and email masking has limited coverage.
3. Copy [the disabled example](../deploy/production/pilot-policy.example.json) outside the checkout. Enter opaque references, timezone-aware ISO 8601 dates, owner, team, recipient, exact endpoint, version, digest and the three file SHA-256 values. Use `sha256sum` on the original files. Set `approved` to true only after actual approval. Set `TRIAGE_COMMERCIAL_PILOT_POLICY_FILE` and `TRIAGE_COMMERCIAL_PILOT_POLICY_SHA256` to the read-only policy path and its independently verified file hash. These pins enforce the declared scope. They cannot authenticate a signature or determine lawful use.
4. On the approved deployment run `qualify_pilot` with the three approved paths, a fresh output directory and `--dataset-kind customer_approved`. The command checks IDs, thread and normalized text separation, size and outcome support before collection. Every invocation collects fresh `legacy` and `revised` responses on one snapshot with temperature 0, 512 output tokens and V2. Labels stay offline. Inspect both prediction bundles privately. Exceptions during collection invalidate the pair. Preserve failed score reports for review.
5. Require macro-F1 ≥ 0.85, billing recall ≥ 0.95, handoff and rejection F1 ≥ 0.85 each, invalid rate ≤ 0.02 and no deterioration on any of the five. Inspect language-specific errors. Review `baseline.json` and `qualification.json` independently before [pinning all three files on web and worker](../deploy/production/README.md#qualify-a-commercial-triage-pilot). New production admissions require the policy. No command turns on the pilot automatically.

### Prove delivery and stop safely

Migrate first. [Provision the qualified workflow](triage-v2-evaluation.md#deployment-admission-and-rollback) with the demo off. Send four distinct approved rehearsal copies through the authorized console or API, each with just an opaque `ticket_id`, optional `subject` and `text`. Test the primary and backup reviewers. Confirm one recommendation, correct another, hand one off and reject one. Have the named recipient explicitly accept in the internal console. The two confirmations should have different PostgreSQL receipt IDs. Handoff and rejection have none. No external helpdesk receives these records.

```sh
python manage.py verify_pilot_run --owner "$PILOT_OWNER_USERNAME" \
  --confirm-run "$CONFIRM_ID" --correction-run "$CORRECTION_ID" \
  --handoff-run "$HANDOFF_ID" --reject-run "$REJECT_ID"
python manage.py check_pilot_queue --max-queue-seconds "$QUEUE_LIMIT" \
  --max-handoff-seconds "$HANDOFF_LIMIT"
```

The verifier checks a read-only PostgreSQL snapshot, operator records, metered calls, worker events, timings, acknowledgements and receipts. Keep its UUIDs private. Without `--correction-run` it accepts either type of confirmation. The command cannot attest remote inference or customer consent. Use the four-run form for release.

Poll the queue check with agreed positive limits. Route nonzero status to the on-call team. It detects overdue commands, expired leases, overdue acknowledgements and unavailable evidence. A quiet queue does not prove worker liveness. On an isolated staging copy, pause the worker, enqueue an approved test, verify the alert, resume and check the recorded queue and recommendation times under representative load. Confirm access revocation, [backup restoration](../deploy/production/README.md) and reapplication of erasures. Record actual timings and sign-off separately.

For a stop, suspend intake, stop affected workers and return to the customer's manual queue. Withdrawing the pinned policy stops subsequent governed admissions and dispatch checks. In-flight work may already have reached the provider. Reconcile pending transfers and receipts before rotating pins. Preserve the journal and additive migration, restore the previously approved image, model and matching files in both services, and repeat the drill before resuming. Never rebind a pending run to new evidence.

## Measure operator outcomes and costs

Select one pilot owner and an agreed review period. Measure active handling time in seconds, including validation and correction, for comparable manual and assisted cases. Exclude queue delay. Ask a separate reviewer to label each expected route. Collect the manual routes without showing the reviewers the model's recommendation. Record the cohort selection, sampling method, dates and exclusions alongside the aggregate report.

Give an authorized operations staff member a restricted JSON file. Each ticket needs its internal V2 `run_id`, the two active-time measurements, an expected route and the observed manual route. Use `confirm` with one of `Facturación`, `Acceso`, `Soporte técnico`, or `Otros`, and use `handoff` or `reject` with a null category. Keep ticket text, reasons, contact information and operator comments out of the measurement file.

```json
{
  "tickets": [
    {
      "run_id": "6c8ae52e-486e-4ccb-9b9e-4eeccfd0f2b6",
      "baseline_active_seconds": 300,
      "assisted_active_seconds": 150,
      "expected_decision": {"action": "confirm", "category": "Facturación"},
      "baseline_decision": {"action": "handoff", "category": null}
    }
  ],
  "economics": {
    "currency": "USD",
    "hourly_staff_cost": "36",
    "baseline_nonlabor_cost_per_ticket": "0.50",
    "assisted_nonlabor_cost_per_ticket": "0.75",
    "monthly_fixed_cost": "250",
    "setup_cost": "2000",
    "monthly_ticket_volume": 1000
  }
}
```

```bash
python manage.py triage_pilot_metrics --measurements /restricted/pilot-measurements.json \
  --owner pilot-owner --operator pilot-staff
```

The report returns aggregate JSON without run IDs. It reads assisted routes from persisted operator decisions, counts both outcome and category mismatches, and measures acceptance without changes among valid model recommendations. The CLI rejects duplicate, foreign-owner and unreviewed runs. Approved manual handoffs after model failure count toward routing and timing, with no model recommendation in the acceptance denominator. Run and retain the aggregate report before [scheduled content erasure](data-retention.md).

Measured time and route counts come from the paired cohort. The economics block is optional and uses operator-supplied inputs. Include the compute and provider cost in the assisted per-ticket amount or the incremental monthly fixed cost exactly once. Metering estimates appear separately by currency, with missing prices counted explicitly. A combined per-ticket estimate requires priced attempts in one currency and coverage of all measured tickets. Projected payback divides setup cost by positive monthly net savings. These estimates depend on the forecast volume and supplied cost assumptions.

## Expansion roadmap

| Priority | Workstream | Pilot baseline and corresponding extension |
| --- | --- | --- |
| First | Support | Classification, routing and operator approval available in V2. Establish supervised results before connecting a customer inbox. |
| First | Knowledge | Owner-scoped, bounded search is available. Add customer-approved ingestion and source attribution to drafted answers. |
| High | Email and CRM | Test local helpdesk and external-operation contracts. Add approved provider adapters, scoped credentials, drafts or reviews and outcome reconciliation. |
| High | Documents and sales | Reuse versioned structured outputs. Define reviewable extraction and qualification schemas for each customer process. |
| High | Internal IT helpdesk | Reuse the queue and handoff. Add customer taxonomy, identity integration and service-level targets. |
| Medium | Analytics, HR and retail | Start with aggregate summaries and review criteria. Add permissions, retention policies and service-specific workflows for each domain. |
