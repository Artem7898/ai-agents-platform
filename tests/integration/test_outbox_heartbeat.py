"""Ownership loss must stop work even if the ORM lane or database is busy."""

import asyncio
from datetime import timedelta
from threading import Event
from time import monotonic
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import pytest
import pytest_asyncio
from asgiref.sync import sync_to_async
from django.contrib.auth import get_user_model
from django.db import OperationalError, connection, connections, transaction
from django.utils import timezone

from src.runs import heartbeat, outbox
from src.runs.models import OutboxMessage, WorkflowRun
from src.workflows.models import Workflow

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.postgresql]


@pytest.fixture
def message(settings):
    assert connection.vendor == "postgresql"
    settings.OUTBOX_LEASE_SECONDS = 0.9
    owner = get_user_model().objects.create_user(username=uuid4().hex)
    workflow = Workflow.objects.create(
        owner=owner, name="Lease", nodes=[{"id": "approve", "kind": "hitl_approval"}]
    )
    run = WorkflowRun.objects.create(workflow=workflow, billing_owner=owner)
    return OutboxMessage.objects.create(run=run, topic="run_workflow")


@pytest_asyncio.fixture(autouse=True)
async def close_connections():
    yield
    await sync_to_async(connections.close_all)()


def temporary():
    error = OperationalError("synthetic")
    error.__cause__ = ConnectionResetError()
    return error


async def worker(handler):
    return await asyncio.wait_for(outbox.OutboxWorker.process_next_batch(handler, 1), 5)


async def test_H01_transient_disconnect_then_one_ack(message, monkeypatch):
    original = outbox._heartbeat
    finish = Mock(wraps=outbox._finish)
    attempts = []
    renewed = asyncio.Event()
    loop = asyncio.get_running_loop()

    def heartbeat(pk, token):
        attempts.append(token)
        if len(attempts) == 1:
            raise temporary()
        before = OutboxMessage.objects.get(pk=pk).lease_expires_at
        assert original(pk, token)
        saved = OutboxMessage.objects.select_related("run").get(pk=pk)
        assert before < saved.lease_expires_at == saved.run.lease_expires_at
        loop.call_soon_threadsafe(renewed.set)
        return True

    monkeypatch.setattr(outbox, "_heartbeat", heartbeat)
    monkeypatch.setattr(outbox, "_finish", finish)
    assert await worker(lambda *_: renewed.wait()) == 1
    assert len(attempts) == 2 and attempts[0] == attempts[1]
    finish.assert_called_once()
    await message.arefresh_from_db()
    assert message.status == "completed" and message.attempts == 1


@pytest.mark.parametrize("ttl,expected", [(1.5, 3), (0.15, 1)])
async def test_H02_bounded_retries_before_expiry(message, monkeypatch, settings, ttl, expected):
    settings.OUTBOX_LEASE_SECONDS = ttl
    heartbeat = Mock(side_effect=temporary())
    finish = Mock()
    monkeypatch.setattr(outbox, "_heartbeat", heartbeat)
    monkeypatch.setattr(outbox, "_finish", finish)
    stopped = asyncio.Event()

    async def handler(*args):
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    assert await worker(handler) == 0
    assert stopped.is_set() and heartbeat.call_count == expected
    finish.assert_not_called()
    await message.arefresh_from_db()
    assert message.lease_expires_at > timezone.now()
    assert message.status == "processing"


@pytest.mark.parametrize("mode", ["false", "successor", "permanent", "unexpected"])
async def test_H03_ownership_or_nontransient_error(message, monkeypatch, mode):
    original = outbox._heartbeat
    successor = uuid4()
    attempts = []

    def heartbeat(pk, token):
        attempts.append(token)
        if mode == "false":
            return False
        if mode == "permanent":
            raise OperationalError("synthetic")
        if mode == "unexpected":
            raise RuntimeError("synthetic")
        if len(attempts) == 1:
            with transaction.atomic():
                OutboxMessage.objects.filter(pk=pk).update(execution_token=successor)
                WorkflowRun.objects.filter(pk=message.run_id).update(execution_token=successor)
            raise temporary()
        return original(pk, token)

    monkeypatch.setattr(outbox, "_heartbeat", heartbeat)
    finish = Mock()
    monkeypatch.setattr(outbox, "_finish", finish)
    assert await worker(lambda *_: asyncio.Event().wait()) == 0
    finish.assert_not_called()
    assert len(attempts) == (2 if mode == "successor" else 1)
    if mode == "successor":
        await message.arefresh_from_db()
        run = await WorkflowRun.objects.aget(pk=message.run_id)
        assert message.execution_token == run.execution_token == successor


async def test_H04_renew_while_handler_occupies_orm_lane(message, monkeypatch):
    entered, renewed = Event(), Event()
    original = outbox._heartbeat
    lanes = []

    def busy():
        connection.ensure_connection()
        lanes.append(connection.connection.info.backend_pid)
        entered.set()
        assert renewed.wait(2)

    def heartbeat(pk, token):
        assert entered.is_set()
        assert original(pk, token)
        lanes.append(connection.connection.info.backend_pid)
        renewed.set()
        return True

    monkeypatch.setattr(outbox, "_heartbeat", heartbeat)
    assert await worker(lambda *_: sync_to_async(busy)()) == 1
    assert len(set(lanes)) == 2


async def test_H04_run_lock_through_expiration(message, monkeypatch):
    held, release = Event(), Event()
    finish = Mock()
    monkeypatch.setattr(outbox, "_finish", finish)
    now = timezone.now()
    clock = [now]
    monkeypatch.setattr(timezone, "now", lambda: clock[0])

    def lock():
        try:
            with transaction.atomic():
                WorkflowRun.objects.select_for_update().get(pk=message.run_id)
                held.set()
                assert release.wait(4)
        finally:
            connections.close_all()

    locks = []

    async def handler(*args):
        locks.append(asyncio.create_task(asyncio.to_thread(lock)))
        assert await asyncio.to_thread(held.wait, 2)
        await asyncio.Event().wait()

    try:
        assert await asyncio.wait_for(worker(handler), 2) == 0
        assert held.is_set()
        finish.assert_not_called()
    finally:
        clock[0] += timedelta(seconds=2)
        release.set()
        await asyncio.gather(*locks)
    await message.arefresh_from_db()
    assert message.lease_expires_at == now + timedelta(seconds=0.9)
    assert not await sync_to_async(outbox._heartbeat)(message.pk, message.execution_token)


async def test_H05_simultaneous_loss_beats_success(message, monkeypatch):
    done = asyncio.Event()
    loop = asyncio.get_running_loop()

    def heartbeat(*args):
        loop.call_soon_threadsafe(done.set)
        return False

    finish = Mock(return_value=True)
    monkeypatch.setattr(outbox, "_heartbeat", heartbeat)
    monkeypatch.setattr(outbox, "_finish", finish)
    assert await worker(lambda *_: done.wait()) == 0
    finish.assert_not_called()


async def test_H05_shutdown_in_backoff(message, monkeypatch):
    loop = asyncio.get_running_loop()
    failed, cleaned = asyncio.Event(), asyncio.Event()

    def heartbeat(*args):
        loop.call_soon_threadsafe(failed.set)
        raise temporary()

    async def handler(*args):
        try:
            await asyncio.Event().wait()
        finally:
            cleaned.set()
            raise RuntimeError("shutdown")

    finish = Mock()
    monkeypatch.setattr(outbox, "_heartbeat", heartbeat)
    monkeypatch.setattr(outbox, "_finish", finish)
    task = asyncio.create_task(outbox.OutboxWorker.process_next_batch(handler, 1))
    await asyncio.wait_for(failed.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    finish.assert_not_called()
    assert cleaned.is_set()
    await message.arefresh_from_db()
    assert message.status == "processing"


async def test_H05_ack_failure_remains_recoverable(message, monkeypatch):
    finish = Mock(side_effect=OperationalError())
    monkeypatch.setattr(outbox, "_finish", finish)
    calls = []

    async def handler(*args):
        calls.append(args)

    with pytest.raises(OperationalError):
        await worker(handler)
    finish.assert_called_once()
    await message.arefresh_from_db()
    assert len(calls) == message.attempts == 1
    assert message.status == "processing"
    assert message.execution_token is not None


async def test_H02_late_thread_cannot_commit_extension(message, monkeypatch):
    from src.runs import heartbeat

    clock = [0.0]
    monkeypatch.setattr(heartbeat, "monotonic", lambda: clock[0])
    original = outbox._heartbeat
    old = []

    def delayed(pk, token):
        saved = OutboxMessage.objects.get(pk=pk)
        old.append(saved.lease_expires_at)
        # Only the safety deadline has passed. The database lease is still live.
        clock[0] += 0.85
        return original(pk, token)

    monkeypatch.setattr(outbox, "_heartbeat", delayed)
    finish = Mock()
    monkeypatch.setattr(outbox, "_finish", finish)
    assert await worker(lambda *_: asyncio.Event().wait()) == 0
    finish.assert_not_called()
    await message.arefresh_from_db()
    saved_run = await WorkflowRun.objects.aget(pk=message.run_id)
    assert old == [message.lease_expires_at] == [saved_run.lease_expires_at]


async def test_H05_renewal_connections_close_after_repeated_workers(message, monkeypatch):
    original = outbox._heartbeat
    handles = []
    loop = asyncio.get_running_loop()
    done = asyncio.Event()

    def renew(pk, token):
        assert original(pk, token)
        handles.append(connection.connection)
        loop.call_soon_threadsafe(done.set)
        return True

    monkeypatch.setattr(outbox, "_heartbeat", renew)
    for index in range(3):
        if index:
            await OutboxMessage.objects.acreate(run_id=message.run_id, topic="run_workflow")
        done.clear()
        assert await worker(lambda *_: done.wait()) == 1
        assert len(handles) == index + 1
        assert all(handle.closed for handle in handles)
    assert await OutboxMessage.objects.filter(status="completed", attempts=1).acount() == 3


def test_H2_database_deadlock_is_transient():
    error = OperationalError("synthetic")
    error.sqlstate = "40P01"
    assert heartbeat._transient(error)


def test_H3_cancelled_renewal_cannot_write_before_deadline():
    cancelled = Event()
    token = heartbeat._window.set((cancelled, monotonic() + 100))
    try:
        heartbeat.check_window()
        cancelled.set()
        with pytest.raises(TimeoutError, match="renewal_window_closed"):
            heartbeat.check_window()
    finally:
        heartbeat._window.reset(token)


async def test_H5_first_poll_occurs_at_one_third_of_ttl():
    expires = timezone.now() + timedelta(seconds=600)
    stop = asyncio.Event()
    with patch.object(heartbeat, "_stopped", new=AsyncMock(return_value=True)) as wait:
        assert await heartbeat.pulse(uuid4(), uuid4(), expires, 600, stop, lambda *_: True)
    wait.assert_awaited_once_with(stop, 200.0)
