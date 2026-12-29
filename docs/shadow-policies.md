# Compare policies on workflow events

English · [Русский](shadow-policies-ru.md)

An operator can check how a proposed rule or budget would classify the same events as the baseline. The optional `shadow_policies` management command reads committed `RunEvent` rows in sequence order. It never advances a workflow, approves a request, dispatches a tool, contacts a model, updates a quota or writes an event. No setting enables enforcement.

## Run a comparison

Choose a run you are authorized to inspect. Put the following policy in `candidate.json` to lower the step limit to 20 and flag a second or later LLM dispatch attempt for review.

```json
{
  "limits": {"max_steps": 20},
  "rules": [
    {
      "when": [
        {"path": "type", "value": "llm.dispatched"},
        {"path": "attempt", "op": "gte", "value": 2}
      ],
      "decision": "review"
    }
  ]
}
```

Set `RUN_ID` to the run UUID and use the same Django settings and database as the application. A read-only database connection is sufficient.

```sh
python manage.py shadow_policies --run-id "$RUN_ID" --candidate candidate.json --limit 500
```

The default baseline is `{}`, which uses the run's frozen limits and no additional rules. Supply `--baseline baseline.json` to compare two files. Each file independently overrides the same frozen limits. A candidate does not inherit changes from the baseline file.

Add `--follow --poll-seconds 2` for new events, including late settlement after completion. Stop with Ctrl+C. The process loads both files once and keeps counters in memory. It drains available pages, polls every 1–60 seconds when caught up and emits JSON Lines on stdout. Restart to use different policies.

## Read the output

A page contains `mode: shadow` and a `runs` array. Each run has independent counters and a cursor. Repeat `--run-id` for up to 16 distinct runs.

| Field | Meaning |
| --- | --- |
| `processed`, `baseline`, `candidate` | Number of events on this page and decision counts for each policy |
| `changed`, `reason_only` | Different decisions, and identical decisions reached for different reason codes, counted separately |
| `differences` | First differences by sequence with event type, decision and reason per policy. Reasons identify the limit, first matching rule position or default |
| `counters` | Cumulative observations through the end of this page |
| `cursor`, `has_more` | Pass the returned `UUID:SEQUENCE` to `--run-id` to continue. `has_more` indicates an already available next page |

Use `--limit` for 1–1,000 events per run per page and `--examples` for 0–20 examples per run (default 10). A resumed process rereads earlier rows to reconstruct counters without including those rows in page totals. Use the same policies to combine pages. Missing runs, erased runs, gaps in the replayed sequence, missing required observations or more than 100,000 replayed events per run stop the comparison. Treat an interrupted report as incomplete.

## Policy format

The UTF-8 JSON file may contain up to 64 KiB. Unknown properties, duplicate keys and unsupported comparisons are rejected. Limits take priority, then the first matching rule, then `default` (initially `allow`). Decisions are `allow`, `review` and `deny`. Up to 32 ordered rules are supported. All 1–8 conditions in `when` must match. The evaluator uses workflow condition predicates with a restricted set of fields.

- Text labels include `type` (workflow events, LLM events, triage review events or `other`), `kind` on node entry and `status` on status or LLM events. Use `eq` (default), `ne`, `in` or `not_in`.
- Integers include `attempt`, `reserved_tokens`, `total_tokens` on LLM events, `duration_ms` on node failures and cumulative `steps`, `tool_calls`, `budget_tokens`, `dispatched_calls`. They also support `gt`, `gte`, `lt` and `lte`. Membership accepts 1–64 values.
- `exists`, `truthy` and `falsy` take no operand. An absent field never matches. The query selects individual metadata fields. Reports omit request content, snapshots, model text, rule operands, node names and invocation IDs.

## Scope of the estimates

| Limit | Recorded observation |
| --- | --- |
| `max_steps` | Each `node_enter` adds one step |
| `max_tool_calls` | One per direct tool node entry or reported agent `tool_call` |
| `max_tool_repairs`, `max_output_repairs` | Repair number requested at each validation failure. Old snapshots missing either limit retain zero for that limit |
| `max_tokens` | A reservation adds its estimate. A rejected reservation is checked without adding a hold. Settlement or reconciliation replaces that invocation's contribution. Unknown usage after dispatch retains the hold |

Limits use the same integer ranges as workflow definitions. Equality is allowed. Counters follow recorded events even after a simulated denial. The tool cannot infer work that a different decision would have prevented or created. A tool entry can precede a failed dispatch, and some agent calls can fail before their event. A token estimate excludes consumption predating the event ledger. Use the [usage ledger](llm-usage.md) for accounting. These projections do not reconstruct authorization, billing windows, wall-clock deadlines or physical parallelism. Human approval and current policy enforcement are unchanged.

## Incomplete evidence

Omit `--baseline` to use the snapshot. An explicitly empty path is an error. After a page fails during comparison, create a new `ShadowStream` from the last successfully returned cursor (zero for the first page). Resolve the reported data issue before continuing.

A repeated settlement must agree with the earlier total. After dispatch, reconciliation requires an actual total or explicit confirmation that nothing was sent. Incomplete or contradictory evidence stops the comparison. For new PostgreSQL writes the worker saves agent tool and validation events in the same transaction as their checkpoint. This cannot reconstruct events omitted from older histories.
