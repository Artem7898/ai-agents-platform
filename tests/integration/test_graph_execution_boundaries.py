"""Independent synthetic regression probes. No provider or tool writes."""

import asyncio
import json

import pytest

from src.agents.tool_context import ToolExecutionContext
from src.agents.tool_registry import ToolRegistry
from src.runs.services import create_run
from tests.integration import test_outbox_transport_retry as fixtures
from tests.integration.test_outbox_transport_retry import MODEL, work
from tests.integration.test_tool_repair import completion, tool_call

pytestmark = [pytest.mark.asyncio, pytest.mark.django_db(transaction=True)]
http = fixtures.http
owner = fixtures.owner


@pytest.mark.parametrize("parallel,cap", [(1, 3), (2, 4), (2, 3)])
async def test_multi_tool_admission_is_per_response(
    owner, agent_factory, workflow_factory, http, settings, monkeypatch, parallel, cap
):
    """Two valid two-call responses should not compete for a partially held budget."""
    settings.LLM_TRANSPORT_MAX_RETRIES = 0
    for attr in ("_executors", "_definitions", "_argument_models", "_context_parameters"):
        monkeypatch.setattr(ToolRegistry, attr, {})
    dispatches = []
    first = asyncio.Event()
    release = asyncio.Event()

    @ToolRegistry.register(description="Only observe entry into a synthetic tool")
    async def observed(value: int, context: ToolExecutionContext) -> int:
        dispatches.append((context.node_id, value))
        if context.node_id == "a" and value == 1:
            first.set()
            if parallel > 1:
                await release.wait()
        if context.node_id == "b" and value == 2:
            release.set()
        return value

    tool = next(spec for spec in ToolRegistry.get_specs() if spec.name == "observed")
    agent = await agent_factory(owner=owner, model_name="model", tool_ids=[str(tool.id)])
    flow = await workflow_factory(
        owner=owner,
        nodes=[
            {
                "id": name,
                "kind": "llm_call",
                "agent_id": str(agent.pk),
                "config": {"prompt_template": name},
            }
            for name in ("a", "b")
        ],
        edges=[],
        limits={"max_parallel_nodes": parallel, "max_tool_calls": cap, "max_output_tokens": 10},
    )
    run = await create_run(flow.pk, {}, owner)

    async def respond(request):
        message = json.loads(request.content)["messages"][-1]
        if message["role"] == "tool":
            return completion()
        name = message["content"]
        if name == "b":
            await first.wait()
        return completion(tool_call(f"{name}1", {"value": 1}), tool_call(f"{name}2", {"value": 2}))

    http.post(MODEL).mock(side_effect=respond)
    async with asyncio.timeout(15):
        await work(run)
    assert run.status == ("completed" if cap == 4 else "failed"), run.checkpoint
    if cap == 3:
        assert "tool-call budget" in run.checkpoint["error"]
    assert run.checkpoint["tool_calls"] <= cap
    assert dispatches
    admitted = {branch for branch, _ in dispatches}
    assert len(admitted) * 2 <= cap, (dispatches, run.checkpoint["reserved_tool_calls"])


def condition(name, path="input.enabled", op="truthy"):
    return {"id": name, "kind": "condition", "config": {"condition": {"path": path, "op": op}}}


@pytest.mark.parametrize(
    "boundary",
    ["control", "node_enter", "node_exit", "hitl_waiting", "node_skipped", "hitl_resumed"],
)
async def test_checkpoint_and_journal_agree_on_owner_cancel(
    owner, workflow_factory, http, monkeypatch, boundary
):
    from src.runs import persistence
    from src.runs.services import enqueue_resume, request_cancel

    flow = await workflow_factory(
        owner=owner,
        nodes=[condition("gate"), {"id": "approval", "kind": "hitl_approval"}, condition("unused")],
        edges=[{"source": "gate", "target": "unused", "condition": False}],
        limits={"max_parallel_nodes": 2},
    )
    run = await create_run(flow.pk, {"enabled": True}, owner)
    original = persistence.save_progress
    fired = []

    async def save_after_cancel(*args, **kwargs):
        event = kwargs.get("node_event")
        if not fired and (
            (event and event[0].value == boundary)
            or (kwargs.get("resumed_node_id") and boundary == "hitl_resumed")
        ):
            fired.append(boundary)
            await request_cancel(run.pk, owner)
        await original(*args, **kwargs)

    monkeypatch.setattr(persistence, "save_progress", save_after_cancel)
    await work(run)
    if boundary == "hitl_resumed":
        await enqueue_resume(run.pk, {"node_id": "approval", "input": {"choice": "yes"}}, owner)
        await work(run)
    if boundary == "control":
        await request_cancel(run.pk, owner)
        await run.arefresh_from_db()
    else:
        assert fired == [boundary]
    assert run.status == "cancelled"
    cp = run.checkpoint
    observed = [
        (e.event_type, e.payload.get("node_id"))
        async for e in run.event_records.order_by("sequence")
    ]

    def nodes(kind):
        return sorted(n for k, n in observed if k == kind)

    assert cp["executed_steps"] == len(nodes("node_enter")), observed
    assert sorted(cp["human_inputs"]) == nodes("hitl_resumed"), observed
    assert sorted(cp["completed"]) == nodes("node_exit"), observed
    assert sorted(cp["skipped"]) == nodes("node_skipped"), observed
    assert sorted(cp["waiting"]) == sorted(
        set(nodes("hitl_waiting")) - set(nodes("hitl_resumed"))
    ), observed


@pytest.mark.parametrize(
    "parallel,field",
    [(2, "nodes.optional.result"), (1, "tool_result_optional"), (2, "tool_result_optional")],
)
async def test_optional_alias_means_node_output_if_input_shares_name(
    owner, workflow_factory, http, parallel, field
):
    flow = await workflow_factory(
        owner=owner,
        nodes=[
            condition("gate"),
            condition("active"),
            {
                "id": "optional",
                "kind": "tool_exec",
                "tool_id": fixtures.tool_id("search_knowledge_base"),
                "config": {"arguments": {"query": "synthetic"}},
            },
            condition("join", field, "exists"),
        ],
        edges=[
            {"source": "gate", "target": "optional", "condition": False},
            {"source": "active", "target": "join"},
            {"source": "optional", "target": "join"},
        ],
        limits={"max_parallel_nodes": parallel},
        output_node_id="join",
    )
    run = await create_run(flow.pk, {"enabled": True, "tool_result_optional": "input-only"}, owner)
    await work(run)
    assert run.status == "completed"
    assert run.checkpoint["skipped"] == ["optional"] and run.checkpoint["tool_calls"] == 0
    assert run.output_data == {"result": False}


@pytest.mark.parametrize("peers", [0, 1])
@pytest.mark.parametrize("timeout,swallow", [("tool", False), ("tool", True), ("run", True)])
async def test_timeout_remains_terminal_if_adapter_returns_during_cleanup(
    owner, workflow_factory, http, monkeypatch, peers, timeout, swallow
):
    for attr in ("_executors", "_definitions", "_argument_models", "_context_parameters"):
        monkeypatch.setattr(ToolRegistry, attr, {})
    cancelled = asyncio.Event()

    @ToolRegistry.register(description="Synthetic adapter with configurable cleanup")
    async def cleanup_probe(value: str) -> str:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            if swallow:
                return "late"
            raise

    spec = next(s for s in ToolRegistry.get_specs() if s.name == "cleanup_probe")
    nodes = [
        {
            "id": "slow",
            "kind": "tool_exec",
            "tool_id": str(spec.id),
            "config": {"arguments": {"value": "synthetic"}},
        }
    ]
    if peers:
        nodes.append(condition("peer"))
    flow = await workflow_factory(
        owner=owner,
        nodes=[*nodes, condition("join")],
        edges=[{"source": n["id"], "target": "join"} for n in nodes],
        limits={
            "max_parallel_nodes": 2,
            "max_duration_seconds": 0.8 if timeout == "run" else 20,
            "tool_timeout_seconds": 0.05 if timeout == "tool" else 20,
        },
    )
    run = await create_run(flow.pk, {"enabled": True}, owner)
    async with asyncio.timeout(10):
        await work(run)
    assert cancelled.is_set()
    assert run.status == "failed", (run.status, run.checkpoint["completed"])
    assert not await run.event_records.filter(payload__node_id="join").aexists()
    if timeout == "tool":
        event = await run.event_records.aget(event_type="node_failed")
        assert event.payload["error_code"] == "tool_timeout"
    else:
        assert "time budget" in run.checkpoint["error"]
