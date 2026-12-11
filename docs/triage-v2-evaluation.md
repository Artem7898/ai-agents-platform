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
Store labels separately as `{ticket_id: category}`. Each prediction row contains:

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
support and recall, confusion matrix, language-specific errors, handoff/rejection
rates, keyword baseline, attempts/retries, known/unknown token usage and cost.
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
