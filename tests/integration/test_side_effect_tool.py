"""The new managed tool records an intent without changing legacy execution."""

from importlib import import_module
from uuid import UUID, uuid4, uuid5

import pytest
from django.contrib.auth import get_user_model

from src.agents.tool_context import ToolExecutionContext
from src.agents.tool_registry import ToolRegistry
from src.runs.management.commands.runworker import executor_handler
from src.runs.outbox import OutboxWorker
from src.runs.services import create_run
from src.side_effects.models import ExternalAttempt, ExternalOperation
from src.workflows.models import Workflow

TOOL_NAME = "record_demo_email_intent"
TOOL_ID = uuid5(UUID("9f2b24fe-fbe1-4ef9-8d8a-196eb378a659"), TOOL_NAME)
PAYLOAD = {"recipient_ref": "demo-recipient-operator", "correlation_id": "synthetic-001"}

pytestmark = [pytest.mark.asyncio, pytest.mark.django_db(transaction=True)]


@pytest.fixture
def managed_tool(settings, monkeypatch):
    settings.SIDE_EFFECTS_ENABLED = True
    settings.SIDE_EFFECTS_DEMO_PROVIDER_URL = "http://127.0.0.1:19651"
    settings.SIDE_EFFECTS_DEMO_PROVIDER_TOKEN = "synthetic-test-token-only"
    settings.SIDE_EFFECTS_POLICY = "strict"
    for attribute in ("_executors", "_definitions", "_argument_models", "_context_parameters"):
        monkeypatch.setattr(ToolRegistry, attribute, dict(getattr(ToolRegistry, attribute)))
    # Other integration fixtures may have registered an implementation with the
    # same deterministic name. Test the actual managed function, then restore it.
    for attribute in ("_executors", "_definitions", "_argument_models", "_context_parameters"):
        getattr(ToolRegistry, attribute).pop(TOOL_NAME, None)
    module = import_module("src.side_effects.tools")
    if TOOL_NAME not in ToolRegistry._executors:
        ToolRegistry.register(description="Synthetic external intent")(
            module.record_demo_email_intent
        )
    return module.record_demo_email_intent


async def test_real_outbox_can_finish_intent_recording_without_claiming_acceptance(managed_tool):
    owner = await get_user_model().objects.acreate(username="managed-effect-owner")
    workflow = await Workflow.objects.acreate(
        owner=owner,
        name="Managed synthetic intent",
        nodes=[
            {
                "id": "notify",
                "kind": "tool_exec",
                "tool_id": str(TOOL_ID),
                "config": {"arguments": PAYLOAD},
            }
        ],
        edges=[],
        output_node_id="notify",
    )
    run = await create_run(workflow.pk, {}, owner)
    assert await OutboxWorker.process_next_batch(executor_handler, run_ids=[run.pk]) == 1
    await run.arefresh_from_db()
    operation = await ExternalOperation.objects.aget(run=run)
    assert run.status == "completed"
    assert operation.state == "intent_recorded"
    assert operation.attempt_count == 0
    assert await ExternalAttempt.objects.acount() == 0
    result = run.output_data["result"]
    assert result["operation_id"] == str(operation.pk)
    assert result["provider_acceptance_proven"] is False
    assert result["delivery_proven"] is False
    context = ToolExecutionContext(
        run_id=run.pk,
        workflow_id=workflow.pk,
        node_id="notify",
        tool_call_id="tool",
        owner_id=owner.pk,
        idempotency_key=f"{run.pk}:notify:tool",
    )
    assert (await managed_tool(**PAYLOAD, context=context))["operation_id"] == str(operation.pk)
    assert await ExternalOperation.objects.acount() == 1


async def test_disabled_managed_tool_rejects_recording_without_a_database_write(
    managed_tool, settings
):
    settings.SIDE_EFFECTS_ENABLED = False
    context = ToolExecutionContext(
        run_id=uuid4(),
        workflow_id=uuid4(),
        node_id="notify",
        tool_call_id="tool",
        owner_id=1,
        idempotency_key="disabled-synthetic-intent",
    )
    with pytest.raises(ValueError, match="disabled"):
        await managed_tool(**PAYLOAD, context=context)
    assert await ExternalOperation.objects.acount() == 0


async def test_model_selected_call_cannot_use_explicit_managed_intent_node(managed_tool):
    context = ToolExecutionContext(
        run_id=uuid4(),
        workflow_id=uuid4(),
        node_id="notify",
        tool_call_id="model-call-1",
        owner_id=1,
        idempotency_key="model-selected-call",
    )
    with pytest.raises(ValueError, match="explicit tool node"):
        await managed_tool(**PAYLOAD, context=context)
    assert await ExternalOperation.objects.acount() == 0
