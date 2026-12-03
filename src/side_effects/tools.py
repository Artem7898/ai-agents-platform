"""Opt-in synthetic intent recording, independent of provider acceptance."""

from typing import Annotated, Literal

from asgiref.sync import sync_to_async
from django.conf import settings
from pydantic import Field

from src.agents.tool_context import ToolExecutionContext
from src.agents.tool_registry import ToolRegistry
from src.runs.models import WorkflowRun

from .providers.fake_email import configured_provider_profile
from .schemas import OperationState, SyntheticEmailPayload
from .services import create_operation


@sync_to_async(thread_sensitive=True)
def _record(context: ToolExecutionContext, payload: SyntheticEmailPayload) -> dict:
    if not getattr(settings, "SIDE_EFFECTS_ENABLED", False):
        raise ValueError("External-operation recording is disabled")
    if context.tool_call_id != "tool" or context.owner_id is None:
        raise ValueError("External intent recording requires an owned explicit tool node")
    if not WorkflowRun.objects.filter(pk=context.run_id, workflow_id=context.workflow_id).exists():
        raise ValueError("The external intent does not identify its frozen workflow")
    profile = configured_provider_profile()
    operation = create_operation(
        owner_id=context.owner_id,
        run_id=context.run_id,
        node_id=context.node_id,
        intent_key=context.idempotency_key,
        provider=profile.provider,
        payload=payload.model_dump(mode="json"),
        policy=getattr(settings, "SIDE_EFFECTS_POLICY", "strict"),
        supports_idempotent_dispatch=profile.capabilities.supports_idempotent_dispatch,
        idempotency_window_seconds=profile.capabilities.idempotency_window_seconds,
        provider_binding_hash=profile.binding_hash,
    )
    return {
        "operation_id": str(operation.id),
        "intent_key": operation.intent_key,
        "operation_state": operation.state,
        "provider_acceptance_proven": operation.state == OperationState.ACCEPTED.value,
        "delivery_proven": False,
    }


@ToolRegistry.register(
    description="Record a synthetic email intent for separate reconciliation; does not send mail."
)
async def record_demo_email_intent(
    recipient_ref: Annotated[
        str, Field(pattern=r"^demo-recipient-[A-Za-z0-9_-]{1,48}$", max_length=64)
    ],
    correlation_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$", max_length=64)],
    template_id: Literal["demo_notification_v1"] = "demo_notification_v1",
    *,
    context: ToolExecutionContext,
) -> dict:
    """A completed workflow step proves durable recording, never delivery."""
    payload = SyntheticEmailPayload(
        recipient_ref=recipient_ref, correlation_id=correlation_id, template_id=template_id
    )
    return await _record(context, payload)
