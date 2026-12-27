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
from django.db import OperationalError, connection
from django.db.models import F, Q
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


_SNAPSHOT_FIELDS = (
    "id",
    "state",
    "state_version",
    "created_at",
    "provider",
    "provider_binding_hash",
)


@sync_to_async(thread_sensitive=True)
def _snapshot(operation_id):
    return ExternalOperation.objects.only(*_SNAPSHOT_FIELDS).filter(pk=operation_id).first()


def _due_query(scope, now):
    # Cancelled send grants cannot consume a batch slot. Read-only lookup
    # work and expired leases remain eligible even after a withdrawal.
    valid_grant = Q(
        pending_decision_id=F("current_approval_id"),
        pending_decision__operation_id=F("pk"),
        pending_decision__result="queued",
        pending_decision__request_id=None,
        pending_decision__revocation__isnull=True,
    )
    initial = Q(state=OperationState.INTENT_RECORDED) & (
        Q(
            requires_initial_approval=False,
            attempt_count=0,
            pending_decision_id=None,
            current_approval_id=None,
        )
        | (valid_grant & Q(pending_decision__decision="approve"))
    )
    query = ExternalOperation.objects.filter(
        initial
        | Q(
            state__in=[
                OperationState.CLAIMED,
                OperationState.DISPATCHING,
                OperationState.RECONCILING,
            ],
            lease_expires_at__lte=now,
        )
        | (
            # A worker can stop after committing UNKNOWN but before preparing
            # the pending retry. The final automatic lookup clears the timer,
            # yet the decision still owns a separate, bounded lookup budget.
            (
                Q(state=OperationState.RETRY_AUTHORIZED)
                | Q(state=OperationState.REVIEW_REQUIRED, next_reconcile_at=None)
            )
            & Q(pending_decision__decision="retry")
            & valid_grant
        )
        | Q(
            state__in=[OperationState.OUTCOME_UNKNOWN, OperationState.REVIEW_REQUIRED],
            next_reconcile_at__lte=now,
        )
        | Q(state=OperationState.NOT_ACCEPTED_PROVEN, pending_decision__isnull=False)
    )
    if scope is not None:
        query = query.filter(pk__in=scope)
    return query


@sync_to_async(thread_sensitive=True)
def _due_operations(batch_size: int, scope, *, cutoff=None, after=None):
    """Read suggestions only. A snapshot cannot authorize provider I/O."""
    query = _due_query(scope, cutoff or timezone.now()).order_by("created_at", "id")
    if cutoff is None:
        # Retain the read-only list of IDs used by recovery diagnostics.
        return list(query.values_list("id", flat=True)[:batch_size])
    if after is not None:
        query = query.filter(
            Q(created_at__gt=after.created_at) | Q(created_at=after.created_at, id__gt=after.id)
        )
    return list(query.filter(created_at__lte=cutoff).only(*_SNAPSHOT_FIELDS)[:batch_size])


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
    payload = services.canonical_payload_bytes(claim.payload)
    if claim.approval_id:
        allowed = await sync_to_async(services.begin_dispatch, thread_sensitive=True)(
            claim.operation_id,
            claim.attempt_id,
            claim.token,
            payload=payload,
            intent_key=claim.intent_key,
            provider_binding_hash=adapter.binding_hash,
        )
    else:
        allowed = await sync_to_async(services.is_dispatch_current, thread_sensitive=True)(
            claim.operation_id, claim.token
        )
    if not allowed:
        return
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
    snapshot = await _snapshot(uuid.UUID(str(operation_id)))
    if snapshot is None or snapshot.state in {OperationState.ACCEPTED, OperationState.HELD}:
        return False
    return await _process(snapshot, adapter=adapter)


def _worker_claim(claim_fn, operation_id, guard):
    # async_to_sync can return here on a caller's thread with an open atomic
    # block. Neither dispatch nor a provider lookup may inherit that block.
    if not connection.get_autocommit():
        raise RuntimeError("Worker claims must commit before contacting the provider")
    return claim_fn(operation_id, if_available=guard)


async def _try_claim(claim_fn, operation_id, guard: services.ClaimGuard | None):
    try:
        return await sync_to_async(_worker_claim, thread_sensitive=True)(
            claim_fn, operation_id, guard
        )
    except (services.StateConflict, ExternalOperation.DoesNotExist):
        if guard is None:
            raise
    except OperationalError as exc:
        # NOWAIT reports a busy row only. Never hide other database failures.
        if guard is None or getattr(exc.__cause__, "sqlstate", None) != "55P03":
            raise
        log.info("external_operation_busy", operation_id=str(operation_id))
    return None


async def _process(snapshot: ExternalOperation, *, adapter=None, from_batch=False, scope=None):
    operation_id = snapshot.pk
    current_profile = configured_provider_profile()

    def still_due(locked: ExternalOperation, expected: ExternalOperation = snapshot) -> bool:
        # Called inside the claim transaction after acquiring the ordered locks.
        return (
            locked.pk == operation_id
            and locked.state == expected.state
            and locked.state_version == expected.state_version
            and locked.provider == expected.provider
            and locked.provider_binding_hash == expected.provider_binding_hash
            and configured_provider_profile().binding_hash == current_profile.binding_hash
            and _due_query(scope, timezone.now()).filter(pk=locked.pk).exists()
        )

    guard = still_due if from_batch else None
    dispatching = snapshot.state == OperationState.INTENT_RECORDED
    if (
        snapshot.provider != current_profile.provider
        or snapshot.provider_binding_hash != current_profile.binding_hash
    ):
        return await _try_claim(services.hold_for_provider_change, operation_id, guard) is not None
    adapter = adapter or configured_provider()
    if adapter.binding_hash != current_profile.binding_hash:
        raise services.SideEffectError("The provider adapter differs from its frozen binding")
    # The reconciliation claim expires a crashed dispatch before acquiring
    # the lookup lease, all in the same --once pass.
    claim_fn = services.claim_dispatch if dispatching else services.claim_reconciliation
    claim = await _try_claim(claim_fn, operation_id, guard)
    if claim is None:
        return False
    if dispatching:
        await _dispatch(claim, adapter)
        return True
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
        observed = await sync_to_async(services.apply_reconciliation, thread_sensitive=True)(
            operation_id, claim.token, finding
        )
    except services.StaleLease:
        return True
    if observed.pending_decision_id is None:
        return True
    # The observation is already durable. A concurrent decision or a busy
    # parent can defer the reviewed retry without losing the provider evidence.
    prepared = await _try_claim(
        services.prepare_authorized_retry,
        operation_id,
        (lambda locked: locked.state_version == observed.state_version) if from_batch else None,
    )
    if prepared is None or not prepared.retry_ready:
        return True
    dispatch = await _try_claim(
        services.claim_dispatch,
        operation_id,
        (lambda locked: still_due(locked, prepared)) if from_batch else None,
    )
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
    # Keep the time horizon fixed and advance even when a contender wins.
    # The immutable keyset also excludes zero-backoff repeats in this pass.
    cutoff = timezone.now()
    after = None
    processed = 0
    while processed < batch_size:
        limit = batch_size - processed
        candidates = await _due_operations(limit, scope, cutoff=cutoff, after=after)
        for candidate in candidates:
            if await _process(candidate, from_batch=True, scope=scope):
                processed += 1
        if len(candidates) < limit:
            break
        after = candidates[-1]
    return processed
