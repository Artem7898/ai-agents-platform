"""Leased transactional outbox with fenced acknowledgement and crash recovery.

Delivery is at least once. Tools with external effects must honour the stable
idempotency key supplied by the executor; a process crash cannot roll them back.
"""

import asyncio
import uuid
from collections.abc import Callable, Collection, Coroutine
from datetime import timedelta
from typing import Any

import structlog
from asgiref.sync import sync_to_async
from django.conf import settings
from django.db import OperationalError, connection, transaction
from django.db.models import Q
from django.db.models.functions import Coalesce
from django.utils import timezone

from .exceptions import ExecutionLeaseLost, RetryableExecutionError
from .heartbeat import check_window, pulse
from .models import OutboxMessage, WorkflowRun
from .persistence import _append_locked

log = structlog.get_logger()
Handler = Callable[[str, dict[str, Any], uuid.UUID], Coroutine[Any, Any, None]]
TERMINAL = {"completed", "failed", "cancelled"}


def _lease_seconds() -> float:
    return float(getattr(settings, "OUTBOX_LEASE_SECONDS", 600))


def _locked(queryset):
    if connection.features.has_select_for_update_skip_locked:
        options = {"of": ("self",)} if connection.features.has_select_for_update_of else {}
        return queryset.select_for_update(skip_locked=True, **options)
    return queryset.select_for_update()


def _run_scope(run_ids: Collection[uuid.UUID | str] | None) -> tuple[uuid.UUID, ...] | None:
    if run_ids is None:
        return None
    # An empty explicit scope must never fall back to claiming every run.
    return tuple(uuid.UUID(str(run_id)) for run_id in run_ids)


def _other_delivery_owns_retry(run: WorkflowRun, message: OutboxMessage) -> bool:
    # The scheduler drives the whole saved graph on every resume. While a
    # transport retry owns this checkpoint, a sibling approval would execute
    # the very same node with a fresh attempt budget. Let the original command
    # advance first, even when both messages are due. Never stall cancellation.
    if run.status not in {"running", "pending"} or run.cancel_requested:
        return False
    if run.status == "pending" and not run.checkpoint:
        return False
    owner = (
        OutboxMessage.objects.filter(
            # An explicit access restoration replaces the exact held delivery.
            # It must recheck the original approval before siblings can run.
            Q(dedupe_key__startswith=f"access:{run.pk}:")
            | Q(last_error__startswith="llm_")
            | Q(last_error__startswith="knowledge_"),
            run=run,
            status__in=("pending", "processing"),
        )
        .order_by("available_at", "created_at", "pk")
        .values_list("pk", flat=True)
        .first()
    )
    return owner is not None and owner != message.pk


class _WorkspaceBusy(Exception):
    """Skip a contended owner for the rest of this poll."""


def _claim_workspace(run: WorkflowRun, has_alternative: Callable[[], bool]):
    from src.saas.access import workspace_for_run

    if connection.vendor != "postgresql":
        return workspace_for_run(run, for_update=True)

    # NOWAIT distinguishes contention from a legacy run with no workspace.
    # Roll back just the failed lock acquisition before trying other owners.
    try:
        with transaction.atomic():
            return workspace_for_run(run, for_update=True, nowait=True)
    except OperationalError as exc:
        if getattr(exc.__cause__, "sqlstate", None) != "55P03":
            raise
        if has_alternative():
            raise _WorkspaceBusy from exc

    # Only one owner has eligible work. Allow a short concurrent grant to
    # finish. Restore the caller's lock policy before checking live access.
    try:
        with transaction.atomic(), connection.cursor() as db:
            db.execute("SHOW lock_timeout")
            previous = db.fetchone()[0]
            db.execute("SET LOCAL lock_timeout = '250ms'")
            workspace = workspace_for_run(run, for_update=True)
            db.execute("SELECT set_config('lock_timeout', %s, true)", [previous])
            return workspace
    except OperationalError as exc:
        if getattr(exc.__cause__, "sqlstate", None) != "55P03":
            raise
        raise _WorkspaceBusy from exc


def _claim(
    batch_size: int, run_ids: Collection[uuid.UUID | str] | None = None
) -> list[OutboxMessage]:
    scope = _run_scope(run_ids)
    if batch_size < 1 or scope == ():
        return []
    now = timezone.now()
    query = OutboxMessage.objects.filter(
        Q(status="pending", available_at__lte=now)
        | Q(status="processing", lease_expires_at__lte=now)
    ).exclude(run__status="waiting_access")
    if scope is not None:
        query = query.filter(run_id__in=scope)
    # A keyset cursor advances past busy runs even if another worker keeps
    # their commands eligible. Hold at most one candidate per transaction.
    cursor = Q()
    full = Q()
    claimed = []
    while len(claimed) < batch_size:
        candidates = query.filter(cursor)
        if full:
            # Defer similar ordinary work only for this poll. Keep cleanup,
            # expired leases and different authorizations in the selection.
            candidates = candidates.alias(
                issued_at=Coalesce("authorization_issued_at", "created_at")
            ).exclude(
                full
                & Q(
                    status="pending",
                    run__cancel_requested=False,
                    attempts__lt=settings.OUTBOX_MAX_ATTEMPTS,
                )
                & ~Q(run__status__in=TERMINAL)
            )
        with transaction.atomic():
            message = _locked(candidates.order_by("available_at", "created_at", "pk")).first()
            if message is None:
                break
            cursor = (
                Q(available_at__gt=message.available_at)
                | Q(available_at=message.available_at, created_at__gt=message.created_at)
                | Q(
                    available_at=message.available_at,
                    created_at=message.created_at,
                    pk__gt=message.pk,
                )
            )
            run = _locked(WorkflowRun.objects.filter(pk=message.run_id)).first()
            if run is None or run.status == "waiting_access":
                continue
            message.run = run
            claimed_at = timezone.now()
            if message.status == "pending" and message.available_at > claimed_at:
                continue
            if message.status == "processing" and (
                not message.lease_expires_at or message.lease_expires_at > claimed_at
            ):
                continue
            if run.execution_token and run.lease_expires_at and run.lease_expires_at > claimed_at:
                continue
            if (
                run.status == "waiting_human"
                and not run.cancel_requested
                and run.execution_token is not None
                and run.execution_token != message.execution_token
            ):
                # Backoff can put the expired delivery *behind* another approval.
                # Retire it before a sibling changes the checkpoint that proves
                # it finished. Never wait on a command lock while holding the
                # run, or acknowledge an input the worker did not apply.
                previous = _locked(
                    OutboxMessage.objects.filter(
                        run=run,
                        execution_token=run.execution_token,
                        status="processing",
                        lease_expires_at__lte=claimed_at,
                    )
                ).first()
                if previous is None or not _reached_human_wait(run, previous):
                    continue
                _resolve_terminal(run, previous, expired=True)
            if _other_delivery_owns_retry(run, message):
                continue
            if _resolve_terminal(run, message, expired=True):
                continue
            from django.core.exceptions import PermissionDenied

            from src.saas.access import authorize_command_live
            from src.trials.contracts import TrialPolicyHold
            from src.trials.services import (
                assert_owner_entitlement,
                command_capacity_available,
                hold_run,
            )

            try:
                workspace = _claim_workspace(
                    run,
                    lambda owner_id=run.workflow.owner_id: (
                        bool(claimed)
                        or query.filter(cursor).exclude(run__workflow__owner_id=owner_id).exists()
                    ),
                )
                authorize_command_live(message, defer_legacy_review=True)
                if workspace is not None:
                    assert_owner_entitlement(run.billing_owner_id)
                if not command_capacity_available(run, message):
                    if workspace is not None:
                        grant = message.saas_authorization
                        # Resume permissions can depend on the individual
                        # ticket assignment, even for the same actor and role.
                        if grant.action == "runs_execute":
                            full |= Q(
                                run__saas_scope__workspace_id=workspace.pk,
                                saas_authorization__workspace_id=workspace.pk,
                                saas_authorization__actor_id=grant.actor_id,
                                saas_authorization__action=grant.action,
                                authorized_by_id=message.authorized_by_id,
                                # An older grant may predate a revocation even if
                                # its backoff makes it eligible later in this poll.
                                issued_at__gte=message.authorization_issued_at
                                or message.created_at,
                            )
                        log.info(
                            "outbox_capacity_deferred",
                            workspace_id=str(workspace.pk),
                            attempts=message.attempts,
                        )
                    continue
            except _WorkspaceBusy:
                query = query.exclude(run__workflow__owner_id=run.workflow.owner_id)
                continue
            except (TrialPolicyHold, PermissionDenied) as error:
                hold_run(
                    run, getattr(error, "code", "workspace_execution_revoked"), command=message
                )
                message.status = "completed"
                message.last_error = getattr(error, "code", "workspace_execution_revoked")
                message.execution_token = None
                message.lease_expires_at = None
                message.save(
                    update_fields=[
                        "status",
                        "last_error",
                        "execution_token",
                        "lease_expires_at",
                        "updated_at",
                    ]
                )
                run.execution_token = None
                run.lease_expires_at = None
                run.save(update_fields=["execution_token", "lease_expires_at", "updated_at"])
                continue
            claimed_at = timezone.now()
            token = uuid.uuid4()
            expiry = claimed_at + timedelta(seconds=_lease_seconds())
            message.status = "processing"
            message.attempts += 1
            message.locked_at = claimed_at
            message.lease_expires_at = expiry
            message.execution_token = token
            message.save(
                update_fields=[
                    "status",
                    "attempts",
                    "locked_at",
                    "lease_expires_at",
                    "execution_token",
                    "updated_at",
                ]
            )
            run.execution_token = token
            run.lease_expires_at = expiry
            run.save(update_fields=["execution_token", "lease_expires_at", "updated_at"])
            claimed.append(message)
    return claimed


def _reached_human_wait(run: WorkflowRun, message: OutboxMessage) -> bool:
    """Can the saved checkpoint prove this expired delivery finished its work?"""
    if message.status != "processing" or run.status != "waiting_human":
        return False
    if not run.checkpoint.get("waiting"):
        return False
    if message.topic == "run_workflow":
        return True
    # A resume can itself have reached the next approval, or the worker
    # might have died before applying it. Never discard an unapplied input.
    if message.topic != "resume_workflow":
        return False
    decision = message.payload.get("human_input", {})
    node = decision.get("node_id")
    recorded = run.checkpoint.get("human_inputs", {})
    return (
        node in run.checkpoint.get("completed", [])
        and node in recorded
        and recorded[node] == decision.get("input")
    )


def _resolve_terminal(
    run: WorkflowRun,
    message: OutboxMessage,
    *,
    expired: bool = False,
    error: str | None = None,
) -> bool:
    """Both rows are locked and ownership was checked by the caller.

    A committed cancellation wins over a new attempt or a retry-limit error.
    A terminal checkpoint may have committed just before the worker crashed.
    """
    exhausted = message.attempts >= int(getattr(settings, "OUTBOX_MAX_ATTEMPTS", 3))
    failed = False
    if run.status not in TERMINAL:
        if run.cancel_requested:
            run.status = "cancelled"
            run.save(update_fields=["status", "updated_at"])
            _append_locked(run, "status_changed", {"status": run.status}, None)
            log.info(
                "outbox_cancelled",
                run_id=str(run.pk),
                message_id=str(message.pk),
                attempts=message.attempts,
                exhausted=exhausted,
            )
        elif expired and _reached_human_wait(run, message):
            # The worker crashed after committing the wait but before ACK.
            # Only close its delivery, leaving any queued approvals intact.
            pass
        elif exhausted and (expired or error):
            failed = True
            reason = (
                "Retry limit reached after worker lease expired"
                if expired
                else "Worker retry limit reached"
            )
            if not expired and error and error.startswith(("llm_", "knowledge_")):
                reason = f"{reason}: {error}"
            run.status = "failed"
            run.checkpoint = {**run.checkpoint, "error": reason}
            run.save(update_fields=["status", "checkpoint", "updated_at"])
            _append_locked(run, "status_changed", {"status": run.status, "error": reason}, None)
        else:
            return False

    if run.execution_token == message.execution_token:
        run.execution_token = None
        run.lease_expires_at = None
        run.save(update_fields=["execution_token", "lease_expires_at", "updated_at"])
    message.status = "failed" if failed else "completed"
    message.last_error = (error or run.checkpoint["error"])[:2000] if failed else ""
    message.execution_token = None
    message.lease_expires_at = None
    message.save(
        update_fields=["status", "last_error", "execution_token", "lease_expires_at", "updated_at"]
    )
    return True


def _heartbeat(message_id: uuid.UUID, token: uuid.UUID) -> bool:
    with transaction.atomic():
        message = OutboxMessage.objects.select_for_update().get(pk=message_id)
        run = WorkflowRun.objects.select_for_update().get(pk=message.run_id)
        check_window()
        # A row-lock wait can outlive the lease. Check the clock only after both
        # locks are held, otherwise an expired worker could revive itself.
        now = timezone.now()
        expiry = now + timedelta(seconds=_lease_seconds())
        if message.status != "processing" or message.execution_token != token:
            return False
        if not message.lease_expires_at or message.lease_expires_at <= now:
            return False
        if run.execution_token != token or not run.lease_expires_at or run.lease_expires_at <= now:
            return False
        message.lease_expires_at = expiry
        message.save(update_fields=["lease_expires_at", "updated_at"])
        run.lease_expires_at = expiry
        run.save(update_fields=["lease_expires_at", "updated_at"])
        check_window()
        return True


def _finish(message_id: uuid.UUID, token: uuid.UUID, error: str | None) -> bool:
    with transaction.atomic():
        message = OutboxMessage.objects.select_for_update().get(pk=message_id)
        run = WorkflowRun.objects.select_for_update().get(pk=message.run_id)
        if message.execution_token != token or run.execution_token != token:
            return False
        if message.status != "processing":
            return False
        now = timezone.now()
        if (
            not message.lease_expires_at
            or message.lease_expires_at <= now
            or not run.lease_expires_at
            or run.lease_expires_at <= now
        ):
            return False
        if _resolve_terminal(run, message, error=error):
            return True
        if error:
            message.last_error = error[:2000]
            message.status = "pending"
            delay = min(2**message.attempts, 60)
            message.available_at = now + timedelta(seconds=delay)
            transaction.on_commit(
                lambda: log.info(
                    "outbox_retry_scheduled",
                    message_id=str(message.pk),
                    run_id=str(run.pk),
                    attempt=message.attempts,
                    delay_seconds=delay,
                )
            )
        else:
            message.status = "completed"
            message.last_error = ""
            if run.status == "waiting_access":
                message.attempts = max(0, message.attempts - 1)
        message.execution_token = None
        message.lease_expires_at = None
        message.save(
            update_fields=[
                "status",
                "attempts",
                "last_error",
                "available_at",
                "execution_token",
                "lease_expires_at",
                "updated_at",
            ]
        )
        # Compare-and-clear: a late worker must never release a successor's lease.
        WorkflowRun.objects.filter(pk=run.pk, execution_token=token).update(
            execution_token=None, lease_expires_at=None
        )
        return True


class OutboxPublisher:
    @staticmethod
    async def publish(topic: str, payload: dict[str, Any]) -> uuid.UUID:
        """Compatibility helper; business writes use services' single transaction."""
        run_id = uuid.UUID(str(payload["run_id"]))
        message = await OutboxMessage.objects.acreate(run_id=run_id, topic=topic, payload=payload)
        return message.id


class OutboxWorker:
    @staticmethod
    async def process_next_batch(
        executor_coroutine: Handler,
        batch_size: int = 10,
        *,
        run_ids: Collection[uuid.UUID | str] | None = None,
    ) -> int:
        scope = _run_scope(run_ids)
        processed = 0
        for _ in range(batch_size):
            messages = await sync_to_async(_claim, thread_sensitive=True)(1, scope)
            if not messages:
                break
            message = messages[0]
            token = message.execution_token
            assert token is not None
            command_task = asyncio.create_task(
                executor_coroutine(message.topic, message.payload, token)
            )

            stop = asyncio.Event()
            assert message.lease_expires_at is not None
            heartbeat_task = asyncio.create_task(
                pulse(
                    message.pk, token, message.lease_expires_at, _lease_seconds(), stop, _heartbeat
                )
            )
            error = None
            lease_lost = False
            try:
                await asyncio.wait(
                    {command_task, heartbeat_task}, return_when=asyncio.FIRST_COMPLETED
                )
                # Resolve an in-flight renewal even if the handler finished in
                # the same loop iteration. An ambiguous lease always wins.
                stop.set()
                try:
                    lease_lost = not await heartbeat_task
                except Exception as exc:
                    lease_lost = True
                    log.warning(
                        "outbox_heartbeat_failed",
                        message_id=str(message.id),
                        error_type=type(exc).__name__,
                    )
                if not lease_lost:
                    await command_task
            except asyncio.CancelledError:
                # Leave processing until lease expiry on worker shutdown.
                raise
            except ExecutionLeaseLost:
                lease_lost = True
            except RetryableExecutionError as exc:
                error = str(exc)
            except Exception as exc:
                error = "worker_task_failed"
                log.error(
                    "outbox_task_failed",
                    message_id=str(message.id),
                    run_id=str(message.run_id),
                    attempt=message.attempts,
                    error_type=type(exc).__name__,
                )
            finally:
                for task in (command_task, heartbeat_task):
                    if not task.done():
                        task.cancel()
                await asyncio.gather(command_task, heartbeat_task, return_exceptions=True)
            if lease_lost:
                log.warning("outbox_lease_lost", message_id=str(message.id))
                continue
            acknowledged = await sync_to_async(_finish, thread_sensitive=True)(
                message.id, token, error
            )
            if not acknowledged:
                log.warning("outbox_lease_lost", message_id=str(message.id))
            elif error is None:
                processed += 1
        return processed
