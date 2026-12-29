"""Known terminal error must stop fresh local I/O, even if a peer is checkpointing."""

import asyncio

import pytest

from src.agents.tool_registry import ToolRegistry
from src.runs import persistence
from src.runs.services import create_run
from tests.integration import test_outbox_transport_retry as fixtures
from tests.integration.test_outbox_transport_retry import work

pytestmark = [pytest.mark.asyncio, pytest.mark.django_db(transaction=True)]
http = fixtures.http
owner = fixtures.owner


@pytest.mark.parametrize(
    "boundary,width",
    [
        ("immediate", 1),
        ("immediate", 2),
        ("immediate", 4),
        ("immediate", 8),
        ("node_enter", 2),
        ("before_authorization", 2),
    ],
)
async def test_terminal_result_during_peer_checkpoint_prevents_fresh_dispatch(
    owner, workflow_factory, http, monkeypatch, boundary, width
):
    for attr in ("_executors", "_definitions", "_argument_models", "_context_parameters"):
        monkeypatch.setattr(ToolRegistry, attr, {})
    in_write = asyncio.Event()
    failed = asyncio.Event()
    steps = []

    @ToolRegistry.register(description="Append a synthetic marker")
    async def stamp(name: str) -> str:
        steps.append("start:" + name)
        if name == "a":
            if boundary != "immediate":
                await in_write.wait()
            steps.append("timeout:a")
            failed.set()
            raise TimeoutError
        return "ok"

    spec = ToolRegistry.get_specs()[0]
    flow = await workflow_factory(
        owner=owner,
        nodes=[
            {
                "id": k,
                "kind": "tool_exec",
                "tool_id": str(spec.id),
                "config": {"arguments": {"name": k}},
            }
            for k in "abcdefghi"[: width + 1]
        ],
        edges=[],
        limits={"max_parallel_nodes": width},
    )
    run = await create_run(flow.pk, {}, owner)
    original = persistence.save_progress

    async def paused(*args, **kwargs):
        await original(*args, **kwargs)
        event = kwargs.get("node_event")
        if not in_write.is_set() and (
            (boundary == "node_enter" and event and event[1]["node_id"] == "b")
            or (
                boundary == "before_authorization"
                and "b:tool" in kwargs["checkpoint"]["reserved_tool_calls"]
            )
        ):
            steps.append("write:b")
            in_write.set()
            await failed.wait()
            await asyncio.sleep(0)
            steps.append("release:b")

    if boundary != "immediate":
        monkeypatch.setattr(persistence, "save_progress", paused)
    async with asyncio.timeout(10):
        await work(run)
    assert run.status == "failed"
    failure = await run.event_records.aget(event_type="node_failed")
    assert (failure.payload["node_id"], failure.payload["error_code"]) == ("a", "tool_timeout")
    assert "start:" + "abcdefghi"[width] not in steps, steps
    assert [s for s in steps if s.startswith("start:")] == ["start:a"], str(steps)


@pytest.mark.parametrize("limit", ["control", "max_tool_calls", "max_steps"])
async def test_record_first_tool_timeout_if_peer_budget_is_exhausted(
    owner, workflow_factory, http, monkeypatch, limit
):
    for attr in ("_executors", "_definitions", "_argument_models", "_context_parameters"):
        monkeypatch.setattr(ToolRegistry, attr, {})
    steps = []

    @ToolRegistry.register(description="A terminal timeout")
    async def observe(name: str) -> str:
        steps.append(name)
        if name == "a":
            raise TimeoutError
        return "ok"

    limits = {"max_parallel_nodes": 2}
    if limit != "control":
        limits[limit] = 1
    spec = ToolRegistry.get_specs()[0]
    flow = await workflow_factory(
        owner=owner,
        nodes=[
            {
                "id": k,
                "kind": "tool_exec",
                "tool_id": str(spec.id),
                "config": {"arguments": {"name": k}},
            }
            for k in ("a", "b")
        ],
        edges=[],
        limits=limits,
    )
    run = await create_run(flow.pk, {}, owner)
    await work(run)
    assert run.status == "failed" and steps[0] == "a"
    errors = [e.payload async for e in run.event_records.filter(event_type="node_failed")]
    assert any(e["node_id"] == "a" and e.get("error_code") == "tool_timeout" for e in errors), (
        steps,
        errors,
        run.checkpoint["error"],
    )
