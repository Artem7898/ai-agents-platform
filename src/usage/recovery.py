"""Conservative accounting after process death. No provider calls or retries."""

import asyncio
from collections.abc import Callable
from datetime import datetime, timedelta
from uuid import UUID

import structlog
from django.conf import settings
from django.db import connection, connections, transaction
from django.db.models import Q
from django.utils import timezone

from src.runs.models import OutboxMessage
from src.runs.persistence import _append_locked
from src.usage.models import LLMInvocation
from src.usage.services import _cancel_unsent_locked, _locked

log = structlog.get_logger()
_STATES = ("reserved", "dispatched")


def _lease_skip_reason(run, token, now):
    if token is None or (run.execution_token is None) != (run.lease_expires_at is None):
        return "skipped_unverifiable"
    if run.execution_token == token and run.lease_expires_at > now:
        return "skipped_active"
    # All lease writers need the run lock. Inspect, but never lock the outbox
    # after locking the run, or contend for ownership of a successor command.
    commands = OutboxMessage.objects.filter(run=run, execution_token=token)
    for status, deadline in commands.values_list("status", "lease_expires_at"):
        if status != "processing" or deadline is None or deadline > now:
            return "skipped_unverifiable"
    return None


def _consistent(item, period, window, trial):
    sent = item.dispatched_at is not None
    if sent != (item.status == "dispatched") or item.usage_status != "unknown":
        return False
    if any(
        value is not None
        for value in (
            item.provider_request_id,
            item.error_code,
            item.prompt_tokens,
            item.completion_tokens,
            item.total_tokens,
            item.cost,
        )
    ):
        return False
    if window is not None and window.quota.owner_id != item.owner_id:
        return False
    if period is not None and period.subscription.account.owner_id != item.owner_id:
        return False
    if trial is None:
        if (
            item.trial_funding
            or item.trial_cost_reservation_active
            or item.trial_settled_platform_cost is not None
            or item.trial_reserved_platform_cost
        ):
            return False
    elif trial.workspace.owner_id != item.owner_id:
        return False
    elif item.trial_funding == "platform":
        if (
            not item.trial_cost_reservation_active
            or item.trial_settled_platform_cost is not None
            or trial.reserved_platform_cost < item.trial_reserved_platform_cost
        ):
            return False
    elif (
        item.trial_funding not in ("local", "byok")
        or item.trial_cost_reservation_active
        or item.trial_reserved_platform_cost
        or item.trial_settled_platform_cost != 0
    ):
        return False
    return all(
        bucket.reserved_tokens >= item.reserved_tokens
        and (bucket.used_calls if sent else bucket.reserved_calls) >= 1
        for bucket in (period, window, trial)
        if bucket is not None
    )


@transaction.atomic
def reconcile_one(invocation_id: UUID, *, cutoff: datetime, apply: bool = False) -> str:
    """Revalidate under the same locks as dispatch, settlement and manual review."""
    if connection.vendor == "postgresql":
        # A busy ledger must not monopolize the background thread indefinitely.
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL lock_timeout = '2s'")
    run, period, window, trial, item = _locked(invocation_id)
    now = timezone.now()
    if (
        item.status not in _STATES
        or item.finished_at is not None
        or not item.reservation_active
        or item.started_at > cutoff
    ):
        return "skipped_changed"
    skip = _lease_skip_reason(run, item.execution_token, now)
    if skip:
        return skip
    if item.owner_id != run.billing_owner_id or not _consistent(item, period, window, trial):
        return "skipped_unverifiable"
    if item.dispatched_at is None:
        if not apply:
            return "would_release"
        _cancel_unsent_locked(item, period, window, trial)
        item.usage_status = "reconciled"
        item.finished_at = now
        event, action = "llm.reconciled", "released"
    else:
        if not apply:
            return "would_mark_unknown"
        # A late response from the original token may still finalize this row.
        item.status = "unknown"
        event, action = "llm.recovery_unknown", "marked_unknown"
    item.save()
    _append_locked(
        run,
        event,
        {
            "source": "auto",
            "invocation_id": str(item.pk),
            "attempt": item.attempt,
            "status": item.status,
            "usage_status": item.usage_status,
            "error_code": item.error_code,
            "reserved_tokens": item.reserved_tokens,
        },
        None,
    )
    # A diagnostic failure after commit must not count as a rolled-back item.
    transaction.on_commit(
        lambda: log.info(
            "llm_reservation_recovered",
            invocation_id=str(item.pk),
            run_id=str(run.pk),
            action=action,
        ),
        robust=True,
    )
    return action


def _page(cutoff, cursor, limit):
    candidates = LLMInvocation.objects.filter(
        reservation_active=True,
        finished_at__isnull=True,
        status__in=_STATES,
        started_at__lte=cutoff,
    )
    if cursor is not None:
        try:
            raw_time, raw_id = cursor.split(",", 1)
            started_at, pk = datetime.fromisoformat(raw_time), UUID(raw_id)
            if timezone.is_naive(started_at):
                raise ValueError
        except ValueError:
            raise ValueError("Invalid recovery cursor") from None
        candidates = candidates.filter(
            Q(started_at__gt=started_at) | Q(started_at=started_at, pk__gt=pk)
        )
    return list(
        candidates.order_by("started_at", "pk").values_list("started_at", "pk", "execution_token")[
            : limit + 1
        ]
    )


def reconcile_batch(
    *,
    apply: bool = False,
    limit: int = 100,
    min_age_seconds: int = 60,
    cursor: str | None = None,
    stopping: Callable[[], bool] | None = None,
) -> dict:
    """One bounded page. Advance past active, tokenless and failed rows too."""
    if not 1 <= limit <= 1000 or not 0 <= min_age_seconds <= 86400:
        raise ValueError("Expected limit 1..1000 and minimum age 0..86400 seconds")
    cutoff = timezone.now() - timedelta(seconds=min_age_seconds)
    rows = _page(cutoff, cursor, limit)
    counts: dict[str, int] = dict.fromkeys(
        (
            "scanned",
            "would_release",
            "would_mark_unknown",
            "released",
            "marked_unknown",
            "skipped_active",
            "skipped_unverifiable",
            "skipped_changed",
            "errors",
        ),
        0,
    )
    for _, pk, token in rows[:limit]:
        if stopping is not None and stopping():
            break
        counts["scanned"] += 1
        if token is None:
            counts["skipped_unverifiable"] += 1
            continue
        try:
            outcome = reconcile_one(pk, cutoff=cutoff, apply=apply)
        except LLMInvocation.DoesNotExist:
            outcome = "skipped_changed"
        except Exception:
            log.error("llm_reservation_recovery_failed", invocation_id=str(pk))
            outcome = "errors"
        counts[outcome] += 1
    next_cursor = None
    if 0 < counts["scanned"] < len(rows):
        started_at, pk, _ = rows[counts["scanned"] - 1]
        next_cursor = f"{started_at.isoformat()},{pk}"
    return {**counts, "next_cursor": next_cursor}


def _tick(cursor, stop):
    try:
        return reconcile_batch(
            apply=True,
            limit=settings.LLM_RECOVERY_BATCH_SIZE,
            min_age_seconds=settings.LLM_RECOVERY_MIN_AGE_SECONDS,
            cursor=cursor,
            stopping=stop.is_set,
        )
    finally:
        connections.close_all()


async def periodic_recovery(stop: asyncio.Event) -> None:
    """Run independently of the ORM thread serving heartbeats; never overlap ticks."""
    cursor = None
    while not stop.is_set():
        try:
            summary = await asyncio.to_thread(_tick, cursor, stop)
            cursor = summary.pop("next_cursor")
            if summary["scanned"]:
                log.info("llm_reservation_recovery_batch", **summary)
        except Exception:
            log.error("llm_reservation_recovery_batch_failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=settings.LLM_RECOVERY_INTERVAL_SECONDS)
        except TimeoutError:
            pass
