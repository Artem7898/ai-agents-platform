"""Exercise the scheduler with controlled I/O, including legacy persistence adapters."""

import asyncio
import uuid

import pytest
from pydantic import ValidationError

from src.agents.llm_service import LLMResponse, TokenUsage
from src.agents.schemas import AgentSpec
from src.runs.exceptions import RetryableExecutionError
from src.runs.executor import WorkflowExecutor
from src.runs.parallel import NodeBatch
from src.workflows.schemas import ExecutionLimits
from tests.unit.test_workflow_engine import MemoryPersistence, Tools, graph, tool


def parallel(nodes, edges=(), **limits):
    return graph(nodes, list(edges), limits={"max_parallel_nodes": 2, **limits})


def edge(source, target, **extras):
    return {"source": source, "target": target, **extras}


def executor(memory, tools, **extras):
    return WorkflowExecutor(memory.run.id, persistence=memory, tool_registry=tools, **extras)


@pytest.mark.parametrize("value", [0, 9, False, True, "2", 1.5, None])
def test_invalid_parallelism_is_rejected(value):
    with pytest.raises(ValidationError):
        ExecutionLimits.model_validate({"max_parallel_nodes": value})


def test_legacy_snapshot_does_not_grow_a_new_limit():
    assert ExecutionLimits().max_parallel_nodes == 1
    assert "max_parallel_nodes" not in ExecutionLimits(max_parallel_nodes=1).model_dump(mode="json")
    assert ExecutionLimits(max_parallel_nodes=8).model_dump(mode="json")["max_parallel_nodes"] == 8


@pytest.mark.parametrize(
    "path", ["nodes.a.result", "tool_result_a", "llm_output_a", "hitl_input_a", "nodes"]
)
def test_parallel_inputs_must_be_supplied_by_predecessors(path):
    source = tool("a")
    if path == "hitl_input_a":
        source = {"id": "a", "kind": "hitl_approval"}
    if path == "llm_output_a":
        source = {"id": "a", "kind": "llm_call", "agent_id": str(uuid.uuid4())}
    nodes = [source, tool("b", {"nested": [{"value": "result {" + path + "}"}]})]
    graph(nodes)  # Legacy definitions can still rely on their original order.
    with pytest.raises(ValidationError, match="dependency|final join"):
        parallel(nodes)
    parallel(nodes, [edge("a", "b")])
    rule = {"path": path, "op": "exists"}
    with pytest.raises(ValidationError, match="dependency|final join"):
        parallel([source, {"id": "b", "kind": "condition", "config": {"condition": rule}}])
    with pytest.raises(ValidationError, match="dependency|final join"):
        parallel([source, tool("x"), tool("b")], [edge("x", "b", condition=rule)])


async def test_legacy_inline_order_survives_when_a_successor_precedes_a_peer():
    nodes = [tool("root"), tool("dependent", {"value": "{nodes.root.result}"}), tool("peer")]
    memory = MemoryPersistence(graph(nodes, [edge("root", "dependent")]))
    await executor(memory, Tools()).execute()
    assert memory.run.checkpoint["completed"] == ["root", "dependent", "peer"]


class YieldingStore(MemoryPersistence):
    """Expose any overlap between a checkpoint writer and an event writer."""

    busy = False

    async def save_progress(self, *args, **kwargs):
        assert not self.busy
        self.busy = True
        try:
            await asyncio.sleep(0)
            await super().save_progress(*args, **kwargs)
        finally:
            self.busy = False

    async def append_event(self, *args, **kwargs):
        assert not self.busy
        self.busy = True
        try:
            await asyncio.sleep(0)
            await super().append_event(*args, **kwargs)
        finally:
            self.busy = False


async def test_tools_overlap_in_bounded_pairs_and_join_once_after_reverse_completion():
    names = ["one", "two", "three", "four"]
    memory = YieldingStore(
        parallel(
            [
                *(tool(name) for name in names),
                tool(
                    "join", {"value": ["{nodes." + k + ".result}" for k in names], "all": "{nodes}"}
                ),
            ],
            [edge(k, "join") for k in names],
        )
    )
    active = set()
    started = []
    released = {k: asyncio.Event() for k in names}
    both = asyncio.Event()

    class Barrier(Tools):
        async def execute(self, name, arguments, **kwargs):
            key = kwargs["execution_context"].node_id
            assert kwargs["idempotency_key"] == f"{memory.run.id}:{key}:tool"
            started.append(key)
            if key == "join":
                assert not active
                assert list(arguments["all"]) == names
                return arguments["value"]
            active.add(key)
            if len(active) == 2:
                both.set()
            try:
                await released[key].wait()
                return key
            finally:
                active.remove(key)

    async with asyncio.timeout(5), asyncio.TaskGroup() as group:
        group.create_task(executor(memory, Barrier()).execute())
        for offset in [0, 2]:
            first, second = names[offset : offset + 2]
            await both.wait()
            both.clear()
            assert active == {first, second}
            assert started == names[: offset + 2]
            assert memory.run.checkpoint["tool_calls"] == offset + 2
            released[second].set()
            while second not in memory.run.checkpoint["completed"]:
                await asyncio.sleep(0)
            assert first not in memory.run.checkpoint["completed"]
            released[first].set()
    assert started == names + ["join"]
    assert memory.run.status == "completed"
    assert memory.run.output_data["result"] == names
    assert memory.run.checkpoint["completed"] == ["two", "one", "four", "three", "join"]
    assert memory.run.checkpoint["executed_steps"] == memory.run.checkpoint["tool_calls"] == 5


@pytest.mark.parametrize("terminal", [False, True])
async def test_retry_priority_after_two_overlapping_failures(terminal):
    batch = NodeBatch()
    both = asyncio.Barrier(2)

    async def execute(node):
        await batch.dispatch(both.wait(), 0)
        if node.id == "lookup":
            raise RetryableExecutionError("knowledge", "http_503")
        if terminal:
            raise ValueError("terminal")
        raise RetryableExecutionError("llm", "http_503")

    expected = ValueError if terminal else RetryableExecutionError
    async with asyncio.timeout(5):
        with pytest.raises(expected, match="terminal" if terminal else "llm_http_503"):
            await batch.run(graph([tool("lookup"), tool("llm")]).nodes, execute)


async def test_parallel_human_decisions_and_conditional_skip_gate_the_join():
    memory = MemoryPersistence(
        parallel(
            [
                {"kind": "hitl_approval", "id": "a"},
                {"kind": "hitl_approval", "id": "b"},
                tool("inactive"),
                tool("join", {"value": ["{hitl_input_a.ok}", "{nodes.b.result.ok}"]}),
            ],
            [
                edge("a", "inactive", condition={"path": "nodes.a.result.ok", "value": False}),
                edge("inactive", "join"),
                edge("a", "join"),
                edge("b", "join"),
            ],
        )
    )
    tools = Tools()
    await executor(memory, tools).execute()
    assert memory.run.checkpoint["waiting"] == ["a", "b"]
    await executor(memory, tools).resume({"node_id": "b", "input": {"ok": False}})
    assert memory.run.status == "waiting_human" and not tools.calls
    await executor(memory, tools).resume({"node_id": "a", "input": {"ok": True}})
    assert memory.run.checkpoint["skipped"] == ["inactive"]
    assert tools.calls == [{"value": [True, False]}]
    assert memory.run.output_data["result"] == [True, False]
    assert [e["type"] for e in memory.events].count("hitl_resumed") == 2


@pytest.mark.parametrize(
    "limits, reason",
    [
        ({"max_steps": 1}, "node budget"),
        ({"max_tool_calls": 1}, "tool-call budget"),
    ],
)
async def test_budgets_are_shared_and_pending_dispatches_drained(limits, reason):
    memory = MemoryPersistence(parallel([tool("a"), tool("b"), tool("c")], **limits))
    stopped = asyncio.Event()

    class Blocking(Tools):
        async def execute(self, name, arguments, **kwargs):
            self.calls.append(kwargs["execution_context"].node_id)
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

    tools = Blocking()
    async with asyncio.timeout(4):
        await executor(memory, tools).execute()
    assert stopped.is_set()
    assert tools.calls == ["a"]
    assert memory.run.status == "failed" and reason in memory.run.checkpoint["error"]
    assert memory.run.checkpoint["tool_calls"] == 1


@pytest.mark.parametrize("timeout", [False, True])
async def test_parallel_failure_or_run_deadline_does_not_leave_background_work(timeout):
    memory = MemoryPersistence(
        parallel([tool("a"), tool("b"), tool("never")], max_duration_seconds=0.2 if timeout else 5)
    )
    stopped = set()

    class Failure(Tools):
        async def execute(self, name, arguments, **kwargs):
            key = kwargs["execution_context"].node_id
            try:
                if key == "b" and not timeout:
                    raise TimeoutError("private request")
                await asyncio.Event().wait()
            finally:
                stopped.add(key)

    async with asyncio.timeout(6):
        await executor(memory, Failure()).execute()
    assert stopped == {"a", "b"}
    assert memory.run.status == "failed"
    assert "private request" not in str(memory.run.checkpoint)
    if timeout:
        assert "time budget" in memory.run.checkpoint["error"]
    else:
        failures = [e["payload"] for e in memory.events if e["type"] == "node_failed"]
        assert len(failures) == 1 and failures[0]["node_id"] == "b"
        assert failures[0]["error_code"] == "tool_timeout"


async def test_injected_providers_share_output_allowance_and_return_in_declaration_order():
    agent_id = str(uuid.uuid4())
    nodes = [
        {"id": k, "kind": "llm_call", "agent_id": agent_id, "config": {"prompt_template": k}}
        for k in ("a", "b")
    ]
    memory = MemoryPersistence(parallel(nodes, max_tokens=15, max_output_tokens=10))
    memory.run.agent_snapshots = {
        agent_id: {
            "owner_id": None,
            "status": "active",
            "spec": AgentSpec(name="demo", model_name="fake", system_prompt="test").model_dump(
                mode="json"
            ),
        }
    }
    second = asyncio.Event()
    allowances = []

    class Provider:
        async def generate_with_tools(self, **kwargs):
            prompt = kwargs["context_history"][0].content
            maximum = kwargs["max_output_tokens"]
            allowances.append(maximum)
            if prompt == "a":
                await second.wait()
            else:
                second.set()
            return LLMResponse(content=prompt, usage=TokenUsage(total_tokens=maximum))

    async with asyncio.timeout(4):
        await executor(memory, Tools(), llm_service=Provider()).execute()
    assert allowances == [10, 5]
    assert memory.run.checkpoint["usage"]["total_tokens"] == 15
    assert memory.run.output_data == {"result": "b", "results": {"a": "a", "b": "b"}}
