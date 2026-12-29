# Parallel workflow branches

English · [Русский](parallel-workflows-ru.md)

A worker can overlap independent model and tool calls within one workflow run. The run still has one lease, one usage ledger and one sequence of checkpoints. The worker processes CPU-only conditions and checkpoint writes serially.

## Enable fan-out and fan-in

Choose **Max parallel nodes** in [Workflow Builder](console.md) or set `limits.max_parallel_nodes` in the workflow definition. Use an integer from 1 to 8. Missing or 1 keeps the original sequential order. Saving an edited workflow affects new runs. An existing run retains its snapshot.

For example, have one node extract the subject and another identify the language. Use two independent, read-only operations that accept the same input. A third node can combine the answers. Add the following fields to a workflow containing nodes named `start`, `subject`, `language` and `summary`. Retain any other configured limits.

```json
{
  "limits": {"max_parallel_nodes": 2},
  "edges": [
    {"source": "start", "target": "subject"},
    {"source": "start", "target": "language"},
    {"source": "subject", "target": "summary"},
    {"source": "language", "target": "summary"}
  ],
  "output_node_id": "summary"
}
```

Use `{nodes.subject.result}` and `{nodes.language.result}` in the summary node. The two requests may finish in either order. The summary runs once after both have finished. A shared successor waits for all predecessors to complete or be skipped, then runs if any incoming edge is active. If a branch can be skipped, avoid unconditional references to its missing result.

In a parallel graph, templates, condition nodes and edge predicates can read another node's output only through a direct or transitive dependency. This also applies to `llm_output_*`, `tool_result_*` and `hitl_input_*`. A reference to the entire `{nodes}` object requires a final join with every other node upstream. Distinct external writes can still conflict even when the graph has no edge between them. Declare an ordering edge when operations affect the same external resource.

## Limits, approval and recovery

- The worker selects ready nodes in definition order and executes groups no larger than the configured limit. It reevaluates readiness after the current set of groups finishes. This can leave a slot idle behind a slow request.
- Step, tool, token and elapsed-time budgets apply to the entire run. Reservations for simultaneous requests can exhaust the available quota sooner. The worker retains the same live permission checks, stable tool keys and per-call limits.
- An approval blocks its dependent nodes until the operator responds. Other independent work may finish first. Multiple pending approvals still require a specific node ID on resume.
- A retryable branch lets its peers finish. Recovery skips checkpointed results. A terminal failure cancels remaining local work in the group and prevents downstream execution. Cancelling a task cannot undo a remote request. Reconcile unknown outcomes before retrying.
- To disable concurrency for new runs, set the limit to 1. Before rolling back worker software, finish or safely cancel active parallel runs and remove non-default limits from saved definitions. Older workers reject unknown fields. No database migration is required.

### Handling interruptions

When a tool or model reports a terminal failure, queued branches stop before starting another call. The first failure remains visible. Late results cannot turn a timeout into a success. Before resuming a parallel group, the worker checks unfinished model requests against the usage ledger. A permanent refusal, an unresolved dispatch or a successful response missing from the checkpoint blocks new requests. A transient error such as HTTP 503 remains eligible for retry.

During parallel execution the worker reserves the entire validated list of tool calls in a model response before starting its first call. The same call keys retain their slots across recovery. If the group stops early, unused slots may remain reserved. Reservations do not prove that an external operation ran. Cancellation preserves the last committed graph transition.

Use `input.tool_result_lookup` to read an input field named `tool_result_lookup`. The short name belongs to the result of node `lookup` and stays absent when that node is skipped. The same rule applies to model and approval results, including restored workflows. Check older templates for such collisions before upgrading.

## Verify locally

In a test environment with PostgreSQL and the project dependencies, run the following checks. They use synthetic providers and synchronization barriers to verify concurrent requests, a single join, retry, cancellation and recovery.

```sh
python -m pytest -q tests/unit/test_parallel_graph.py tests/integration/test_graph_parallelism.py
```

Use [policy comparison](shadow-policies.md) to inspect the recorded stream without causing another dispatch.
