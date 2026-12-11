"""Timeout diagnostics through a real tool, executor, persistence and outbox."""

import asyncio
import json
import time
from datetime import timedelta

import pytest
import pytest_asyncio
from asgiref.sync import sync_to_async
from django.contrib.auth import get_user_model
from django.db import DatabaseError
from django.utils import timezone

from src.agents.tool_registry import ToolRegistry
from src.runs import persistence
from src.runs.management.commands.runworker import executor_handler
from src.runs.models import OutboxMessage, RunEvent, WorkflowRun
from src.runs.outbox import OutboxWorker, _claim
from src.runs.schemas import EventType
from src.runs.services import create_run

pytestmark = [pytest.mark.asyncio, pytest.mark.django_db(transaction=True)]
PRIVATE_ARGUMENT = "synthetic private tool payload marker"
PRIVATE_EXCEPTION = "synthetic private tool exception marker"
TOOL_DEADLINE_SECONDS = 0.05


@pytest_asyncio.fixture
async def timeout_run_factory(workflow_factory, monkeypatch):
    for attribute in ("_executors", "_definitions", "_argument_models", "_context_parameters"):
        monkeypatch.setattr(ToolRegistry, attribute, {})

    async def create(timeout_source):
        called = []
        cancelled = asyncio.Event()

        @ToolRegistry.register(description="Synthetic tool used to test timeout handling")
        async def timeout_probe(value: str) -> None:
            called.append(value)
            if timeout_source == "backend":
                raise TimeoutError(PRIVATE_EXCEPTION)
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError as exc:
                cancelled.set()
                raise asyncio.CancelledError(PRIVATE_EXCEPTION) from exc

        tool = ToolRegistry.get_specs()[0]
        owner = await get_user_model().objects.acreate(username="tool-timeout-owner")
        workflow = await workflow_factory(
            owner=owner,
            nodes=[
                {
                    "id": "measure",
                    "kind": "tool_exec",
                    "tool_id": str(tool.id),
                    "config": {"arguments": {"value": "{input.value}"}},
                }
            ],
            limits={
                "tool_timeout_seconds": TOOL_DEADLINE_SECONDS if timeout_source == "tool" else 10,
                "max_duration_seconds": 1 if timeout_source == "workflow" else 300,
            },
        )
        run = await create_run(workflow.pk, {"value": PRIVATE_ARGUMENT}, owner)
        return run, called, cancelled

    return create


async def _expire_lease(run, command):
    past = timezone.now() - timedelta(seconds=1)
    await WorkflowRun.objects.filter(pk=run.pk).aupdate(lease_expires_at=past)
    await OutboxMessage.objects.filter(pk=command.pk).aupdate(lease_expires_at=past)


@pytest.mark.parametrize("timeout_source", ["tool", "backend", "workflow"])
async def test_timeout_diagnostics_survive_unacknowledged_worker_exit(
    timeout_run_factory, timeout_source
):
    run, called, cancelled = await timeout_run_factory(timeout_source)

    async def interrupt_before_ack(topic, payload, token):
        await executor_handler(topic, payload, token)
        raise asyncio.CancelledError

    start = time.monotonic()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(
            OutboxWorker.process_next_batch(interrupt_before_ack, batch_size=1, run_ids=[run.pk]),
            timeout=5,
        )
    wall_duration_ms = (time.monotonic() - start) * 1000

    assert called == [PRIVATE_ARGUMENT]
    assert cancelled.is_set() == (timeout_source != "backend")
    await run.arefresh_from_db()
    assert run.status == "failed"
    assert run.output_data is None
    failed_status = await RunEvent.objects.aget(
        run=run, event_type=EventType.STATUS_CHANGED, payload__status="failed"
    )
    assert failed_status.payload["error"] == run.checkpoint["error"]
    failures = RunEvent.objects.filter(run=run, event_type=EventType.NODE_FAILED)
    failure = None
    if timeout_source == "workflow":
        assert not await failures.aexists()
        assert failed_status.payload["error"] == "Run time budget exceeded"
    else:
        failure = await failures.aget()
        assert failure.context_snapshot is None
        assert failure.sequence < failed_status.sequence
        assert failure.payload["node_id"] == "measure"
        assert failure.payload["error_code"] == "tool_timeout"
        assert failure.payload["tool_name"] == "timeout_probe"
        assert failure.payload["error"] == "Tool execution timed out"
        assert "Tool execution timed out" in failed_status.payload["error"]
        duration_ms = failure.payload["duration_ms"]
        assert type(duration_ms) is int
        assert 0 <= duration_ms <= wall_duration_ms + 1
        if timeout_source == "tool":
            assert duration_ms >= int(TOOL_DEADLINE_SECONDS * 1000) - 1

    diagnostics = json.dumps([failure.payload if failure else None, failed_status.payload])
    assert PRIVATE_ARGUMENT not in diagnostics
    assert PRIVATE_EXCEPTION not in diagnostics

    command = await OutboxMessage.objects.aget(run=run, topic="run_workflow")
    assert command.status == "processing" and command.attempts == 1
    assert command.execution_token is not None
    await _expire_lease(run, command)
    assert (
        await OutboxWorker.process_next_batch(executor_handler, batch_size=1, run_ids=[run.pk]) == 0
    )
    await command.arefresh_from_db()
    await run.arefresh_from_db()
    assert command.status == "completed" and command.attempts == 1
    assert run.status == "failed"
    assert run.checkpoint["error"] == failed_status.payload["error"]
    if failure is None:
        assert not await failures.aexists()
    else:
        replayed = await failures.aget()
        assert replayed.pk == failure.pk and replayed.payload == failure.payload
    assert called == [PRIVATE_ARGUMENT]


async def test_tool_timeout_failure_rolls_back_as_one_unit_and_retries_after_lease_expiry(
    timeout_run_factory, monkeypatch
):
    run, called, _ = await timeout_run_factory("tool")
    (command,) = await sync_to_async(_claim)(1, [run.pk])
    assert command.execution_token is not None
    append_event = persistence._append_locked

    def fail_to_append_terminal_status(run, event_type, payload, context_snapshot):
        if event_type == EventType.STATUS_CHANGED and payload["status"] == "failed":
            raise DatabaseError("Synthetic failure committing final run status")
        return append_event(run, event_type, payload, context_snapshot)

    with monkeypatch.context() as fault:
        fault.setattr(persistence, "_append_locked", fail_to_append_terminal_status)
        with pytest.raises(DatabaseError, match="Synthetic failure committing final run status"):
            await asyncio.wait_for(
                executor_handler(command.topic, command.payload, command.execution_token), timeout=5
            )

    await run.arefresh_from_db()
    assert run.status == "running"
    assert run.checkpoint["error"] is None
    assert not await RunEvent.objects.filter(run=run, event_type=EventType.NODE_FAILED).aexists()
    assert called == [PRIVATE_ARGUMENT]

    await _expire_lease(run, command)
    assert (
        await OutboxWorker.process_next_batch(executor_handler, batch_size=1, run_ids=[run.pk]) == 1
    )
    await run.arefresh_from_db()
    await command.arefresh_from_db()
    assert run.status == "failed"
    assert command.status == "completed" and command.attempts == 2
    assert called == [PRIVATE_ARGUMENT, PRIVATE_ARGUMENT]
    failure = await RunEvent.objects.aget(run=run, event_type=EventType.NODE_FAILED)
    assert failure.payload["error_code"] == "tool_timeout"
    assert await RunEvent.objects.filter(run=run, event_type=EventType.NODE_ENTER).acount() == 1
