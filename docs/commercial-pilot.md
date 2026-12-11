# Supervised commercial pilot

English · [Русский](commercial-pilot-ru.md)

Use Qwen 2.5 7B (`qwen2.5:7b` in Ollama) as the primary candidate for customer-support triage. Keep ticket classification and all destination writes under operator review. A validated recommendation can be confirmed, corrected, handed off or rejected. The workflow creates a receipt only after an explicit confirmation authorizes a write. A failed classification can be handed off for manual review.

## Model admission

1. Rehearse with the bundled 360 synthetic English, Russian and Spanish cases. Use a separate development set during prompt iteration. Freeze the model digest, prompt and schema before exposing the model to the held-out set.
2. Collect 300–500 representative cases approved for evaluation by the customer. Assign expected outcomes independently of the model and keep related threads in a single split. Include at least 30 examples of each category and each of the handoff and rejection outcomes. Resolve ambiguous labels before scoring.
3. Record genuine predictions from the pinned model and run the [Triage V2 evaluator](triage-v2-evaluation.md). Review per-category scores, critical-category recall, invalid outputs and separate handoff and rejection precision, recall, F1 and error counts. Agree the acceptance thresholds with the customer before scoring. Repository defaults are engineering targets for initial configuration.
4. Pin the reviewed report in the pilot environment. The opt-in gate verifies the report, thresholds, supervised workflow and live Ollama identity. Synthetic data alone cannot authorize commercial admission. Service operators should limit access to the model instance, the report file and its configuration.

Keep the previous qualified release available. Reassess after changes to the model, prompt, schema or scope of use. Review the deployment checklist in the [customer security report](commercial-pilot-security.md).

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
