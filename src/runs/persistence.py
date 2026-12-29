"""Short, synchronous transactions behind the executor's async boundary."""

import copy
import uuid
from typing import Any

from asgiref.sync import sync_to_async
from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from src.runs.exceptions import CancellationRequested, ExecutionLeaseLost, RunStateConflict
from src.runs.models import OutboxMessage, RunEvent, WorkflowRun
from src.runs.schemas import EventType, RunStatus

_TRANSITIONS = {
    RunStatus.PENDING.value: {
        RunStatus.PENDING.value,
        RunStatus.RUNNING.value,
        RunStatus.WAITING_ACCESS.value,
        RunStatus.FAILED.value,
        RunStatus.CANCELLED.value,
    },
    RunStatus.RUNNING.value: {
        RunStatus.RUNNING.value,
        RunStatus.WAITING_HUMAN.value,
        RunStatus.WAITING_ACCESS.value,
        RunStatus.COMPLETED.value,
        RunStatus.FAILED.value,
        RunStatus.CANCELLED.value,
    },
    RunStatus.WAITING_HUMAN.value: {
        RunStatus.WAITING_HUMAN.value,
        RunStatus.WAITING_ACCESS.value,
        RunStatus.RUNNING.value,
        RunStatus.FAILED.value,
        RunStatus.CANCELLED.value,
    },
    RunStatus.WAITING_ACCESS.value: {
        RunStatus.WAITING_ACCESS.value,
        RunStatus.RUNNING.value,
        RunStatus.CANCELLED.value,
    },
    RunStatus.COMPLETED.value: {RunStatus.COMPLETED.value},
    RunStatus.FAILED.value: {RunStatus.FAILED.value},
    RunStatus.CANCELLED.value: {RunStatus.CANCELLED.value},
}


def _assert_lease(run: WorkflowRun, token: uuid.UUID | None) -> None:
    if token is None:
        if run.execution_token is not None:
            raise ExecutionLeaseLost("An active run requires its execution token")
        return
    if (
        run.execution_token != token
        or run.lease_expires_at is None
        or run.lease_expires_at <= timezone.now()
    ):
        raise ExecutionLeaseLost("The run execution lease has expired or changed")


def _append_locked(
    run: WorkflowRun,
    event_type: str,
    payload: dict[str, Any],
    context_snapshot: dict[str, Any] | None,
) -> RunEvent:
    # Every writer locks the parent row, including the first event where no
    # child rows yet exist. The unique constraint remains the final guard.
    latest = RunEvent.objects.filter(run=run).aggregate(latest=Max("sequence"))["latest"] or 0
    return RunEvent.objects.create(
        run=run,
        sequence=latest + 1,
        event_type=event_type,
        payload=copy.deepcopy(payload),
        context_snapshot=copy.deepcopy(context_snapshot),
    )


@sync_to_async(thread_sensitive=True)
def load_run(run_id: uuid.UUID) -> WorkflowRun:
    return WorkflowRun.objects.select_related("workflow").get(id=run_id)


@sync_to_async(thread_sensitive=True)
def append_event(
    run_id: uuid.UUID,
    event_type: str,
    payload: dict[str, Any],
    context_snapshot: dict[str, Any] | None = None,
    *,
    execution_token: uuid.UUID | None = None,
) -> RunEvent:
    with transaction.atomic():
        run = WorkflowRun.objects.select_for_update().get(id=run_id)
        _assert_lease(run, execution_token)
        return _append_locked(run, event_type, payload, context_snapshot)


@sync_to_async(thread_sensitive=True)
def save_progress(
    run_id: uuid.UUID,
    *,
    status: str,
    checkpoint: dict[str, Any],
    output_data: dict[str, Any] | None = None,
    execution_token: uuid.UUID | None = None,
    hold_reason: str | None = None,
    node_failure: dict[str, Any] | None = None,
    tool_validation_failure: dict[str, Any] | None = None,
    resumed_node_id: str | None = None,
    node_event: tuple[EventType, dict[str, Any]] | None = None,
) -> None:
    with transaction.atomic():
        run = WorkflowRun.objects.select_for_update().get(id=run_id)
        _assert_lease(run, execution_token)
        if status not in _TRANSITIONS.get(run.status, set()):
            raise RunStateConflict(f"Cannot transition run from {run.status} to {status}")
        if run.cancel_requested and status != RunStatus.CANCELLED.value:
            raise CancellationRequested("The run owner requested cancellation")
        if resumed_node_id is not None and (
            status != RunStatus.RUNNING.value
            or resumed_node_id in run.checkpoint.get("human_inputs", {})
            or resumed_node_id not in checkpoint.get("human_inputs", {})
            or resumed_node_id not in checkpoint.get("completed", [])
        ):
            raise RunStateConflict("Expected a newly completed human approval")
        if status == RunStatus.CANCELLED.value and run.checkpoint:
            # An owner can cancel after the executor has updated its local
            # checkpoint, but before the corresponding event was committed.
            # Keep the last durable graph transition and refresh accounting only.
            checkpoint = {
                **run.checkpoint,
                **{
                    key: checkpoint[key]
                    for key in ("usage", "elapsed_seconds")
                    if key in checkpoint
                },
            }
        previous = run.status
        run.status = status
        run.checkpoint = copy.deepcopy(checkpoint)
        fields = ["status", "checkpoint", "updated_at"]
        if status == RunStatus.COMPLETED.value:
            run.output_data = copy.deepcopy(output_data)
            fields.append("output_data")
        run.save(update_fields=fields)
        if status != previous:
            if status == RunStatus.FAILED.value and node_failure is not None:
                # Keep the diagnosis and terminal checkpoint under the same lease and commit.
                if tool_validation_failure is not None:
                    _append_locked(
                        run, EventType.TOOL_VALIDATION_FAILED.value, tool_validation_failure, None
                    )
                _append_locked(run, EventType.NODE_FAILED.value, node_failure, None)
            payload: dict[str, Any] = {"status": status}
            if status == RunStatus.WAITING_ACCESS.value and hold_reason is not None:
                payload["reason"] = hold_reason
            if status == RunStatus.WAITING_ACCESS.value and execution_token is not None:
                command_id = (
                    OutboxMessage.objects.filter(
                        run=run, execution_token=execution_token, status="processing"
                    )
                    .values_list("pk", flat=True)
                    .first()
                )
                if command_id is not None:
                    # Commit the exact held command with the checkpoint. A
                    # later queued approval must never replace this intent.
                    payload["held_command_id"] = str(command_id)
            if status == RunStatus.FAILED.value and checkpoint.get("error"):
                payload["error"] = checkpoint["error"]
            _append_locked(run, EventType.STATUS_CHANGED.value, payload, None)
            if status == RunStatus.COMPLETED.value:
                from src.triage.handoffs import route_completed_handoff

                route_completed_handoff(run)
        # Recovery skips work already present in the checkpoint. Its timeline
        # must therefore be durable before another worker can read that state.
        if node_event is not None:
            kind, details = node_event
            snapshot = checkpoint["context"] if kind == EventType.NODE_EXIT else None
            _append_locked(run, kind.value, details, snapshot)
        # A redelivered command skips a recorded decision. Its journal must
        # already exist, even when the run was running before this approval.
        if resumed_node_id is not None:
            node = {"node_id": resumed_node_id}
            _append_locked(run, EventType.HITL_RESUMED.value, node, None)
            _append_locked(run, EventType.NODE_EXIT.value, node, checkpoint["context"])
