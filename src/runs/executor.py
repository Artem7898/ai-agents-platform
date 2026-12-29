"""Durable, deterministic DAG execution.

The worker owns the run lease. This executor saves progress after every node
and before tool dispatch, and passes the fencing token to every write. Nodes
run in dependency order, optionally overlapping independent external calls.
Tool backends must honour the supplied idempotency key for
side effects that can be redelivered after a process crash.
"""

import asyncio
import copy
import json
import math
import re
import time
import uuid
from collections.abc import Awaitable, Collection
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, Protocol

import structlog
from django.db import DatabaseError

from src.agents.knowledge import KnowledgeTransportError
from src.agents.llm_service import (
    LLMService,
    StructuredOutputValidationError,
    ToolResponseValidationError,
)
from src.agents.schemas import AgentSpec, ChatMessage, MessageRole, ToolCall
from src.agents.tool_access import _dispatch_lease
from src.agents.tool_context import ToolExecutionContext
from src.agents.tool_registry import ToolArgumentsValidationError, ToolRegistry
from src.runs.exceptions import CancellationRequested, ExecutionLeaseLost, RetryableExecutionError
from src.runs.parallel import NodeBatch
from src.runs.schemas import EventType, ResumeRequest, RunCheckpoint, RunStatus
from src.trials.contracts import TrialPolicyHold
from src.usage.transport import ProviderTransportError
from src.workflows.schemas import (
    TEMPLATE,
    ConditionPredicate,
    NodeKind,
    WorkflowEdgeSpec,
    WorkflowNodeSpec,
    WorkflowSpec,
    result_alias,
)

log = structlog.get_logger()
_MISSING = object()
_TERMINAL = {RunStatus.COMPLETED.value, RunStatus.FAILED.value, RunStatus.CANCELLED.value}


class RunPersistence(Protocol):
    def load_run(self, run_id: uuid.UUID) -> Awaitable[Any]: ...

    def append_event(
        self,
        run_id: uuid.UUID,
        event_type: str,
        payload: dict[str, Any],
        context_snapshot: dict[str, Any] | None = None,
        *,
        execution_token: uuid.UUID | None = None,
    ) -> Awaitable[Any]: ...

    def save_progress(
        self,
        run_id: uuid.UUID,
        *,
        status: str,
        checkpoint: dict[str, Any],
        output_data: dict[str, Any] | None = None,
        execution_token: uuid.UUID | None = None,
    ) -> Awaitable[Any]: ...


class WorkflowExecutionError(Exception):
    """A deterministic workflow/configuration/budget error."""


class WorkflowNodeFailure(WorkflowExecutionError):
    """Terminal diagnosis that must commit together with the failed checkpoint."""

    def __init__(
        self, node_id: str, message: str, *, tool_validation_failure: dict[str, Any] | None = None
    ):
        super().__init__(f"Node {node_id} failed: {message}")
        self.node_failure: dict[str, Any] = {"node_id": node_id, "error": message}
        self.tool_validation_failure = tool_validation_failure


class WorkflowToolTimeout(WorkflowNodeFailure):
    def __init__(self, node_id: str, tool_name: str, duration_ms: int):
        super().__init__(node_id, "Tool execution timed out")
        self.node_failure.update(
            error_code="tool_timeout", tool_name=tool_name, duration_ms=duration_ms
        )


class RunCancelled(Exception):
    """Internal control flow for an explicitly cancelled run."""


def lookup_path(context: dict[str, Any], path: str) -> Any:
    """Traverse dictionaries/lists only; no attribute access or evaluation."""
    value: Any = context
    for part in path.split("."):
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif isinstance(value, list) and part.isdigit() and int(part) < len(value):
            value = value[int(part)]
        else:
            return _MISSING
    return value


def evaluate_condition(predicate: ConditionPredicate, context: dict[str, Any]) -> bool:
    actual = lookup_path(context, predicate.path)
    if predicate.op == "exists":
        return actual is not _MISSING
    if actual is _MISSING:
        return False
    if predicate.op == "truthy":
        return bool(actual)
    if predicate.op == "falsy":
        return not bool(actual)
    if predicate.op == "eq":
        return actual == predicate.value
    if predicate.op == "ne":
        return actual != predicate.value
    if predicate.op == "in":
        return actual in predicate.value
    if predicate.op == "not_in":
        return actual not in predicate.value
    try:
        if predicate.op == "gt":
            return actual > predicate.value
        if predicate.op == "gte":
            return actual >= predicate.value
        if predicate.op == "lt":
            return actual < predicate.value
        return actual <= predicate.value
    except TypeError as error:
        raise WorkflowExecutionError("Condition compared incompatible value types") from error


class WorkflowExecutor:
    def __init__(
        self,
        run_id: uuid.UUID,
        *,
        execution_token: uuid.UUID | None = None,
        persistence: RunPersistence | None = None,
        llm_service: LLMService | None = None,
        tool_registry: Any = ToolRegistry,
    ):
        self._metered = persistence is None
        if persistence is None:
            from src.runs import persistence as persistence_module

            persistence = persistence_module
        self.run_id = run_id
        self.execution_token = execution_token
        assert persistence is not None
        self.persistence: RunPersistence = persistence
        self.llm_service = llm_service or LLMService()
        self.registry = tool_registry
        self.run: Any = None
        self.workflow: WorkflowSpec | None = None
        self._mask_model_contacts = False
        self.checkpoint = RunCheckpoint()
        self.context: dict[str, Any] = {}
        self.log = log.bind(run_id=str(run_id))
        self._timer = time.monotonic()
        self._elapsed_base = 0.0
        self._batch: NodeBatch | None = None
        self._deadline: float | None = None

    async def execute(self) -> None:
        self.run = await self.persistence.load_run(self.run_id)
        if self.run.status in _TERMINAL:
            return
        try:
            self._restore()
            if self.run.status == RunStatus.WAITING_HUMAN.value:
                return
            await self._run_with_deadline()
        except (RunCancelled, CancellationRequested):
            await self._finish(RunStatus.CANCELLED)
        except TrialPolicyHold as error:
            await self._hold_access(error)
        except (WorkflowExecutionError, ValueError, KeyError, TypeError) as error:
            await self._fail_run(error)

    async def resume(self, human_input: dict[str, Any]) -> None:
        self.run = await self.persistence.load_run(self.run_id)
        self._restore()
        if "input" in human_input or "node_id" in human_input:
            command = ResumeRequest.model_validate(human_input)
        else:
            command = ResumeRequest(input=human_input)
        node_id = command.node_id
        if node_id is None:
            if len(self.checkpoint.waiting) == 1:
                node_id = self.checkpoint.waiting[0]
            elif not self.checkpoint.waiting and len(self.checkpoint.human_inputs) == 1:
                # Compatibility for a direct single-approval retry. Durable
                # commands always freeze their resolved node_id at enqueue.
                node_id = next(iter(self.checkpoint.human_inputs))
            else:
                raise ValueError("node_id is required when several approvals are waiting")
        already_approved = node_id in self.checkpoint.human_inputs
        if already_approved:
            if self.checkpoint.human_inputs[node_id] != command.input:
                raise ValueError("This approval already has a different recorded decision")
            if node_id not in self.checkpoint.completed:
                raise ValueError("Corrupted checkpoint: approval decision is not completed")
            if self.run.status in _TERMINAL:
                return
        elif self.run.status in _TERMINAL:
            raise ValueError(f"Run {self.run_id} is already terminal")
        elif node_id not in self.checkpoint.waiting:
            raise ValueError("The requested node is not waiting for human input")
        try:
            await self._check_cancelled()
            await self._authorize_execution()
            if not already_approved:
                self.checkpoint.waiting.remove(node_id)
                self.checkpoint.human_inputs[node_id] = copy.deepcopy(command.input)
                self.context[f"hitl_input_{node_id}"] = copy.deepcopy(command.input)
                self._set_result(node_id, command.input)
                self.checkpoint.completed.append(node_id)
                await self._persist_approval(node_id)
            await self._run_with_deadline()
        except (RunCancelled, CancellationRequested):
            await self._finish(RunStatus.CANCELLED)
        except TrialPolicyHold as error:
            await self._hold_access(error)
        except (WorkflowExecutionError, ValueError, KeyError, TypeError) as error:
            await self._fail_run(error)

    async def _persist_approval(self, node_id: str) -> None:
        from src.runs import persistence

        if self.persistence is persistence:
            await self._refresh_usage()
            await persistence.save_progress(
                self.run_id,
                status=RunStatus.RUNNING.value,
                checkpoint=self._checkpoint_data(),
                execution_token=self.execution_token,
                resumed_node_id=node_id,
            )
            self.run.status = RunStatus.RUNNING.value
            return
        # Preserve support for custom, in-memory RunPersistence adapters.
        await self._persist(RunStatus.RUNNING)
        await self._event(EventType.HITL_RESUMED, {"node_id": node_id})
        await self._event(EventType.NODE_EXIT, {"node_id": node_id}, snapshot=True)

    def _restore(self) -> None:
        snapshot = self.run.workflow_snapshot
        if not snapshot:
            raise WorkflowExecutionError("Run has no immutable workflow snapshot")
        # Existing runs retain their frozen fail-fast behavior; only newly
        # created snapshots opt into the new repair default.
        snapshot = copy.deepcopy(snapshot)
        snapshot.setdefault("limits", {}).setdefault("max_tool_repairs", 0)
        snapshot["limits"].setdefault("max_output_repairs", 0)
        self.workflow = WorkflowSpec.model_validate(snapshot)
        self._mask_model_contacts = any(
            node.output_schema is not None and node.output_schema.id == "ticket_classification"
            for node in self.workflow.nodes
        )
        if self.workflow.id != self.run.workflow_id:
            raise WorkflowExecutionError("Snapshot does not match the run workflow")
        if self.run.checkpoint:
            self.checkpoint = RunCheckpoint.model_validate(self.run.checkpoint)
        else:
            inputs = copy.deepcopy(self.run.input_data)
            self.checkpoint = RunCheckpoint(
                context={**inputs, "input": inputs, "nodes": {}},
                started_at=datetime.now(UTC).isoformat(),
            )
        known = {node.id for node in self.workflow.nodes}
        completed = set(self.checkpoint.completed)
        skipped = set(self.checkpoint.skipped)
        waiting = set(self.checkpoint.waiting)
        if not (completed | skipped | waiting) <= known:
            raise WorkflowExecutionError("Checkpoint references unknown workflow nodes")
        if completed & skipped or completed & waiting or skipped & waiting:
            raise WorkflowExecutionError("Checkpoint contains conflicting node states")
        if self.checkpoint.executed_steps > self.workflow.limits.max_steps:
            raise WorkflowExecutionError("Run node budget exceeded")
        if self.checkpoint.tool_calls > self.workflow.limits.max_tool_calls:
            raise WorkflowExecutionError("Run tool-call budget exceeded")
        if (
            not self._metered
            and self.checkpoint.usage.get(
                "budget_tokens", self.checkpoint.usage.get("total_tokens", 0)
            )
            > self.workflow.limits.max_tokens
        ):
            raise WorkflowExecutionError("Run token budget exceeded")
        self.context = self.checkpoint.context
        # A matching user field is always accessible through input.<field>.
        # Short names are reserved for actual outputs, also on legacy checkpoints.
        for node in self.workflow.nodes:
            alias = result_alias(node)
            if alias is not None and node.id not in completed:
                self.context.pop(alias, None)
        self._elapsed_base = self.checkpoint.elapsed_seconds
        self._timer = time.monotonic()

    async def _run_with_deadline(self) -> None:
        assert self.workflow is not None
        remaining = self.workflow.limits.max_duration_seconds - self._elapsed_base
        if remaining <= 0:
            raise WorkflowExecutionError("Run time budget exceeded")
        self._deadline = asyncio.get_running_loop().time() + remaining
        try:
            async with asyncio.timeout_at(self._deadline):
                await self._authorize_execution()
                await self._persist(RunStatus.RUNNING)
                if (
                    self.checkpoint.usage.get(
                        "budget_tokens", self.checkpoint.usage.get("total_tokens", 0)
                    )
                    > self.workflow.limits.max_tokens
                ):
                    raise WorkflowExecutionError("Run token budget exceeded")
                await self._drive()
        except TimeoutError as error:
            raise WorkflowExecutionError("Run time budget exceeded") from error

    async def _check_interrupted_calls(self, unfinished: list[WorkflowNodeSpec]) -> None:
        if not self._metered or self.execution_token is None:
            return
        from src.usage.services import interrupted_call_failure

        assert self.workflow is not None
        rounds = {}
        for node in unfinished:
            state = self.checkpoint.node_states[node.id]
            if node.kind == NodeKind.LLM_CALL and not state.get("done"):
                # Validation advances the round even when no repair was granted.
                # In that case there is no later ledger row to block redelivery.
                if (
                    node.output_schema is not None
                    and state.get("output_rounds", 0) > self.workflow.limits.max_output_repairs
                ):
                    raise WorkflowNodeFailure(node.id, "Structured output repair budget exhausted")
                key = "output_rounds" if node.output_schema is not None else "rounds"
                rounds[node.id] = state.get(key, 0)
        if rounds:
            blocker = await interrupted_call_failure(self.run_id, self.execution_token, rounds)
            if blocker is not None:
                raise WorkflowNodeFailure(*blocker)

    async def _drive(self) -> None:
        assert self.workflow is not None
        incoming: dict[str, list[WorkflowEdgeSpec]] = {node.id: [] for node in self.workflow.nodes}
        for edge in self.workflow.edges:
            incoming[edge.target].append(edge)
        limit = self.workflow.limits.max_parallel_nodes
        recovering = limit > 1 and bool(self.checkpoint.node_states)
        while True:
            ready = []
            terminal = set(self.checkpoint.completed) | set(self.checkpoint.skipped)
            for node in self.workflow.nodes:
                if node.id in terminal or node.id in self.checkpoint.waiting:
                    continue
                predecessors = incoming[node.id]
                if any(edge.source not in terminal for edge in predecessors):
                    continue
                ready.append(node)
                if limit == 1:
                    # Preserve the original in-pass traversal for old snapshots.
                    await self._visit(node, predecessors)
                    terminal = set(self.checkpoint.completed) | set(self.checkpoint.skipped)
            if recovering:
                # NODE_ENTER is durable before dispatch. Check every interrupted
                # call before a completed peer's children can start fresh I/O.
                recovering = False
                interrupted = [
                    node
                    for node in ready
                    if self.checkpoint.node_states.get(node.id, {}).get("entered")
                ]
                if interrupted:
                    await self._check_interrupted_calls(interrupted)
                    ready = interrupted
            if not ready:
                break
            if limit > 1:
                # Fix the frontier before dispatch. A join cannot observe half
                # of a batch, including when a predecessor was skipped.
                for offset in range(0, len(ready), limit):
                    await self._execute_batch(ready[offset : offset + limit], incoming)
        if self.checkpoint.waiting:
            await self._finish(RunStatus.WAITING_HUMAN)
            return
        unresolved = {node.id for node in self.workflow.nodes} - terminal
        if unresolved:
            raise WorkflowExecutionError("Graph cannot progress from its saved checkpoint")
        await self._finish(RunStatus.COMPLETED, self._output())

    async def _visit(self, node: WorkflowNodeSpec, predecessors: list[WorkflowEdgeSpec]) -> None:
        await self._check_cancelled()
        if predecessors and not any(self._edge_enabled(edge) for edge in predecessors):
            self.checkpoint.skipped.append(node.id)
            await self._persist_node(node, EventType.NODE_SKIPPED)
            return
        await self._execute_node(node)

    async def _execute_batch(
        self, nodes: list[WorkflowNodeSpec], incoming: dict[str, list[WorkflowEdgeSpec]]
    ) -> None:
        if len(nodes) == 1:
            await self._visit(nodes[0], incoming[nodes[0].id])
            return
        self._batch = NodeBatch()
        try:
            await self._batch.run(nodes, lambda node: self._visit(node, incoming[node.id]))
        except RetryableExecutionError as error:
            # Sibling reservations may have settled while the failed branch
            # waited. Decide whether to retry using the final shared budget.
            await self._save_retry(error)
            raise
        finally:
            self._batch = None

    async def _dispatch[T](
        self, request: Awaitable[T], tokens: int = 0, *, tool_name: str | None = None
    ) -> T:
        if self._batch is None:
            result = await request
            # A single ready node also uses this path in parallel workflows.
            # A provider may return normally after swallowing cancellation.
            if self._deadline is not None and asyncio.get_running_loop().time() >= self._deadline:
                raise WorkflowExecutionError("Run time budget exceeded")
            return result

        def recoverable(error: Exception) -> bool:
            # Keep repair and outbox handoff on the normal checkpoint path.
            if tool_name is None and isinstance(
                error,
                (
                    ToolResponseValidationError,
                    StructuredOutputValidationError,
                    RetryableExecutionError,
                ),
            ):
                return True
            if not self._metered or self.execution_token is None:
                return False
            if tool_name is None:
                return isinstance(error, ProviderTransportError) and error.retryable
            return tool_name == "search_knowledge_base" and isinstance(
                error, KnowledgeTransportError
            )

        # PostgreSQL already reserves actual estimates under the run lock.
        return await self._batch.dispatch(
            request, 0 if self._metered else tokens, recoverable=recoverable
        )

    def _remaining_tokens(self) -> int:
        assert self.workflow is not None
        usage = self.checkpoint.usage
        held = self._batch.held_tokens if self._batch else 0
        return (
            self.workflow.limits.max_tokens
            - usage.get("budget_tokens", usage.get("total_tokens", 0))
            - held
        )

    async def _save_retry(self, error: RetryableExecutionError) -> None:
        await self._persist(RunStatus.RUNNING)
        if error.category == "llm" and self._remaining_tokens() <= 0:
            raise WorkflowExecutionError("Run token budget exceeded") from None

    def _edge_enabled(self, edge: WorkflowEdgeSpec) -> bool:
        if edge.source in self.checkpoint.skipped:
            return False
        if edge.condition is None:
            return True
        if isinstance(edge.condition, bool):
            return self.context["nodes"][edge.source]["result"] is edge.condition
        return evaluate_condition(edge.condition, self.context)

    async def _execute_node(self, node: WorkflowNodeSpec) -> None:
        assert self.workflow is not None
        state = self.checkpoint.node_states.setdefault(node.id, {})
        if not state.get("entered"):
            if self.checkpoint.executed_steps >= self.workflow.limits.max_steps:
                raise WorkflowExecutionError("Run node budget exceeded")
            self.checkpoint.executed_steps += 1
            state["entered"] = True
            await self._persist_node(node, EventType.NODE_ENTER)
        try:
            if node.kind == NodeKind.HITL_APPROVAL:
                self.checkpoint.waiting.append(node.id)
                await self._persist_node(node, EventType.HITL_WAITING)
                return
            if node.kind == NodeKind.LLM_CALL:
                result = await self._handle_llm_call(node)
                self.context[f"llm_output_{node.id}"] = result
            elif node.kind == NodeKind.TOOL_EXEC:
                result = await self._handle_tool_exec(node)
                self.context[f"tool_result_{node.id}"] = result
            else:
                predicate = ConditionPredicate.model_validate(node.config["condition"])
                result = evaluate_condition(predicate, self.context)
            self._set_result(node.id, result)
            self.checkpoint.completed.append(node.id)
            await self._persist_node(node, EventType.NODE_EXIT)
        except RetryableExecutionError as error:
            # Preserve pending tool work, granted repairs, elapsed execution
            # time and all physical attempts before releasing this lease.
            if self._batch is None:
                await self._save_retry(error)
            raise
        except (
            asyncio.CancelledError,
            RunCancelled,
            CancellationRequested,
            ExecutionLeaseLost,
            DatabaseError,
            TrialPolicyHold,
            WorkflowNodeFailure,
        ):
            raise
        except Exception as error:
            # A committed diagnosis must never leave a running checkpoint
            # from which recovery can dispatch the same failed call again.
            raise WorkflowNodeFailure(node.id, str(error)) from error

    def _defer_provider_failure(self, error: ProviderTransportError) -> None:
        if self._metered and self.execution_token is not None and error.retryable:
            raise RetryableExecutionError(
                "llm",
                error.code,
                accounted_tokens=error.accounted_tokens,
                unknown_calls=error.unknown_calls,
                response_started=error.response_started,
            ) from None

    async def _handle_llm_call(self, node: WorkflowNodeSpec) -> str | dict[str, Any]:
        assert self.workflow is not None
        agent = await self._load_agent(node.agent_id)
        agent_spec = agent.to_spec()
        if str(agent.owner_id) != str(self.run.workflow.owner_id):
            raise WorkflowExecutionError("Agent does not belong to the workflow owner")
        if agent.status != "active":
            raise WorkflowExecutionError("LLM nodes require an active agent")
        if node.output_schema is not None:
            return await self._handle_structured_llm_call(node, agent_spec)
        allowed_ids = agent_spec.tool_ids
        tools = self.registry.get_specs(allowed_tool_ids=allowed_ids)
        state = self.checkpoint.node_states.setdefault(node.id, {})
        if state.get("done"):
            return str(state["result"])
        if "history" not in state:
            prompt = self._resolve_context_vars(
                node.config.get("prompt_template", "{input.prompt}")
            )
            state.update(
                history=[
                    ChatMessage(role=MessageRole.USER, content=str(prompt)).model_dump(mode="json")
                ],
                pending_calls=[],
                next_call=0,
            )
        while True:
            await self._check_cancelled()
            if state["next_call"] < len(state["pending_calls"]):
                pending = [ToolCall.model_validate(call) for call in state["pending_calls"]]
                try:
                    self.registry.validate_calls(pending, allowed_tool_ids=allowed_ids)
                except ToolArgumentsValidationError as error:
                    if state["next_call"] or any(
                        f"{node.id}:{call.id}" in self.checkpoint.reserved_tool_calls
                        for call in pending
                    ):
                        raise WorkflowExecutionError(
                            "A partially executed tool batch no longer passes validation"
                        ) from None
                    # A restored batch has its assistant message persisted, but
                    # no tool has run. Remove it before asking for a correction.
                    last = state["history"][-1] if state["history"] else {}
                    if (
                        last.get("role") != "assistant"
                        or last.get("tool_calls") != state["pending_calls"]
                    ):
                        raise WorkflowExecutionError("Saved tool batch has inconsistent history")
                    state["history"].pop()
                    await self._repair_tool_response(node, state, error.feedback, error.issues)
                    continue
                if self._admit_tool_batch(node, pending):
                    # An older checkpoint may have reserved only the first call.
                    await self._persist(RunStatus.RUNNING)
            for index in range(state["next_call"], len(state["pending_calls"])):
                call = state["pending_calls"][index]
                await self._reserve_tool_call(f"{node.id}:{call['id']}")
                result = await self._execute_tool(
                    node.id,
                    call["id"],
                    call["name"],
                    call["arguments"],
                    allowed_tool_ids=allowed_ids,
                )
                state["history"].append(
                    ChatMessage(
                        role=MessageRole.TOOL, content=json.dumps(result), tool_call_id=call["id"]
                    ).model_dump(mode="json")
                )
                state["next_call"] = index + 1
                await self._persist_event(
                    EventType.TOOL_CALL,
                    {"node_id": node.id, "tool": call["name"], "tool_call_id": call["id"]},
                )
            await self._refresh_usage()
            remaining_tokens = self._remaining_tokens()
            if remaining_tokens <= 0:
                raise WorkflowExecutionError("Run token budget exceeded")
            if (
                state.get("rounds", 0)
                >= self.workflow.limits.max_tool_calls + self.workflow.limits.max_tool_repairs + 1
            ):
                raise WorkflowExecutionError("Run LLM-round budget exceeded")
            runtime_kwargs: dict[str, Any] = {}
            if self._metered:
                from src.usage.contracts import InvocationContext

                runtime_kwargs["invocation_context"] = InvocationContext(
                    run_id=self.run_id,
                    node_id=node.id,
                    logical_call=state.get("rounds", 0),
                    execution_token=self.execution_token,
                    mask_contacts=self._mask_model_contacts,
                )
            if agent_spec.runtime_id is not None:
                from src.runtimes.access import get_run_runtime

                runtime_kwargs["runtime"] = await get_run_runtime(self.run, agent_spec)
            try:
                maximum = min(self.workflow.limits.max_output_tokens, remaining_tokens)
                response = await self._dispatch(
                    self.llm_service.generate_with_tools(
                        agent_spec=agent_spec,
                        prompt="",
                        tools=tools,
                        context_history=[
                            ChatMessage.model_validate(message) for message in state["history"]
                        ],
                        max_output_tokens=maximum,
                        **runtime_kwargs,
                    ),
                    maximum,
                )
            except ProviderTransportError as error:
                self._defer_provider_failure(error)
                raise
            except ToolResponseValidationError as error:
                self._account_response(error, remaining_tokens)
                state["rounds"] = state.get("rounds", 0) + 1
                await self._repair_tool_response(
                    node,
                    state,
                    "Return tool arguments as a JSON object matching the provided schema.",
                    ({"code": error.code, "path": ["arguments"]},),
                )
                continue
            self._account_response(response, remaining_tokens)
            state["rounds"] = state.get("rounds", 0) + 1
            accepted_ids = {
                call["id"] for message in state["history"] for call in message.get("tool_calls", [])
            }
            if any(call.id in accepted_ids for call in response.tool_calls):
                raise WorkflowExecutionError("Provider reused a tool call identifier")
            try:
                self.registry.validate_calls(response.tool_calls, allowed_tool_ids=allowed_ids)
            except ToolArgumentsValidationError as error:
                await self._repair_tool_response(node, state, error.feedback, error.issues)
                continue
            self._admit_tool_batch(node, response.tool_calls)
            state["history"].append(response.as_message().model_dump(mode="json"))
            state["pending_calls"] = [call.model_dump(mode="json") for call in response.tool_calls]
            state["next_call"] = 0
            if not response.tool_calls:
                state.update(done=True, result=response.content or "")
            await self._persist(RunStatus.RUNNING)
            if self.checkpoint.usage["budget_tokens"] > self.workflow.limits.max_tokens:
                raise WorkflowExecutionError("Run token budget exceeded")
            if state.get("done"):
                return str(state["result"])

    async def _handle_structured_llm_call(
        self, node: WorkflowNodeSpec, agent_spec: AgentSpec
    ) -> dict[str, Any]:
        """Produce one schema-bound object, with no tool dispatch or text fallback."""
        from src.workflows.output_schemas import OutputSchemaRegistry

        assert self.workflow is not None
        target_schema = OutputSchemaRegistry.resolve_snapshot(
            node, getattr(self.run, "output_schema_snapshots", {})
        )
        state = self.checkpoint.node_states.setdefault(node.id, {})
        if state.get("pending_calls"):
            raise WorkflowExecutionError("Structured output nodes cannot restore pending tools")
        if state.get("done"):
            # A crash can leave a validated result saved just before NODE_EXIT.
            # Preserve its object type and never dispatch another provider call.
            return self._saved_structured_result(state.get("result"), target_schema)
        if "history" not in state:
            prompt = self._resolve_context_vars(
                node.config.get("prompt_template", "{input.prompt}")
            )
            state["history"] = [
                ChatMessage(role=MessageRole.USER, content=str(prompt)).model_dump(mode="json")
            ]
        while True:
            await self._check_cancelled()
            await self._refresh_usage()
            remaining_tokens = self._remaining_tokens()
            if remaining_tokens <= 0:
                raise WorkflowExecutionError("Run token budget exceeded")
            if state.get("output_rounds", 0) >= self.workflow.limits.max_output_repairs + 1:
                raise WorkflowExecutionError("Structured output round budget exceeded")
            runtime_kwargs: dict[str, Any] = {}
            if self._metered:
                from src.usage.contracts import InvocationContext

                runtime_kwargs["invocation_context"] = InvocationContext(
                    run_id=self.run_id,
                    node_id=node.id,
                    logical_call=state.get("output_rounds", 0),
                    execution_token=self.execution_token,
                    mask_contacts=self._mask_model_contacts,
                )
            if agent_spec.runtime_id is not None:
                from src.runtimes.access import get_run_runtime

                runtime_kwargs["runtime"] = await get_run_runtime(self.run, agent_spec)
            # Re-check the live registered contract before every request. A
            # queued correction cannot silently follow a changed schema version.
            target_schema = OutputSchemaRegistry.resolve_snapshot(
                node, getattr(self.run, "output_schema_snapshots", {})
            )
            try:
                maximum = min(self.workflow.limits.max_output_tokens, remaining_tokens)
                response = await self._dispatch(
                    self.llm_service.generate_structured_response(
                        agent_spec=agent_spec,
                        prompt="",
                        target_schema=target_schema,
                        context_history=[
                            ChatMessage.model_validate(message) for message in state["history"]
                        ],
                        max_output_tokens=maximum,
                        **runtime_kwargs,
                    ),
                    maximum,
                )
            except ProviderTransportError as error:
                self._defer_provider_failure(error)
                raise
            except StructuredOutputValidationError as error:
                self._account_response(error, remaining_tokens)
                state["output_rounds"] = state.get("output_rounds", 0) + 1
                await self._repair_structured_response(node, state, error.feedback, error.issues)
                continue
            self._account_response(response, remaining_tokens)
            state["output_rounds"] = state.get("output_rounds", 0) + 1
            result = self._saved_structured_result(response.data, target_schema)
            state.update(done=True, result=result)
            await self._persist(RunStatus.RUNNING)
            if self.checkpoint.usage["budget_tokens"] > self.workflow.limits.max_tokens:
                raise WorkflowExecutionError("Run token budget exceeded")
            return result

    @staticmethod
    def _saved_structured_result(value: Any, target_schema: Any) -> dict[str, Any]:
        """Validate saved JSON without exposing Pydantic's rejected input text."""
        if not isinstance(value, dict):
            raise WorkflowExecutionError("Saved structured result must be a JSON object")
        try:
            encoded = json.dumps(value, ensure_ascii=False, allow_nan=False)
            if len(encoded.encode("utf-8")) > 256_000:
                raise ValueError("Result size limit")
            target_schema.model_validate_json(encoded, strict=True, extra="forbid")
        except Exception:
            raise WorkflowExecutionError(
                "Saved structured result does not match its frozen contract"
            ) from None
        return copy.deepcopy(value)

    async def _repair_structured_response(
        self,
        node: WorkflowNodeSpec,
        state: dict[str, Any],
        feedback: str,
        issues: tuple[dict[str, Any], ...],
    ) -> None:
        assert self.workflow is not None
        repairs = state.get("output_repairs", 0)
        can_retry = repairs < self.workflow.limits.max_output_repairs
        if can_retry:
            state["output_repairs"] = repairs + 1
            state["history"].append(
                ChatMessage(
                    role=MessageRole.USER,
                    content=(
                        "The previous structured response failed output validation. "
                        + feedback
                        + " Return a complete JSON object matching the requested output schema."
                    ),
                ).model_dump(mode="json")
            )
        # Persist the granted correction before any further billable request.
        await self._persist_event(
            EventType.OUTPUT_VALIDATION_FAILED,
            {
                "node_id": node.id,
                "repair_count": state.get("output_repairs", 0),
                "will_retry": can_retry,
                "issues": list(issues),
            },
        )
        if not can_retry:
            raise WorkflowExecutionError("Structured output repair budget exhausted")

    def _account_response(self, response: Any, remaining_tokens: int) -> None:
        if self._metered:
            return
        reported_tokens = response.usage.total_tokens
        accounted_tokens = response.accounted_tokens
        if accounted_tokens is None:
            # Injected services can omit accounting metadata; absent usage
            # consumes the remaining local budget instead of fabricating zero.
            if self._batch is not None and reported_tokens is None:
                # Another branch may have reserved or settled while we waited.
                remaining_tokens = max(0, self._remaining_tokens())
            accounted_tokens = reported_tokens if reported_tokens is not None else remaining_tokens
        budget_before = self.checkpoint.usage.get(
            "budget_tokens", self.checkpoint.usage.get("total_tokens", 0)
        )
        self.checkpoint.usage["budget_tokens"] = budget_before + accounted_tokens
        self.checkpoint.usage["total_tokens"] = self.checkpoint.usage.get("total_tokens", 0) + (
            reported_tokens or 0
        )
        self.checkpoint.usage["unknown_calls"] = (
            self.checkpoint.usage.get("unknown_calls", 0)
            + response.unknown_calls
            + int(reported_tokens is None and response.accounted_tokens is None)
        )

    def _admit_tool_batch(self, node: WorkflowNodeSpec, calls: list[ToolCall]) -> bool:
        """Reserve a validated response as a unit while we own the checkpoint writer."""
        assert self.workflow is not None
        reserved = set(self.checkpoint.reserved_tool_calls)
        keys = [f"{node.id}:{call.id}" for call in calls]
        needed = [key for key in keys if key not in reserved]
        if self.checkpoint.tool_calls + len(needed) > self.workflow.limits.max_tool_calls:
            raise WorkflowExecutionError("Run tool-call budget exceeded")
        if self._batch is None or not needed:
            # Sequential execution retains its original per-call checkpoints.
            return False
        self.checkpoint.tool_calls += len(needed)
        self.checkpoint.reserved_tool_calls.extend(needed)
        return True

    async def _repair_tool_response(
        self,
        node: WorkflowNodeSpec,
        state: dict[str, Any],
        feedback: str,
        issues: tuple[dict[str, Any], ...],
    ) -> None:
        assert self.workflow is not None
        repairs = state.get("repairs", 0)
        can_retry = repairs < self.workflow.limits.max_tool_repairs
        state["pending_calls"] = []
        state["next_call"] = 0
        if can_retry:
            state["repairs"] = repairs + 1
            state["history"].append(
                ChatMessage(
                    role=MessageRole.USER,
                    content=(
                        "The previous tool-call response was rejected before execution. "
                        + feedback
                        + " Regenerate the complete response using only the available tools."
                    ),
                ).model_dump(mode="json")
            )
        validation = {
            "node_id": node.id,
            "repair_count": state.get("repairs", 0),
            "will_retry": can_retry,
            "issues": list(issues),
        }
        if not can_retry:
            # A running checkpoint would let recovery spend unused tool
            # rounds on another model request despite the final refusal.
            raise WorkflowNodeFailure(
                node.id, "Tool argument repair budget exhausted", tool_validation_failure=validation
            )
        # Save the correction and its counter before another billable request.
        await self._persist_event(EventType.TOOL_VALIDATION_FAILED, validation)

    def _tool_context(self, node_id: str, call_id: str) -> ToolExecutionContext:
        return ToolExecutionContext(
            run_id=self.run_id,
            workflow_id=self.run.workflow_id,
            node_id=node_id,
            tool_call_id=call_id,
            owner_id=getattr(self.run, "billing_owner_id", None),
            idempotency_key=f"{self.run_id}:{node_id}:{call_id}",
        )

    async def _authorize_tool_dispatch(self, node_id: str, call_id: str, tool_name: str) -> None:
        from src.agents.tool_access import authorize_tool_execution
        from src.runs.models import WorkflowRun

        # Pure in-memory protocol fixtures can supply their own fake registry.
        # Every ORM run and every actual registered adapter rechecks authority,
        # including when persistence was explicitly injected by a caller.
        if isinstance(self.run, WorkflowRun) or self.registry is ToolRegistry:
            spec = next(spec for spec in self.registry.get_specs() if spec.name == tool_name)
            await authorize_tool_execution(self._tool_context(node_id, call_id), spec.id)

    async def _load_agent(self, agent_id: uuid.UUID | None) -> Any:
        snapshot = self.run.agent_snapshots.get(str(agent_id))
        if not snapshot:
            raise WorkflowExecutionError("Run has no immutable snapshot for its agent")
        spec = AgentSpec.model_validate(snapshot["spec"])
        return SimpleNamespace(
            owner_id=snapshot["owner_id"], status=snapshot["status"], to_spec=lambda: spec
        )

    async def _reserve_tool_call(self, call_key: str) -> None:
        assert self.workflow is not None
        if call_key in self.checkpoint.reserved_tool_calls:
            return
        if self.checkpoint.tool_calls >= self.workflow.limits.max_tool_calls:
            raise WorkflowExecutionError("Run tool-call budget exceeded")
        self.checkpoint.tool_calls += 1
        self.checkpoint.reserved_tool_calls.append(call_key)
        await self._persist(RunStatus.RUNNING)

    async def _execute_tool(
        self,
        node_id: str,
        call_id: str,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        allowed_tool_ids: Collection[uuid.UUID],
    ) -> Any:
        assert self.workflow is not None
        scope = _dispatch_lease.set(self.execution_token)
        try:
            await self._authorize_tool_dispatch(node_id, call_id, tool_name)
            context = self._tool_context(node_id, call_id)
            timeout = self.workflow.limits.tool_timeout_seconds

            async def invoke() -> Any:
                started = time.monotonic()
                try:
                    return await self.registry.execute(
                        tool_name,
                        arguments,
                        allowed_tool_ids=allowed_tool_ids,
                        timeout=timeout,
                        idempotency_key=context.idempotency_key,
                        execution_context=context,
                    )
                except TimeoutError:
                    # Exclude time queued behind a sibling's checkpoint write.
                    duration_ms = math.ceil((time.monotonic() - started) * 1000)
                    raise WorkflowToolTimeout(node_id, tool_name, duration_ms) from None

            try:
                return await self._dispatch(invoke(), tool_name=tool_name)
            except (DatabaseError, ConnectionError):
                # A tool may already have sent a write before losing its own
                # receipt. Keep checkpoint/authorization errors outside this
                # boundary so worker persistence failures still propagate.
                if self.execution_token is None:
                    raise
                raise WorkflowNodeFailure(node_id, "tool_outcome_unknown") from None
        except RetryableExecutionError:
            # Tools cannot promote their own failures to command retries.
            raise WorkflowExecutionError("Unexpected tool retry signal") from None
        except KnowledgeTransportError as error:
            if (
                self._metered
                and self.execution_token is not None
                and tool_name == "search_knowledge_base"
            ):
                raise RetryableExecutionError("knowledge", error.code) from None
            raise
        finally:
            _dispatch_lease.reset(scope)

    async def _handle_tool_exec(self, node: WorkflowNodeSpec) -> Any:
        assert self.workflow is not None
        state = self.checkpoint.node_states.setdefault(node.id, {})
        if state.get("done"):
            return state["result"]
        spec = self.registry.get_spec_by_id(node.tool_id)
        arguments = self._resolve_context_vars(node.config.get("arguments", {}))
        if not isinstance(arguments, dict):
            raise WorkflowExecutionError("Tool arguments must resolve to an object")
        await self._reserve_tool_call(f"{node.id}:tool")
        result = await self._execute_tool(
            node.id,
            "tool",
            spec.name,
            arguments,
            allowed_tool_ids=[spec.id],
        )
        state.update(done=True, result=result)
        await self._persist(RunStatus.RUNNING)
        return result

    def _template_value(self, path: str) -> Any:
        value = lookup_path(self.context, path)
        if value is _MISSING:
            raise WorkflowExecutionError(f"Missing template input: {path}")
        if path == "nodes" and self.workflow and self.workflow.limits.max_parallel_nodes > 1:
            # A final join can interpolate all results. The prompt must not
            # depend on the order in which the requests happened to finish.
            return {n.id: value[n.id] for n in self.workflow.nodes if n.id in value}
        return value

    def _resolve_context_vars(self, data: Any) -> Any:
        if isinstance(data, str):
            whole = TEMPLATE.fullmatch(data)
            if whole:
                return copy.deepcopy(self._template_value(whole.group(1)))

            def replace(match: re.Match[str]) -> str:
                return str(self._template_value(match.group(1)))

            return TEMPLATE.sub(replace, data)
        if isinstance(data, dict):
            return {key: self._resolve_context_vars(value) for key, value in data.items()}
        if isinstance(data, list):
            return [self._resolve_context_vars(value) for value in data]
        return data

    def _set_result(self, node_id: str, result: Any) -> None:
        json.dumps(result)  # Reject a non-serializable tool result before checkpointing.
        self.context.setdefault("nodes", {})[node_id] = {"result": copy.deepcopy(result)}

    def _output(self) -> dict[str, Any]:
        assert self.workflow is not None
        if self.workflow.output_node_id:
            result = (
                self.context.get("nodes", {}).get(self.workflow.output_node_id, {}).get("result")
            )
            return {"result": copy.deepcopy(result)}
        sources = {edge.source for edge in self.workflow.edges}
        results = {
            node.id: copy.deepcopy(self.context["nodes"][node.id]["result"])
            for node in self.workflow.nodes
            if node.id not in sources and node.id in self.checkpoint.completed
        }
        return {"result": next(reversed(results.values())) if results else None, "results": results}

    async def _check_cancelled(self) -> None:
        current = await self.persistence.load_run(self.run_id)
        if current.cancel_requested or current.status == RunStatus.CANCELLED.value:
            raise RunCancelled()

    async def _authorize_execution(self) -> None:
        if self._metered:
            from src.trials.services import authorize_execution

            access = await authorize_execution(self.run_id)
            self._mask_model_contacts |= access.workspace is not None

    async def _hold_access(self, error: TrialPolicyHold) -> None:
        if self._metered:
            from src.runs.persistence import save_progress

            await self._refresh_usage()
            await save_progress(
                self.run_id,
                status=RunStatus.WAITING_ACCESS.value,
                checkpoint=self._checkpoint_data(),
                execution_token=self.execution_token,
                hold_reason=error.code,
            )
            self.run.status = RunStatus.WAITING_ACCESS.value
            return
        await self._persist(RunStatus.WAITING_ACCESS)
        await self._event(
            EventType.STATUS_CHANGED,
            {"status": RunStatus.WAITING_ACCESS.value, "reason": error.code},
        )

    def _checkpoint_data(self) -> dict[str, Any]:
        self.checkpoint.elapsed_seconds = self._elapsed_base + time.monotonic() - self._timer
        return self.checkpoint.model_dump(mode="json")

    async def _refresh_usage(self) -> None:
        if not self._metered:
            return
        from src.usage.reporting import run_usage

        totals = await run_usage(self.run_id)
        usage = self.checkpoint.usage
        # Freeze pre-ledger consumption before the first metered dispatch. The
        # baseline is persisted with the running checkpoint, then combined with
        # ledger totals on every refresh, never incremented a second time.
        for field in ("budget_tokens", "total_tokens", "unknown_calls"):
            baseline = {
                "budget_tokens": "ledger_base_tokens",
                "total_tokens": "ledger_base_reported_tokens",
                "unknown_calls": "ledger_base_unknown_calls",
            }[field]
            if baseline not in usage:
                usage[baseline] = (
                    usage.get(
                        field, usage.get("total_tokens", 0) if field == "budget_tokens" else 0
                    )
                    if totals["calls"] == 0
                    else 0
                )
            usage[field] = usage[baseline] + totals[field]

    async def _persist(self, status: RunStatus, output: dict[str, Any] | None = None) -> None:
        await self._refresh_usage()
        await self.persistence.save_progress(
            self.run_id,
            status=status.value,
            checkpoint=self._checkpoint_data(),
            output_data=output,
            execution_token=self.execution_token,
        )
        self.run.status = status.value

    async def _persist_node(self, node: WorkflowNodeSpec, kind: EventType) -> None:
        payload = {"node_id": node.id}
        if kind == EventType.NODE_ENTER:
            payload["kind"] = node.kind.value
        await self._persist_event(kind, payload)

    async def _persist_event(self, kind: EventType, payload: dict[str, Any]) -> None:
        """Recovery skips checkpointed work, so commit its evidence with the state."""
        from src.runs import persistence

        if self.persistence is persistence:
            await self._refresh_usage()
            await persistence.save_progress(
                self.run_id,
                status=RunStatus.RUNNING.value,
                checkpoint=self._checkpoint_data(),
                execution_token=self.execution_token,
                node_event=(kind, payload),
            )
            self.run.status = RunStatus.RUNNING.value
            return
        # Custom persistence adapters still use the original protocol.
        await self._persist(RunStatus.RUNNING)
        await self._event(kind, payload, snapshot=kind == EventType.NODE_EXIT)

    async def _event(
        self, event_type: EventType, payload: dict[str, Any], *, snapshot: bool = False
    ) -> None:
        await self.persistence.append_event(
            self.run_id,
            event_type.value,
            payload,
            context_snapshot=copy.deepcopy(self.context) if snapshot else None,
            execution_token=self.execution_token,
        )

    async def _finish(self, status: RunStatus, output: dict[str, Any] | None = None) -> None:
        await self._persist(status, output)

    async def _fail_run(self, error: Exception) -> None:
        error_msg = str(error)
        self.log.error("workflow_execution_failed", error=error_msg)
        self.checkpoint.error = error_msg
        try:
            if isinstance(error, WorkflowNodeFailure):
                from src.runs import persistence

                if self.persistence is persistence:
                    await self._refresh_usage()
                    await persistence.save_progress(
                        self.run_id,
                        status=RunStatus.FAILED.value,
                        checkpoint=self._checkpoint_data(),
                        execution_token=self.execution_token,
                        node_failure=error.node_failure,
                        tool_validation_failure=error.tool_validation_failure,
                    )
                    self.run.status = RunStatus.FAILED.value
                    return
                if error.tool_validation_failure is not None:
                    await self._event(
                        EventType.TOOL_VALIDATION_FAILED, error.tool_validation_failure
                    )
                await self._event(EventType.NODE_FAILED, error.node_failure)
            await self._persist(RunStatus.FAILED)
        except CancellationRequested:
            await self._finish(RunStatus.CANCELLED)
