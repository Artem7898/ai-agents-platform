"""Separate bounded coordination of synthetic external operations.

The existing workflow outbox is not a delivery receipt. This worker only owns
external-operation leases. A reclaimed dispatch always reconciles its outcome;
it never turns an expired lease directly into another network send.
"""

import asyncio
import uuid
from collections.abc import Awaitable, Callable, Collection
from contextlib import suppress

import structlog
from asgiref.sync import sync_to_async
from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from . import services
from .models import ExternalOperation
from .providers.base import Finding, ProviderAdapter, ReconciliationFinding
from .providers.fake_email import configured_provider, configured_provider_profile
from .schemas import OperationState

log = structlog.get_logger()


def _scope(operation_ids: Collection[uuid.UUID | str] | None):
    if operation_ids is None:
        return None
    if len(operation_ids) > 1000:
        raise ValueError("The external worker scope is too large")
    return tuple(uuid.UUID(str(value)) for value in operation_ids)


@sync_to_async(thread_sensitive=True)
def _snapshot(operation_id):
    return (
        ExternalOperation.objects.filter(pk=operation_id)
        .values("id", "state", "provider", "provider_binding_hash")
        .first()
    )


@sync_to_async(thread_sensitive=True)
def _due_operations(batch_size: int, scope):
    now = timezone.now()
    query = ExternalOperation.objects.filter(
        Q(state=OperationState.INTENT_RECORDED)
        | Q(
            state__in=[OperationState.DISPATCHING, OperationState.RECONCILING],
            lease_expires_at__lte=now,
        )
        | Q(state=OperationState.RETRY_AUTHORIZED)
        | Q(
            state__in=[OperationState.OUTCOME_UNKNOWN, OperationState.REVIEW_REQUIRED],
            next_reconcile_at__lte=now,
        )
        | Q(state=OperationState.NOT_ACCEPTED_PROVEN, pending_decision__isnull=False)
    )
    if scope is not None:
        query = query.filter(pk__in=scope)
    return list(query.order_by("created_at", "id").values_list("id", flat=True)[:batch_size])


async def _leased_observation(
    claim: services.OperationClaim,
    observe: Callable[[], Awaitable[ReconciliationFinding]],
) -> ReconciliationFinding | None:
    """Cancel I/O when ownership is lost; stale work cannot acknowledge success."""

    async def request():
        return await observe()

    observation_task = asyncio.create_task(request())

    async def pulse():
        interval = max(0.05, float(getattr(settings, "SIDE_EFFECTS_LEASE_SECONDS", 30)) / 3)
        while True:
            await asyncio.sleep(interval)
            alive = await sync_to_async(services.heartbeat, thread_sensitive=True)(
                claim.operation_id, claim.token
            )
            if not alive:
                return

    heartbeat_task = asyncio.create_task(pulse())
    try:
        done, _ = await asyncio.wait(
            {observation_task, heartbeat_task}, return_when=asyncio.FIRST_COMPLETED
        )
        if heartbeat_task in done:
            # Concurrent acceptance or a successor can invalidate this lease.
            # Even if network completion is also ready, only the fenced DB
            # completion path may acknowledge it, so discard an uncertain lease.
            try:
                heartbeat_task.result()
            except Exception as error:
                log.warning(
                    "external_operation_heartbeat_failed",
                    operation_id=str(claim.operation_id),
                    error_type=type(error).__name__,
                )
            return None
        try:
            return observation_task.result()
        except Exception as error:
            # Provider exceptions must not smuggle response bodies or credentials
            # into attempts, event logs or the command's traceback.
            log.warning(
                "external_provider_observation_failed",
                operation_id=str(claim.operation_id),
                error_type=type(error).__name__,
            )
            return ReconciliationFinding(
                Finding.UNKNOWN, event_type="unknown", error_kind="provider_observation_error"
            )
    finally:
        for task in (observation_task, heartbeat_task):
            task.cancel()
        for task in (observation_task, heartbeat_task):
            with suppress(asyncio.CancelledError, Exception):
                await task


async def _dispatch(claim: services.DispatchClaim, adapter: ProviderAdapter) -> None:
    if claim.provider_binding_hash != adapter.binding_hash:
        # A process-local configuration change cannot repoint an existing
        # intent. Leave the claim to expire; its replacement will hold it.
        return
    if not await sync_to_async(services.is_dispatch_current, thread_sensitive=True)(
        claim.operation_id, claim.token
    ):
        return
    payload = services.canonical_payload_bytes(claim.payload)
    result = await _leased_observation(
        claim, lambda: adapter.send(intent_key=claim.intent_key, payload=payload)
    )
    if result is not None:
        try:
            await sync_to_async(services.complete_attempt, thread_sensitive=True)(
                claim.operation_id, claim.token, result
            )
        except services.StaleLease:
            # Receipt ingestion can win the race after the final local guard.
            # Its acceptance remains authoritative; this stale worker is silent.
            return


async def process_operation(
    operation_id: uuid.UUID | str, *, adapter: ProviderAdapter | None = None
) -> bool:
    """Perform at most one reconciliation and one authorized dispatch.

    UNKNOWN never authorizes a strict-policy retry. Tests may inject the same
    configured fake provider with an instrumented transport, not a provider URL
    or capabilities supplied by the workflow/model.
    """
    if not getattr(settings, "SIDE_EFFECTS_ENABLED", False):
        return False
    operation_id = uuid.UUID(str(operation_id))
    snapshot = await _snapshot(operation_id)
    if snapshot is None or snapshot["state"] in {OperationState.ACCEPTED, OperationState.HELD}:
        return False
    current_profile = configured_provider_profile()
    if (
        snapshot["provider"] != current_profile.provider
        or snapshot["provider_binding_hash"] != current_profile.binding_hash
    ):
        await sync_to_async(services.hold_for_provider_change, thread_sensitive=True)(operation_id)
        return True
    adapter = adapter or configured_provider()
    if adapter.binding_hash != current_profile.binding_hash:
        raise services.SideEffectError("The provider adapter differs from its frozen binding")
    if snapshot["state"] == OperationState.INTENT_RECORDED:
        claim = await sync_to_async(services.claim_dispatch, thread_sensitive=True)(operation_id)
        if claim is None:
            return False
        await _dispatch(claim, adapter)
        return True

    # This also expires a crashed DISPATCHING/RECONCILING lease to UNKNOWN.
    # It must run in the same --once invocation as the subsequent lookup.
    claim = await sync_to_async(services.claim_reconciliation, thread_sensitive=True)(operation_id)
    if claim is None:
        return False
    if claim.provider_binding_hash != adapter.binding_hash:
        return True
    finding = await _leased_observation(
        claim,
        lambda: adapter.reconcile(
            intent_key=claim.intent_key,
            provider_reference=claim.provider_reference,
            payload_hash=claim.payload_hash,
        ),
    )
    if finding is None:
        return True
    try:
        await sync_to_async(services.apply_reconciliation, thread_sensitive=True)(
            operation_id, claim.token, finding
        )
    except services.StaleLease:
        return True
    await sync_to_async(services.prepare_authorized_retry, thread_sensitive=True)(operation_id)
    dispatch = await sync_to_async(services.claim_dispatch, thread_sensitive=True)(operation_id)
    if dispatch is not None:
        await _dispatch(dispatch, adapter)
    return True


async def process_batch(
    batch_size: int = 5, *, operation_ids: Collection[uuid.UUID | str] | None = None
) -> int:
    if type(batch_size) is not int or not 1 <= batch_size <= 100:
        raise ValueError("External worker batch size must be between 1 and 100")
    scope = _scope(operation_ids)
    if not getattr(settings, "SIDE_EFFECTS_ENABLED", False):
        return 0
    operation_ids = await _due_operations(batch_size, scope)
    processed = 0
    for operation_id in operation_ids:
        if await process_operation(operation_id):
            processed += 1
    return processed
