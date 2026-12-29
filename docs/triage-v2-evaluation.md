# Triage V2: independent outcomes and reproducible evaluation

English · [Русский](triage-v2-evaluation-ru.md)

V1 remains registered and unchanged. A run freezes its workflow, agent and schema;
creating V2 does not rewrite a waiting V1 run. `ConfirmedCategoryV1` still means
explicit approval and does not accept `approved=false`.

V2 model output has three independent outcomes:

```json
{"outcome":"classify","category":"Facturación","reason":"Cobro duplicado."}
{"outcome":"handoff","category":null,"reason":"Faltan datos para decidir."}
{"outcome":"reject","category":null,"reason":"No contiene una solicitud válida."}
```

Every recommendation reaches human review. The model's result grants no authority
to write. V2 human decisions are explicit:

```json
{"action":"confirm","approved":true,"category":"Facturación","note":"Revisado."}
{"action":"handoff","approved":false,"category":null,"note":"Consultar al responsable."}
{"action":"reject","approved":false,"category":null,"note":"Solicitud ficticia no válida."}
```

Handoff and rejection finish the current demo run with that decision and skip the
save node. Handoff records a manual-review outcome; this release does not open a
second helpdesk queue or automatically contact anyone. Only an explicit recorded
confirmation can reach `save_ticket_classification_v2`; the tool rechecks the
owned run, frozen tool identity, saved model result and saved human input. An
operator can explicitly classify a recommendation the model handed off. The
versioned local receipt retains both the original recommendation and the final
decision. The destination rejects a non-confirming V2 submission even if a caller
bypasses the graph. V1 receipt payloads keep their original representation.

To create a fresh V2 demo with a real, already installed Ollama model:

```sh
uv run --frozen python manage.py triage_demo seed \
  --operator artem --base-url http://127.0.0.1:11435/v1 \
  --model qwen2.5:3b --schema-version 2 \
  --output deploy/triage/reports/v2-seed
```

Use an existing active operator, an allowed configured endpoint, a fresh output
directory and `DEMO_TRIAGE_ENABLED=true`. The seed command probes the **V2** JSON
schema against the exact model digest before enabling its runtime. Start and
review through the normal console; V2 start minimizes its allowed ticket fields
and masks recognized email/phone values before persisting the new run. Frozen V1
input/history is not rewritten. This masking is a limited aid, not a complete PII
classification or customer consent mechanism. The existing process-kill proof
command remains explicitly V1-only; it does not claim a V2 inference proof.

## Revised prompt decision policy

The revised V2 prompt keeps the same outcomes, categories and output schema.
It prioritizes the action the requester actually needs. Read the subject, body
and object of the request together. A broad subject or a keyword alone cannot
settle the category. If the body clearly identifies the affected action, use it.
If the title, body or object imply incompatible actions and the intended action
is still unclear, hand the ticket off. A support request can be classified when
its destination is clear even if the operator still needs details to resolve it.

Classify a legitimate support request even when it contains promotional language.
Reject advertising, bulk solicitation or other content with no valid support
request. For `handoff`, name the missing or conflicting detail and what the
reviewer needs to confirm. A brief, actionable reason is enough. Avoid inferring
missing identifiers, account facts or requested actions. The reason is written in
Spanish and omits personal data.

Use `Facturación` when the affected action concerns a payment, charge, refund,
invoice or financial reconciliation. Classify a financial or tax document by
its function, regardless of who made the payment. A broken application or
audit-log export can be `Soporte técnico` when its affected action is technical,
even when the subject mentions billing. A blocked sign-in or credential action
belongs to `Acceso`. When the evidence cannot resolve the boundary, hand the
ticket off. The operator checks every proposed decision.

Select the revised recipe with `--prompt-revision revised` in
`collect_triage_predictions` or in `triage_demo seed --schema-version 2`. The
original `legacy` recipe remains the default. Score collected predictions with
the exact matching `--prompt-file`, either `prompt.json` or `prompt-revised.json`.

## Offline evaluation

`evaluate_triage` scores supplied predictions. It makes no LLM, helpdesk or email
requests. Labels remain separate from model input. The checked-in 12-ticket ES/EN/RU
fixture exercises the **evaluation contract**, not model quality. Its predictions
are deliberately labelled `contract_fixture`, have no model digest, no measured
token usage and no measured cost. They cannot establish a customer pilot.

```sh
mkdir -p deploy/triage/reports
uv run --frozen python manage.py evaluate_triage \
  --inputs src/triage/data/evaluation/inputs.json \
  --labels src/triage/data/evaluation/labels.json \
  --predictions src/triage/data/evaluation/fixture-predictions.json \
  --metadata src/triage/data/evaluation/fixture-metadata.json \
  --prompt-file src/triage/data/evaluation/prompt.json \
  --critical-category 'Facturación' \
  --output deploy/triage/reports/synthetic-evaluation.json
```

The output file must not exist; it is created with private permissions. Inputs are
bounded regular files. The command rejects duplicate JSON keys, nonfinite values,
missing/extra or repeated ticket IDs, invalid categories and incompatible outcomes.
It stores file digests, the schema fingerprint, application Git SHA and a dirty
source indicator. Reports contain aggregate counts and metadata, not ticket text
or model reasons. File hashes and declared model identity do not independently
attest the underlying observations.

For a real evaluation, supply customer-approved anonymized inputs with stable
`ticket_id`, `thread_id`, `language` (`es`, `en`, `ru`), `subject` and `text`.
Store labels separately as `{ticket_id: decision}`. A decision in the labels is
one of the four categories, `handoff`, or `reject`. Each prediction row contains:

```json
{
  "ticket_id":"EVAL-001",
  "output":{"outcome":"classify","category":"Facturación","reason":"Una factura."},
  "attempts":2,
  "prompt_tokens":120,
  "completion_tokens":40,
  "cost_usd":"0.0002"
}
```

Token totals and cost must include every attempt/retry. Use `null` when unknown;
unknown totals remain unknown in the report. Supply metadata with
`dataset_kind=customer_approved`, `prediction_source=model`, the exact `model`,
`model_digest` (64 hex digits, optionally `sha256:`), actual `prompt_sha256`,
`schema_version=2`, `temperature` and `max_output_tokens`. A mutable tag alone is
rejected. This validates the identity contract, not the truth of supplied data.

Use `--development-inputs development.json` to detect ticket/thread overlap with
the supplied tuning set. Missing development data is marked `not_supplied`, not
assumed disjoint. The report includes fixed-four-category macro-F1, per-category
support and recall, the six-decision confusion matrix, language-specific errors,
handoff and rejection rates and their separate precision, recall and F1,
keyword baseline, attempts/retries, known/unknown token usage and cost.
Handoff/rejection count as missed labels when the held-out label requires a
category, so escalation cannot artificially improve recall.

Optional `--operator-timings timings.json` accepts one observation per evaluated
ID: `{"ticket_id":"EVAL-001","manual_seconds":20.0,"assisted_seconds":15.0}`.
Without paired observations no operator time reduction is invented. The report
compares illustrative targets (macro-F1 0.85, critical recall 0.95 with at least 30
critical examples, median operator time reduction 25%). These thresholds require
customer agreement; synthetic results and small supports do not establish the
suggested 300–500-ticket held-out pilot, a confidence interval or production
acceptance. Independent dataset collection, true model identity, consent and
operator measurements remain external work.

## Commercial pilot model qualification

### Original synthetic comparator

`qwen2.5:7b` is the candidate for the supervised pilot. The original benchmark
describes 120 fictional scenarios rendered in Spanish, English and Russian. The
three translations of one scenario share a thread ID. Each language has 20 examples
per decision, including handoff and rejection. The original 12-ticket
fixture can serve as a disjoint development comparator. Keep the held-out cases and labels out of prompts,
tuning, and development examples. The 360 rows exercise a synthetic benchmark
with 120 underlying scenarios. Customer traffic requires a separate approved
evaluation. [Inputs](https://github.com/Artem7898/ai-agents-platform/blob/main/src/triage/data/evaluation/pilot/inputs.json) · [Labels](https://github.com/Artem7898/ai-agents-platform/blob/main/src/triage/data/evaluation/pilot/labels.json) · [Development comparator](https://github.com/Artem7898/ai-agents-platform/blob/main/src/triage/data/evaluation/inputs.json)

Collect predictions against an installed model using an Ollama URL in `LLM_ALLOWED_BASE_URLS`,
exact server version from `/api/version`, and tag digest from `/api/tags`.
Set the three shell variables from your operator-controlled installation and
keep output files in a private directory.

```sh
mkdir -p deploy/triage/reports
mkdir -m 700 deploy/triage/reports/qwen-qualification
uv run --frozen python manage.py collect_triage_predictions \
  --base-url "$PILOT_OLLAMA_URL" --model-version "$PILOT_OLLAMA_VERSION" \
  --model-digest "$PILOT_MODEL_DIGEST" \
  --inputs src/triage/data/evaluation/pilot/inputs.json \
  --output deploy/triage/reports/qwen-qualification/collected.json
uv run --frozen python manage.py evaluate_triage \
  --inputs src/triage/data/evaluation/pilot/inputs.json \
  --labels src/triage/data/evaluation/pilot/labels.json \
  --collected deploy/triage/reports/qwen-qualification/collected.json \
  --development-inputs src/triage/data/evaluation/inputs.json \
  --prompt-file src/triage/data/evaluation/prompt.json \
  --commercial-pilot --output deploy/triage/reports/qwen-qualification/report.json
```

The collector checks live model identity for each physical attempt and again before
writing the bundle. It sends bounded, contact-masked ticket text with the V2 prompt,
temperature 0 and a 512-token output cap. Labels go only to the offline scorer.
The bundle binds predictions to the exact input bytes. The collector makes one call
per case. Invalid or truncated answers count as output failures without retaining
the malformed text. A transport failure, malformed response envelope or identity
change aborts collection. Unknown costs stay unknown.

### Independent paired regression check

Build the independent synthetic holdout in a fresh directory. The command writes
`inputs.json`, `labels.json` and `manifest.json` without model calls. It excludes
the 36 previously observed TR-07 threads and all their translations. The output
contains 252 untouched rows from the original benchmark and 84 new scenarios
(48 Russian, 18 Spanish and 18 English), with 56 labels per decision across 336
rows. Keep the manifest with the reports to preserve exclusions, cohort counts
and input digests. Keep all holdout inputs and labels out of prompt tuning.

Collect fresh legacy and revised observations on the same held-out inputs, then
score both against the same labels and development comparator. Use the same
pinned Ollama installation for this prompt-only comparison.

```sh
mkdir -p deploy/triage/reports
holdout=deploy/triage/reports/independent-holdout
uv run --frozen python manage.py prepare_triage_holdout --output-dir "$holdout"

uv run --frozen python manage.py collect_triage_predictions \
  --base-url "$PILOT_OLLAMA_URL" --model-version "$PILOT_OLLAMA_VERSION" \
  --model-digest "$PILOT_MODEL_DIGEST" --prompt-revision legacy \
  --inputs "$holdout/inputs.json" --output "$holdout/legacy-collected.json"
uv run --frozen python manage.py evaluate_triage \
  --inputs "$holdout/inputs.json" --labels "$holdout/labels.json" \
  --collected "$holdout/legacy-collected.json" \
  --development-inputs src/triage/data/evaluation/inputs.json \
  --prompt-file src/triage/data/evaluation/prompt.json \
  --output "$holdout/legacy-report.json"

uv run --frozen python manage.py collect_triage_predictions \
  --base-url "$PILOT_OLLAMA_URL" --model-version "$PILOT_OLLAMA_VERSION" \
  --model-digest "$PILOT_MODEL_DIGEST" --prompt-revision revised \
  --inputs "$holdout/inputs.json" --output "$holdout/revised-collected.json"
uv run --frozen python manage.py evaluate_triage \
  --inputs "$holdout/inputs.json" --labels "$holdout/labels.json" \
  --collected "$holdout/revised-collected.json" \
  --development-inputs src/triage/data/evaluation/inputs.json \
  --prompt-file src/triage/data/evaluation/prompt-revised.json \
  --baseline-report "$holdout/legacy-report.json" \
  --commercial-pilot --output "$holdout/revised-report.json"
```

`--baseline-report` adds `baseline_comparison` to the candidate report. It checks
matching input, label and development file hashes, dataset kind, scoring scope and
format, V2 schema and fingerprint, critical category, support and held-out checks.
Both reports need model provenance. The comparison records each model, prompt and
inference recipe.
The candidate must preserve or improve macro-F1, critical recall, handoff F1 and
reject F1 and must keep the invalid-output rate at or below baseline. A decline
fails the comparison. Incompatible evidence is rejected. The synthetic comparison
is diagnostic and provides no authorization to use customer data.

### Deployment admission and rollback

Use the [paired Qwen command and processing policy](commercial-pilot.md#controlled-deployment-drill) for first deployment. Production requires `TRIAGE_COMMERCIAL_PILOT_POLICY_FILE` and `TRIAGE_COMMERCIAL_PILOT_POLICY_SHA256` for new work in addition to both report pins. Public engineering datasets are scored separately and never authorize admission.

For approved, anonymized customer data, use the agreed disjoint development sample
and pass `--dataset-kind customer_approved` to both collectors. Independently
collected predictions still work via `--predictions` and `--metadata`. Supply
`model_version` and `inputs_sha256` in metadata for commercial qualification,
and include every attempt, retry and repair in your totals. Collect or verify a
separate reviewed baseline on the same held-out corpus and score the candidate
with `--commercial-pilot --baseline-report PATH`.

The qualification report checks a 300–500 ticket held-out set with at least
30 labels for each decision, including Facturación as the critical category.
Default thresholds are macro-F1 0.85, critical recall 0.95, handoff F1 0.85,
reject F1 0.85 and an invalid-output rate of at most 0.02. Override individual thresholds with the numeric JSON mapping
`TRIAGE_COMMERCIAL_PILOT_THRESHOLDS` using keys `macro_f1`,
`critical_recall`, `handoff_f1`, `reject_f1` and `invalid_output_rate`. Configure the same thresholds
for evaluation and the deployment. Perfect synthetic results and contract
fixtures cannot authorize commercial admission. Review the approved dataset
and the recorded observations before pinning both reports. New provisioning
and admission require both the absolute checks and the paired regression check
to pass, including when using the legacy prompt. A commercial report shows the
combined result as top-level `ready_for_new_admission`. The original command
without `--baseline-report` still measures the absolute checks. Its readiness
verdict is `false`, as it is for synthetic evidence.

To enable the guard, set `TRIAGE_COMMERCIAL_PILOT_ENABLED=true` in both web and
worker environments and supply the reviewed report path and exact byte hash in
`TRIAGE_COMMERCIAL_PILOT_QUALIFICATION_FILE` and
`TRIAGE_COMMERCIAL_PILOT_QUALIFICATION_SHA256`. Supply the independently trusted
baseline using `TRIAGE_COMMERCIAL_PILOT_BASELINE_FILE` and
`TRIAGE_COMMERCIAL_PILOT_BASELINE_SHA256`. The guard recomputes the comparison
against the trusted, hash-pinned baseline and checks the frozen V2 graph, prompt,
output schema, runtime and model. The creation command stores the qualification
report hash. [Production overlay](https://github.com/Artem7898/ai-agents-platform/tree/main/deploy/production#qualify-a-commercial-triage-pilot)

Before each physical Ollama call, including transport retries and structured
response repairs, it rechecks the report and the allowlisted server's version
and tag digest. Use an operator-controlled Ollama installation. Requalify after
any change to the qualified prompt, model or digest, Ollama version, decoding,
schema, workflow, runtime configuration or acceptance policy before admitting
new work. An identity lookup observes the provider's declarations. Continue
to require a recorded human confirmation before any destination write.

Pause new intake and drain eligible work before switching qualification pins.
A replacement pin cannot dispatch or write for a run created under a different
report. During rollback, keep new intake paused and restore the prior qualified
workflow, model, report pins and matching policy in both web and worker. Keep the
admission guard active and preserve run snapshots and creation commands.
Already-authorized legacy runs can continue under their exact original valid
qualification even when that historical report predates regression comparison.
A failed or malformed comparison cannot confer authority. A run can continue only
when its original pin and authorization validate again. Never rebind an existing
run to another report.

On the trusted deployment host, create the owned V2 workflow, dedicated runtime
and agent for an existing active owner and staff operator. The command checks
the pinned report and the installed model identity before writing these records.
It selects the known prompt revision declared by the qualified report's prompt
digest. In the deployed image use `python manage.py` directly.

```sh
python manage.py provision_triage_pilot --owner "$PILOT_OWNER_USERNAME" \
  --operator "$PILOT_STAFF_USERNAME" --base-url "$PILOT_OLLAMA_URL"
```

Use the returned workflow ID to submit through the authorized workflow API
or console. The commercial queue is available with the demo disabled.
An explicit authorized human confirmation saves an idempotent local PostgreSQL
receipt with the opaque run ID, decision and category. Free-form reasons and notes
stay in erasable run content. Handoff and rejection skip the write. The demo
HTTP sink stays disabled in the production profile.
