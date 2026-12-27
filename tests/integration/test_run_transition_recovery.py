"""A new outbox owner must observe each durable transition as a single unit."""

import json

import pytest
from django.db import DatabaseError, transaction

from src.agents.tool_registry import ToolRegistry
from src.runs import persistence
from src.runs.services import enqueue_resume
from tests.integration import test_outbox_transport_retry as transport
from tests.integration.test_outbox_transport_retry import MODEL, calls, completion, query, work

http = transport.http
owner = transport.owner
start = transport.start
pytestmark = [pytest.mark.asyncio, pytest.mark.django_db(transaction=True)]


def expire_after_commit(monkeypatch, http, settings, matches):
    """Lose the lease on the *first* commit containing the specified event."""
    append = persistence._append_locked

    def observe(run, event_type, payload, context_snapshot):
        event = append(run, event_type, payload, context_snapshot)
        if matches(event_type, payload):
            transaction.on_commit(lambda: http.advance(settings.OUTBOX_LEASE_SECONDS + 1))
        return event

    monkeypatch.setattr(persistence, "_append_locked", observe)


@pytest.mark.parametrize("limit", [0, 1])
@pytest.mark.parametrize("interrupt", [False, True])
async def test_exhausted_tool_repairs_are_terminal_after_lease_loss(
    start, http, settings, monkeypatch, limit, interrupt
):
    run = await start(tools=["search_knowledge_base"], max_tool_calls=2, max_tool_repairs=limit)
    model = http.post(MODEL).mock(
        side_effect=[
            *[completion(calls=[query(f"bad-{i}", "not-json")]) for i in range(limit + 1)],
            completion("unexpected additional request"),
        ]
    )
    if interrupt:
        expire_after_commit(
            monkeypatch,
            http,
            settings,
            lambda kind, data: kind == "tool_validation_failed" and not data["will_retry"],
        )
    command = await work(run)
    assert command.status == ("processing" if interrupt else "completed")
    assert run.status == "failed"
    assert run.checkpoint["node_states"]["ask"]["rounds"] == limit + 1
    assert model.call_count == limit + 1
    assert (await work(run)).status == "completed"

    events = [e async for e in run.event_records.all()]
    assert [e.event_type for e in events[-3:]] == [
        "tool_validation_failed",
        "node_failed",
        "status_changed",
    ]
    assert events[-3].payload["repair_count"] == limit
    assert events[-3].payload["will_retry"] is False
    assert "repair budget exhausted" in events[-2].payload["error"]
    assert events[-1].payload["status"] == run.status == "failed"
    assert model.call_count == limit + 1
    assert sorted(x.logical_call for x in await calls(run)) == list(range(limit + 1))


@pytest.mark.parametrize("via_model", [False, True])
@pytest.mark.parametrize("interrupt", [False, True])
async def test_unknown_tool_outcome_is_never_redispatched_after_diagnosis(
    start, http, settings, monkeypatch, via_model, interrupt
):
    for name in ("_executors", "_definitions", "_argument_models", "_context_parameters"):
        monkeypatch.setattr(ToolRegistry, name, {})
    attempted = []

    @ToolRegistry.register(description="Synthetic operation losing its reply")
    async def write_record(value: str) -> None:
        attempted.append(value)
        raise DatabaseError("private synthetic exception")

    arguments = {"value": "synthetic"}
    if via_model:
        run = await start(tools=["write_record"])
        call = query("record", json.dumps(arguments))
        call["function"]["name"] = "write_record"
        http.post(MODEL).mock(return_value=completion(calls=[call]))
    else:
        run = await start(tool=("write_record", arguments))
    if interrupt:
        expire_after_commit(
            monkeypatch,
            http,
            settings,
            lambda kind, data: kind == "node_failed" and data["error"] == "tool_outcome_unknown",
        )
    command = await work(run)
    assert command.status == ("processing" if interrupt else "completed")
    assert run.status == "failed"
    assert attempted == ["synthetic"]
    assert (await work(run)).status == "completed"

    failure = await run.event_records.aget(event_type="node_failed")
    assert failure.payload == {"node_id": "ask", "error": "tool_outcome_unknown"}
    terminal = await run.event_records.aget(event_type="status_changed", payload__status="failed")
    assert terminal.sequence == failure.sequence + 1
    assert (
        terminal.payload["error"]
        == run.checkpoint["error"]
        == "Node ask failed: tool_outcome_unknown"
    )
    assert run.status == "failed" and attempted == ["synthetic"]
    assert len(await calls(run)) == int(via_model)


@pytest.mark.parametrize("interruption", ["none", "after_commit", "before_commit"])
async def test_approval_and_history_commit_together(
    start, owner, http, settings, monkeypatch, interruption
):
    run = await start(approval=True)
    model = http.post(MODEL).mock(return_value=completion())
    await work(run)
    assert run.status == "waiting_human"
    decision = {"node_id": "review", "input": {"approved": True}}
    await enqueue_resume(run.pk, decision, owner)
    with monkeypatch.context() as fault:
        if interruption == "after_commit":
            expire_after_commit(
                fault,
                http,
                settings,
                lambda kind, data: kind == "status_changed" and data["status"] == "running",
            )
        elif interruption == "before_commit":
            append = persistence._append_locked

            def fail_on_exit(run, event_type, payload, context_snapshot):
                if event_type == "node_exit" and payload["node_id"] == "review":
                    raise DatabaseError("synthetic unavailable journal")
                return append(run, event_type, payload, context_snapshot)

            fault.setattr(persistence, "_append_locked", fail_on_exit)
        await work(run)
    command = await run.commands.aget(topic="resume_workflow")
    if interruption == "after_commit":
        assert command.status == "processing"
        assert run.status == "running" and "review" in run.checkpoint["completed"]
        assert model.call_count == 0
        await work(run)
    elif interruption == "before_commit":
        assert command.status == "pending"
        assert run.status == "waiting_human"
        assert not run.checkpoint["human_inputs"]
        assert not await run.event_records.filter(event_type="hitl_resumed").aexists()
        http.advance(2)
        await work(run)
    assert run.status == "completed" and model.call_count == 1
    assert run.checkpoint["human_inputs"] == {"review": {"approved": True}}
    history = [e async for e in run.event_records.filter(payload__node_id="review")]
    assert [e.event_type for e in history] == [
        "node_enter",
        "hitl_waiting",
        "hitl_resumed",
        "node_exit",
    ]
    assert history[-2].context_snapshot is None
    assert history[-1].context_snapshot["hitl_input_review"] == {"approved": True}
    assert "ask" not in history[-1].context_snapshot["nodes"]
