"""Live execution authority, separate from immutable workflow configuration.

Snapshots make a run reproducible. They do not grant a deleted/deactivated
account or a revoked agent the right to call a tool indefinitely.
"""

from contextvars import ContextVar
from uuid import UUID

from asgiref.sync import sync_to_async
from django.conf import settings
from django.db import transaction

from .tool_context import ToolExecutionContext

# Task local only. Never expose an execution token through the public tool
# dependency, its arguments, a checkpoint or the external idempotency key.
_dispatch_lease: ContextVar[UUID | None] = ContextVar("dispatch_lease", default=None)


@sync_to_async(thread_sensitive=True)
@transaction.atomic
def authorize_tool_execution(context: ToolExecutionContext, tool_id: UUID) -> None:
    from src.runs.models import WorkflowRun
    from src.runs.schemas import RunStatus
    from src.workflows.schemas import NodeKind, WorkflowSpec

    from .models import Agent

    disabled_owners = getattr(settings, "TOOL_DISABLED_OWNER_IDS", [])
    disabled_tools = getattr(settings, "TOOL_DISABLED_IDS", [])
    if (
        not isinstance(disabled_owners, (list, tuple))
        or any(type(value) is not int or value < 1 for value in disabled_owners)
        or not isinstance(disabled_tools, (list, tuple))
        or any(not isinstance(value, str) for value in disabled_tools)
    ):
        raise ValueError("Tool authorization configuration is invalid")
    try:
        revoked_tools = {UUID(value) for value in disabled_tools}
    except ValueError:
        raise ValueError("Tool authorization configuration is invalid") from None
    if context.owner_id in disabled_owners or tool_id in revoked_tools:
        raise ValueError("Tool execution authorization has been revoked")
    run = (
        WorkflowRun.objects.select_for_update(of=("self",))
        .select_related("workflow", "billing_owner")
        .filter(pk=context.run_id, workflow_id=context.workflow_id)
        .first()
    )
    if (
        run is None
        or run.billing_owner_id != context.owner_id
        or run.workflow.owner_id != context.owner_id
        or (run.billing_owner is not None and not run.billing_owner.is_active)
        or run.status != RunStatus.RUNNING.value
        or run.cancel_requested
        or context.idempotency_key != f"{context.run_id}:{context.node_id}:{context.tool_call_id}"
    ):
        raise ValueError("Tool execution requires a currently authorized active run")
    workflow = WorkflowSpec.model_validate(run.workflow_snapshot)
    if workflow.id != context.workflow_id:
        raise ValueError("Tool execution does not match the frozen workflow")
    node = next((node for node in workflow.nodes if node.id == context.node_id), None)
    if node is None:
        raise ValueError("Tool execution does not match a frozen node")
    if node.kind == NodeKind.TOOL_EXEC:
        if node.tool_id != tool_id or context.tool_call_id != "tool":
            raise ValueError("The frozen node does not authorize this tool")
    elif node.kind != NodeKind.LLM_CALL:
        raise ValueError("The frozen node cannot execute tools")
    if node.agent_id is not None:
        agent = Agent.objects.filter(
            pk=node.agent_id, owner_id=context.owner_id, status="active"
        ).first()
        snapshot = run.agent_snapshots.get(str(node.agent_id), {})
        frozen_spec = snapshot.get("spec", {}) if isinstance(snapshot, dict) else {}
        frozen_ids = frozen_spec.get("tool_ids", []) if isinstance(frozen_spec, dict) else []
        if (
            agent is None
            or not isinstance(agent.tool_ids, list)
            or not isinstance(frozen_ids, list)
            or str(tool_id) not in {str(value) for value in agent.tool_ids}
            or str(tool_id) not in {str(value) for value in frozen_ids}
        ):
            raise ValueError("The agent's current tool authorization has been revoked")
    elif node.kind == NodeKind.LLM_CALL:
        raise ValueError("Model-selected tools require an authorized agent")

    from src.helpdesk.access import authorize_local_tool

    from .tool_registry import ToolRegistry

    authorize_local_tool(context, ToolRegistry.get_spec_by_id(tool_id).name)

    from src.trials.services import assert_run_entitlement

    assert_run_entitlement(run)
    token = _dispatch_lease.get()
    if token is not None:
        from src.runs.persistence import _assert_lease

        _assert_lease(run, token)
