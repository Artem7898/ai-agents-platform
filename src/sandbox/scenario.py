"""One real workflow and a bounded, network-free dispatch interruption per tester."""

import time
from uuid import uuid4

from asgiref.sync import async_to_sync
from django.contrib.auth.models import Permission, User
from django.db import transaction
from django.utils import timezone

from src.runs.management.commands.runworker import executor_handler
from src.runs.models import WorkflowRun
from src.runs.outbox import OutboxWorker
from src.runs.services import create_run_sync
from src.side_effects import services
from src.side_effects.api import DEMO_TOOL_ID
from src.side_effects.models import ExternalOperation
from src.side_effects.providers.base import Finding, ReconciliationFinding
from src.side_effects.schemas import OperationState
from src.workflows.models import Workflow


@transaction.atomic
def register_tester():
    owner = User.objects.create_user(username=f"tester-{uuid4().hex[:16]}")
    owner.user_permissions.add(
        Permission.objects.get(
            content_type__app_label="side_effects", codename="review_externaloperation"
        )
    )
    workflow = Workflow.objects.create(
        owner=owner,
        name="Synthetic notification",
        nodes=[
            {
                "id": "notify",
                "kind": "tool_exec",
                "tool_id": str(DEMO_TOOL_ID),
                "config": {
                    "arguments": {
                        "recipient_ref": "demo-recipient-sandbox",
                        "correlation_id": "synthetic-notification",
                    }
                },
            }
        ],
        edges=[],
        output_node_id="notify",
    )
    return owner, workflow.pk


def snapshot(owner, workflow_id):
    run = WorkflowRun.objects.filter(
        workflow_id=workflow_id, workflow__owner=owner, billing_owner=owner
    ).first()
    operation = ExternalOperation.objects.filter(owner=owner, run=run).first() if run else None
    return run, operation


def run_workflow(owner, workflow_id):
    run = create_run_sync(workflow_id, {}, owner, idempotency_key="sandbox-notification")
    async_to_sync(OutboxWorker.process_next_batch)(executor_handler, batch_size=1, run_ids=[run.pk])
    run.refresh_from_db()
    if run.status != "completed":
        raise services.StateConflict()


def interrupt_dispatch(operation: ExternalOperation):
    # Acquire a real, fenced dispatch lease. Deliberately omit both network I/O
    # and acknowledgement, then use normal recovery after the lease expires.
    if operation.state == OperationState.INTENT_RECORDED:
        claim = services.claim_dispatch(operation.pk, expected_version=operation.state_version)
        if claim is None:
            raise services.StateConflict()
        operation.refresh_from_db()
        if operation.lease_token != claim.token:
            raise services.StateConflict()
        # No transaction or row lock spans the wait. A disconnected client can
        # finish this step later without starting another attempt.
        delay = (operation.lease_expires_at - timezone.now()).total_seconds()
        time.sleep(max(0, min(delay, 3)))
    elif operation.state != OperationState.DISPATCHING:
        raise services.StateConflict()
    if services.expire_to_unknown(operation.pk).state != OperationState.OUTCOME_UNKNOWN:
        raise services.StateConflict()


@transaction.atomic
def check_retry(owner, operation: ExternalOperation):
    if operation.state != OperationState.OUTCOME_UNKNOWN or operation.policy != "strict":
        raise services.StateConflict()
    decision = services.queue_decision(
        operation_id=operation.pk,
        reviewer_id=owner.pk,
        decision="retry",
        reason="Test retry safety after a simulated lost response",
        expected_state_version=operation.state_version,
    )
    if decision.result != "queued":
        raise services.StateConflict()
    claim = services.claim_reconciliation(operation.pk)
    if claim is None:
        raise services.StateConflict()
    # Only the observation is synthetic. The coordinator's evidence checks,
    # decision outcome and versioned transition journal are the real ones.
    services.apply_reconciliation(
        operation.pk,
        claim.token,
        ReconciliationFinding(
            Finding.UNKNOWN, event_type="unknown", error_kind="sandbox_no_receipt"
        ),
    )
    result = services.prepare_authorized_retry(operation.pk)
    if result.state != OperationState.REVIEW_REQUIRED or result.retry_ready:
        raise services.SideEffectError("Unexpected retry policy result")
