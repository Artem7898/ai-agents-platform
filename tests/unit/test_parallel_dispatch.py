"""Parallel I/O must respect terminal failures, shared budgets and tool timing."""

import asyncio
from types import SimpleNamespace

import pytest

from src.agents.llm_service import LLMResponse, TokenUsage
from src.agents.schemas import AgentSpec, ToolCall
from src.runs import executor as scheduler
from src.runs.parallel import NodeBatch
from tests.unit.test_parallel_graph import executor, parallel
from tests.unit.test_workflow_engine import TOOL_ID, MemoryPersistence, Tools, tool


def with_agent(*, sibling, **limits):
    agent = AgentSpec(name="demo", model_name="fake", system_prompt="test", tool_ids=[TOOL_ID])

    def ask(name):
        return {
            "id": name,
            "kind": "llm_call",
            "agent_id": str(agent.id),
            "config": {"prompt_template": name},
        }

    memory = MemoryPersistence(parallel([ask("first"), sibling or ask("second")], **limits))
    memory.run.agent_snapshots = {
        str(agent.id): {"owner_id": None, "status": "active", "spec": agent.model_dump(mode="json")}
    }
    return memory


async def test_terminal_failure_fences_an_adapter_that_returns_after_cancellation():
    memory = with_agent(sibling=tool("peer"))
    started = asyncio.Event()
    calls = []

    class Provider:
        async def generate_with_tools(self, **kwargs):
            calls.append("model")
            if calls == ["model"]:
                return LLMResponse(
                    tool_calls=[ToolCall(id=k, name="echo", arguments={}) for k in ("one", "two")],
                    usage=TokenUsage(total_tokens=1),
                )
            return LLMResponse(content="unexpected")

    class Adapter(Tools):
        async def execute(self, name, arguments, **kwargs):
            call = kwargs["execution_context"].tool_call_id
            if call == "tool":
                await started.wait()
                raise TimeoutError()
            calls.append(call)
            if call == "one":
                started.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    calls.append("cleanup")
            return "ok"

    async with asyncio.timeout(5):
        await executor(memory, Adapter(), llm_service=Provider()).execute()
    assert calls == ["model", "one", "cleanup"]
    assert memory.run.status == "failed"
    (failure,) = [e["payload"] for e in memory.events if e["type"] == "node_failed"]
    assert (failure["node_id"], failure["error_code"]) == ("peer", "tool_timeout")


@pytest.mark.parametrize("reported", [5, None])
async def test_unknown_usage_does_not_charge_a_siblings_allowance_twice(reported):
    memory = with_agent(sibling=None, max_tokens=15, max_output_tokens=10)
    second = asyncio.Event()
    allowances = []

    class Provider:
        async def generate_with_tools(self, **kwargs):
            name = kwargs["context_history"][0].content
            allowances.append(kwargs["max_output_tokens"])
            if name == "first":
                await second.wait()
                return LLMResponse(content=name)
            second.set()
            return LLMResponse(content=name, usage=TokenUsage(total_tokens=reported))

    async with asyncio.timeout(5):
        await executor(memory, Tools(), llm_service=Provider()).execute()
    assert allowances == [10, 5]
    assert memory.run.status == "completed"
    usage = memory.run.checkpoint["usage"]
    assert usage["budget_tokens"] == 15
    assert usage["total_tokens"] == (reported or 0)
    assert usage["unknown_calls"] == (2 if reported is None else 1)


async def test_tool_timeout_duration_excludes_waiting_for_a_peer_checkpoint(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(scheduler, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    writing = asyncio.Event()
    timed_out = asyncio.Event()

    class Store(MemoryPersistence):
        async def save_progress(self, *args, **kwargs):
            states = kwargs["checkpoint"]["node_states"]
            if states.get("peer", {}).get("done") and not writing.is_set():
                writing.set()
                await timed_out.wait()
                clock[0] += 2  # The writer stays busy after the tool stopped.
            await super().save_progress(*args, **kwargs)

    class Adapter(Tools):
        async def execute(self, name, arguments, **kwargs):
            if kwargs["execution_context"].node_id == "slow":
                await writing.wait()
                clock[0] += 0.125
                timed_out.set()
                raise TimeoutError()
            return "ok"

    memory = Store(parallel([tool("slow"), tool("peer")]))
    async with asyncio.timeout(5):
        await executor(memory, Adapter()).execute()
    (failure,) = [e["payload"] for e in memory.events if e["type"] == "node_failed"]
    assert (failure["node_id"], failure["error_code"]) == ("slow", "tool_timeout")
    assert failure["duration_ms"] == 125


async def test_terminal_error_does_not_cancel_an_in_progress_settlement_twice():
    batch = NodeBatch()
    settling = asyncio.Event()
    release = asyncio.Event()
    settled = []

    async def request():
        task = asyncio.current_task()
        assert task
        task.cancel()
        try:
            await asyncio.sleep(0)
        except asyncio.CancelledError:
            settling.set()
            await release.wait()
            settled.append(True)
            raise

    async def branch(node):
        if node.id == "first":
            await batch.dispatch(request(), 0)
            return
        await settling.wait()
        release.set()
        raise ValueError("terminal")

    nodes = parallel([tool("first"), tool("second")]).nodes
    with pytest.raises(ValueError, match="terminal"):
        await asyncio.wait_for(batch.run(nodes, branch), 3)
    assert settled == [True]
