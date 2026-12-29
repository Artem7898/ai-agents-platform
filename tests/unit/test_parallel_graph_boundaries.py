"""Edge cases for parallel input ordering, cancellation, and shared budgets."""

import asyncio
from uuid import uuid4

import pytest
from pydantic import ValidationError

from src.runs.exceptions import RetryableExecutionError
from src.runs.parallel import NodeBatch
from tests.unit.test_parallel_graph import edge, executor, parallel
from tests.unit.test_workflow_engine import MemoryPersistence, Tools, tool


@pytest.mark.parametrize("kind", ["llm", "tool"])
def test_peer_read_inside_second_placeholder(kind):
    template = "Valid {input.topic} then {nodes.a.result}"
    target = (
        tool("b", {"query": template})
        if kind == "tool"
        else {
            "id": "b",
            "kind": "llm_call",
            "agent_id": str(uuid4()),
            "config": {"prompt_template": template},
        }
    )
    with pytest.raises(ValidationError):
        parallel([tool("a"), target])
    parallel(
        [tool("a"), tool("intermediate"), target],
        [edge("a", "intermediate"), edge("intermediate", "b")],
    )


async def test_skip_propagation_and_parallel_join():
    cond = {
        "id": "gate",
        "kind": "condition",
        "config": {"condition": {"path": "input.flag", "op": "truthy"}},
    }
    workflow = parallel(
        [cond, tool("x"), tool("skip"), tool("child"), tool("join", {"value": "ok"})],
        [
            edge("gate", "skip", condition=True),
            edge("skip", "child"),
            edge("child", "join"),
            edge("x", "join"),
        ],
    )
    mem = MemoryPersistence(workflow, {"flag": False})
    await executor(mem, Tools()).execute()
    assert mem.run.status == "completed" and mem.run.output_data["result"] == "ok"
    assert mem.run.checkpoint["skipped"] == ["skip", "child"]


async def test_internal_cancellation_is_not_success():
    async def cancelled(node):
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await NodeBatch().run(parallel([tool("a"), tool("b")]).nodes, cancelled)


async def test_adapters_uncancelling_during_cleanup_cannot_continue():
    batch = NodeBatch()
    sent = []
    wait = asyncio.Event()

    async def pending():
        wait.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            asyncio.current_task().uncancel()

    async def branch(node):
        if node.id == "a":
            await batch.dispatch(pending(), 0)
            sent.append("late")
        else:
            assert wait.is_set()
            raise ValueError("stop")

    with pytest.raises(ValueError, match="stop"):
        await asyncio.wait_for(batch.run(parallel([tool("a"), tool("b")]).nodes, branch), 3)
    assert sent == []


async def test_second_cancel_cannot_stop_an_active_cleanup():
    batch = NodeBatch()
    cleanup_started = asyncio.Event()
    settled = []

    async def wait_for_peer(name):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            if name == "first":
                await cleanup_started.wait()
            else:
                cleanup_started.set()
                for _ in range(3):
                    await asyncio.sleep(0)
                settled.append(name)
            raise

    async def branch(node):
        if node.id == "last":
            raise ValueError("terminal")
        await batch.dispatch(wait_for_peer(node.id), 0)

    nodes = parallel([tool("first"), tool("second"), tool("last")], max_parallel_nodes=3).nodes
    with pytest.raises(ValueError, match="terminal"):
        await asyncio.wait_for(batch.run(nodes, branch), 5)
    assert settled == ["second"]


@pytest.mark.parametrize("budget,terminal", [(1, True), (2, False)])
async def test_retry_after_peer_settlement(budget, terminal, monkeypatch):
    workflow = parallel([tool("a"), tool("b")], max_tokens=budget)
    mem = MemoryPersistence(workflow)
    worker = executor(mem, Tools())

    async def run(node):
        if node.id == "a":
            raise RetryableExecutionError("llm", "http_503")
        worker.checkpoint.usage["budget_tokens"] = 1
        return "committed"

    monkeypatch.setattr(worker, "_handle_tool_exec", run)
    decisions = []
    original = worker._save_retry

    async def record(error):
        decisions.append(tuple(worker.checkpoint.completed))
        await original(error)

    monkeypatch.setattr(worker, "_save_retry", record)
    if terminal:
        await worker.execute()
        assert mem.run.status == "failed" and "budget" in mem.run.checkpoint["error"]
    else:
        with pytest.raises(RetryableExecutionError):
            await worker.execute()
    assert decisions == [("b",)]


async def test_distinguish_extra_holds_from_metered_work():
    workflow = parallel([tool("a"), tool("b")])
    mem = MemoryPersistence(workflow)
    engine = executor(mem, Tools())
    engine._metered = True
    batch = NodeBatch()
    engine._batch = batch

    async def request():
        assert batch.held_tokens == 0
        return "ok"

    async def go(node):
        assert await engine._dispatch(request(), 20) == "ok"

    await batch.run(workflow.nodes, go)
