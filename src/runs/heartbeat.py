"""A conservative local deadline for each fenced outbox renewal."""

import asyncio
from collections.abc import Callable
from contextvars import ContextVar
from datetime import datetime
from threading import Event
from time import monotonic
from uuid import UUID

import structlog
from django.db import DatabaseError, connection
from django.utils import timezone

log = structlog.get_logger()
_BACKOFF = (0.1, 0.25)
_TRANSIENT = frozenset({"08000", "08001", "08003", "08006", "40001", "40P01", "55P03", "57P03"})
_window: ContextVar[tuple[Event, float] | None] = ContextVar("renewal_window", default=None)
Renew = Callable[[UUID, UUID], bool]


def _transient(exc: Exception) -> bool:
    if isinstance(exc, (ConnectionResetError, ConnectionRefusedError, BrokenPipeError)):
        return True
    if not isinstance(exc, DatabaseError):
        return False
    cause = exc.__cause__
    code = getattr(cause, "sqlstate", None) or getattr(exc, "sqlstate", None)
    if code:
        return code in _TRANSIENT
    return isinstance(cause, (ConnectionResetError, ConnectionRefusedError, BrokenPipeError))


def check_window() -> None:
    # Cancellation of to_thread() cannot stop a blocking driver. Recheck in the
    # SQL thread after both locks and before commit, rolling back both writes.
    window = _window.get()
    if window and (window[0].is_set() or monotonic() >= window[1]):
        raise TimeoutError("renewal_window_closed")


def _isolated(renew: Renew, pk: UUID, token: UUID) -> bool:
    check_window()
    original = connection.settings_dict
    connection.close()
    try:
        if connection.vendor == "postgresql":
            # The wrapper is thread-local. Never mutate shared DATABASES or use
            # a handler transaction. The async deadline also covers connection
            # setup (libpq's minimum connect_timeout is two seconds).
            options = dict(original["OPTIONS"])
            options["connect_timeout"] = 2
            options["options"] = (
                options.get("options", "") + " -c lock_timeout=100ms -c statement_timeout=500ms"
            )
            connection.settings_dict = {**original, "OPTIONS": options}
        return renew(pk, token)
    finally:
        connection.close()
        connection.settings_dict = original


async def _stopped(stop: asyncio.Event, delay: float) -> bool:
    try:
        async with asyncio.timeout(max(0, delay)):
            await stop.wait()
        return True
    except TimeoutError:
        return False


async def pulse(
    pk: UUID, token: UUID, expires: datetime, ttl: float, stop: asyncio.Event, renew: Renew
) -> bool:
    """True only for an orderly stop. Never infer a lease from a delayed reply."""
    now = monotonic()
    deadline = now + min(ttl, (expires - timezone.now()).total_seconds()) - ttl * 0.1
    period = ttl / 3
    while True:
        if deadline <= now:
            return False
        if await _stopped(stop, min(period, (deadline - now) / 2)):
            return monotonic() < deadline
        for attempt in range(len(_BACKOFF) + 1):
            started = monotonic()
            if started >= deadline:
                return False
            cancelled = Event()
            # Include the executor queue and connection setup in the budget.
            until = min(deadline, started + 3)
            scope = _window.set((cancelled, until))
            try:
                async with asyncio.timeout(until - started):
                    alive = await asyncio.to_thread(_isolated, renew, pk, token)
            except Exception as exc:
                if not _transient(exc) or attempt == len(_BACKOFF):
                    log.warning(
                        "outbox_heartbeat_failed", message_id=str(pk), error_type=type(exc).__name__
                    )
                    return False
                delay = _BACKOFF[attempt]
                if monotonic() + delay + min(3, ttl / 4) >= deadline:
                    return False
                log.info("outbox_heartbeat_retry", message_id=str(pk), attempt=attempt + 1)
                if await _stopped(stop, delay):
                    return monotonic() < deadline
                continue
            finally:
                cancelled.set()
                _window.reset(scope)
            now = monotonic()
            if not alive or now >= until:
                return False
            # Both rows get one expiry calculated after the start of the call.
            deadline = started + ttl * 0.9
            break
