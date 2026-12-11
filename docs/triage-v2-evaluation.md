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

`qwen2.5:7b` is the candidate for the supervised pilot. The benchmark describes
120 fictional scenarios rendered in Spanish, English and Russian. The three
translations of one scenario share a thread ID. Each language has 20 examples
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

For approved, anonymized customer data, use the agreed disjoint development sample
and pass `--dataset-kind customer_approved` to the collector. Independently
collected predictions still work via `--predictions` and `--metadata`. Supply
`model_version` and `inputs_sha256` in metadata for commercial qualification,
and include every attempt, retry and repair in your totals. [V2 prompt](https://github.com/Artem7898/ai-agents-platform/blob/main/src/triage/data/evaluation/prompt.json)

The qualification report checks a 300–500 ticket held-out set with at least
30 labels for each decision, including Facturación as the critical category.
Default thresholds are macro-F1 0.85, critical recall 0.95, handoff F1 0.85,
reject F1 0.85 and an invalid-output rate of at most 0.02. Override individual thresholds with the numeric JSON mapping
`TRIAGE_COMMERCIAL_PILOT_THRESHOLDS` using keys `macro_f1`,
`critical_recall`, `handoff_f1`, `reject_f1` and `invalid_output_rate`. Configure the same thresholds
for evaluation and the deployment. Perfect synthetic results and contract
fixtures cannot authorize commercial admission. Review the approved dataset
and the recorded observations before pinning the report.

To enable the guard, set `TRIAGE_COMMERCIAL_PILOT_ENABLED=true` in both web and
worker environments and supply the reviewed report path and exact byte hash in
`TRIAGE_COMMERCIAL_PILOT_QUALIFICATION_FILE` and
`TRIAGE_COMMERCIAL_PILOT_QUALIFICATION_SHA256`. The guard checks the frozen V2
graph, exact prompt, output schema, qualified runtime and model at admission.
The creation command stores the reviewed report hash. A replacement report
does not authorize dispatch or further writes for runs pinned to the old report.
Before each physical Ollama call, including transport retries and structured
response repairs, it rechecks the report and the allowlisted server's version
and tag digest. Use an operator-controlled Ollama installation and keep model
updates out of service until a new qualification is reviewed. An identity
lookup observes the provider's declarations. Continue to require a recorded
human confirmation before any destination write.

On the trusted deployment host, create the owned V2 workflow, dedicated runtime
and agent for an existing active owner and staff operator. The command checks
the pinned report and the installed model identity before writing these records.
In the deployed image use `python manage.py` directly.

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
