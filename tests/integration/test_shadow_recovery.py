"""Verify the recorded workflow and usage evidence after interrupted work."""

import json
from io import StringIO

import pytest
from asgiref.sync import sync_to_async
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test.utils import CaptureQueriesContext

from src.runs.models import RunEvent, WorkflowRun
from src.runs.services import create_run
from src.usage.services import budget_tokens_for_run, reconcile
from tests.integration import test_outbox_transport_retry as provider
from tests.integration.test_parallel_recovery import interrupt_after

http = provider.http
owner = provider.owner
start = provider.start


def report(tmp_path, run_id, candidate, *extra):
    path = tmp_path / "candidate.json"
    path.write_text(json.dumps(candidate))
    out = StringIO()
    with CaptureQueriesContext(connection) as sql:
        call_command(
            "shadow_policies", "--candidate", str(path), "--run-id", str(run_id), *extra, stdout=out
        )
    for query in sql:
        statement = query["sql"].lstrip()
        assert statement.startswith("SELECT") or (
            statement.startswith("DECLARE") and " FOR SELECT " in statement
        ), statement.split()[0]
    assert "synthetic-private" not in out.getvalue()
    return [json.loads(line)["runs"][0] for line in out.getvalue().splitlines()]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("parallel", [1, 2])
@pytest.mark.parametrize("lose_lease", [False, True])
@pytest.mark.parametrize(
    "boundary,limit,expected",
    [
        ("output_repairs", "max_output_repairs", "output_validation_failed"),
        ("repairs", "max_tool_repairs", "tool_validation_failed"),
        ("next_call", "max_tool_calls", "tool_call"),
    ],
)
async def test_committed_action_survives_lease_loss(
    agent_factory,
    owner,
    workflow_factory,
    settings,
    http,
    tmp_path,
    parallel,
    lose_lease,
    boundary,
    limit,
    expected,
):
    structured = boundary == "output_repairs"
    agent = await agent_factory(
        owner=owner,
        model_name="model",
        tool_ids=[] if structured else [provider.tool_id("search_knowledge_base")],
    )
    node = {"id": "ask", "kind": "llm_call", "agent_id": str(agent.pk)}
    if structured:
        node["output_schema"] = {"id": "ticket_classification", "version": 2}
        bad = provider.completion("synthetic-private")
        final = provider.completion('{"outcome":"classify","category":"Acceso","reason":"Acceso."}')
    else:
        bad = provider.completion(
            calls=[provider.query("q", "not-json" if boundary == "repairs" else None)]
        )
        final = provider.completion()
    flow = await workflow_factory(
        owner=owner,
        nodes=[
            node,
            {
                "id": "peer",
                "kind": "condition",
                "config": {"condition": {"path": "input.prompt", "op": "exists"}},
            },
        ],
        edges=[],
        output_node_id="ask",
        limits={"max_parallel_nodes": parallel, "max_output_tokens": 10, limit: 1},
    )
    run = await create_run(flow.pk, {"prompt": "synthetic-private"}, owner)
    route = http.post(provider.MODEL).mock(side_effect=[bad, final])
    search = http.post(provider.SEARCH).mock(return_value=provider.search_ok(owner))

    def committed(row):
        return row.checkpoint.get("node_states", {}).get("ask", {}).get(boundary) == 1

    with interrupt_after(WorkflowRun, run, settings, http, committed, lose_lease):
        command = await provider.work(run)
    if lose_lease:
        assert command.status == "processing" and committed(run)
        command = await provider.work(run)
    assert command.status == "completed" and command.attempts == 1 + int(lose_lease)
    assert run.status == "completed"
    assert route.call_count == 2 and search.call_count == int(boundary == "next_call")
    if boundary == "next_call":
        assert run.checkpoint["tool_calls"] == 1
    else:
        assert committed(run)
    events = [e async for e in run.event_records.order_by("sequence")]
    assert [e.sequence for e in events] == list(range(1, len(events) + 1))
    (page,) = await sync_to_async(report)(tmp_path, run.pk, {"limits": {limit: 0}})
    assert page["processed"] == len(events)
    assert page["counters"]["budget_tokens"] == 20
    assert page["counters"]["dispatched_calls"] == 2
    assert page["counters"]["steps"] == 2
    assert (
        sum(e.event_type == expected for e in events),
        page["changed"],
        page["candidate"]["deny"],
    ) == (1, 1, 1)
    assert page["differences"][0]["candidate"]["reason"] == limit


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "damage",
    ["none", "missing_review_total", "conflicting_review", "not_sent", "not_sent_missing_key"],
)
async def test_real_ledger_unknown_then_reviewed(start, http, tmp_path, damage):
    run = await start()
    route = http.post(provider.MODEL).mock(
        side_effect=[provider.failure(503), provider.completion("synthetic-private")]
    )
    await provider.work(run)
    first, second = await provider.calls(run)
    assert first.reservation_active and second.total_tokens == 10
    (before,) = await sync_to_async(report)(tmp_path, run.pk, {})
    assert before["counters"]["budget_tokens"] == first.reserved_tokens + 10
    not_sent = damage.startswith("not_sent")
    if not_sent:
        await reconcile(first.pk, not_sent=True)
    else:
        await reconcile(first.pk, total_tokens=17)
    actual = await sync_to_async(budget_tokens_for_run)(run.pk)
    assert actual == (10 if not_sent else 27)
    event = await run.event_records.aget(event_type="llm.reconciled")
    assert event.payload["status"] == ("cancelled" if not_sent else "failed")
    assert event.payload["total_tokens"] == (None if not_sent else 17)
    assert route.call_count == 2
    candidate = {"limits": {"max_tokens": 26}}
    if damage in ("none", "not_sent"):
        (page,) = await sync_to_async(report)(tmp_path, before["cursor"], candidate)
        assert page["processed"] == 1
        assert page["changed"] == page["candidate"]["deny"] == int(not not_sent)
        assert page["counters"]["budget_tokens"] == actual
        assert route.call_count == 2
        return
    # Deliberately simulate an incomplete or inconsistent archived journal.
    if damage in ("missing_review_total", "not_sent_missing_key"):
        del event.payload["total_tokens"]
        await event.asave(update_fields=["payload"])
    else:
        await RunEvent.objects.acreate(
            run=run,
            sequence=event.sequence + 1,
            event_type="llm.reconciled",
            payload={**event.payload, "total_tokens": 7},
        )
    with pytest.raises(CommandError):
        await sync_to_async(report)(tmp_path, before["cursor"], candidate)
