"""Real database checks for claim, acknowledgement, recovery and worker shutdown."""

import asyncio
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import AsyncMock, Mock, patch

import pytest
import pytest_asyncio
from asgiref.sync import sync_to_async
from django.contrib.auth import get_user_model
from django.db import close_old_connections, connection, connections
from django.test import override_settings
from django.utils import timezone

from src.runs.models import OutboxMessage, RunEvent, WorkflowRun
from src.runs.outbox import OutboxWorker, _claim, _finish, _heartbeat
from src.usage.contracts import retryable_provider_code
from src.workflows.models import Workflow

pytestmark = pytest.mark.django_db(transaction=True)


@pytest_asyncio.fixture
async def close_worker_connections():
    yield
    # pytest-django closes the test thread's connection; async ORM work uses
    # another thread whose connection must be closed before dropping the DB.
    await sync_to_async(connections.close_all, thread_sensitive=True)()


@pytest.fixture
def command():
    owner = get_user_model().objects.create_user(username=f"worker-{uuid.uuid4()}")
    workflow = Workflow.objects.create(
        owner=owner,
        name=f"Worker workflow {uuid.uuid4()}",
        nodes=[
            {
                "id": "start",
                "kind": "condition",
                "config": {"condition": {"path": "enabled", "op": "exists"}},
            }
        ],
        edges=[],
    )
    run = WorkflowRun.objects.create(
        workflow=workflow,
        workflow_snapshot=workflow.to_spec().model_dump(mode="json"),
        checkpoint={"context": {"kept": "after-crash"}},
    )
    message = OutboxMessage.objects.create(
        run=run, topic="run_workflow", payload={"run_id": str(run.id)}
    )
    return run, message


def expire(run, message):
    past = timezone.now() - timedelta(seconds=1)
    WorkflowRun.objects.filter(id=run.id).update(lease_expires_at=past)
    OutboxMessage.objects.filter(id=message.id).update(lease_expires_at=past)


def test_claim_sets_the_same_exclusive_token_and_expiry_on_run_and_message(command):
    run, message = command
    claimed = _claim(1)
    assert [item.id for item in claimed] == [message.id]
    run.refresh_from_db()
    message.refresh_from_db()
    assert message.status == "processing"
    assert message.attempts == 1
    assert message.execution_token is not None
    assert run.execution_token == message.execution_token
    assert run.lease_expires_at == message.lease_expires_at
    assert run.lease_expires_at > timezone.now()
    assert _claim(1) == []


def test_expired_claim_can_be_recovered_without_losing_checkpoint(command):
    run, message = command
    original = _claim(1)[0].execution_token
    expire(run, message)
    reclaimed = _claim(1)
    assert [item.id for item in reclaimed] == [message.id]
    run.refresh_from_db()
    message.refresh_from_db()
    assert message.execution_token != original
    assert message.attempts == 2
    assert run.execution_token == message.execution_token
    assert run.checkpoint == {"context": {"kept": "after-crash"}}


@pytest.mark.parametrize("applied", [False, True])
def test_expired_resume_only_closes_an_already_applied_decision(command, applied):
    run, message = command
    decision = {"node_id": "first", "input": {"approved": True}}
    message.topic = "resume_workflow"
    message.payload["human_input"] = decision
    message.save()
    run.status = "waiting_human"
    run.checkpoint = {"waiting": ["first", "other"]}
    run.save()
    token = _claim(1)[0].execution_token
    if applied:
        WorkflowRun.objects.filter(pk=run.pk).update(
            checkpoint={
                "completed": ["first"],
                "waiting": ["other"],
                "human_inputs": {"first": decision["input"]},
            }
        )
    expire(run, message)
    reclaimed = _claim(1)
    message.refresh_from_db()
    run.refresh_from_db()
    assert run.status == "waiting_human"
    assert not _finish(message.pk, token, None)
    if applied:
        assert not reclaimed
        assert (message.status, message.attempts) == ("completed", 1)
        assert message.execution_token is run.execution_token is None
    else:
        assert [item.pk for item in reclaimed] == [message.pk]
        assert message.execution_token == run.execution_token != token
        assert (message.status, message.attempts) == ("processing", 2)


def test_old_worker_cannot_acknowledge_or_extend_successor_lease(command):
    run, message = command
    original = _claim(1)[0].execution_token
    expire(run, message)
    successor = _claim(1)[0].execution_token
    assert not _finish(message.id, original, None)
    assert not _heartbeat(message.id, original)
    run.refresh_from_db()
    message.refresh_from_db()
    assert message.status == "processing"
    assert message.execution_token == successor
    assert run.execution_token == successor


def test_expired_worker_cannot_acknowledge_before_a_successor_claims(command):
    run, message = command
    token = _claim(1)[0].execution_token
    expire(run, message)
    assert not _finish(message.id, token, None)
    message.refresh_from_db()
    assert message.status == "processing"
    assert message.execution_token == token


def test_heartbeat_cannot_revive_an_expired_run_lease(command):
    run, message = command
    token = _claim(1)[0].execution_token
    WorkflowRun.objects.filter(id=run.id).update(
        lease_expires_at=timezone.now() - timedelta(seconds=1)
    )
    assert not _heartbeat(message.id, token)


def test_successful_acknowledgement_clears_only_its_own_lease(command):
    run, message = command
    token = _claim(1)[0].execution_token
    assert _finish(message.id, token, None)
    run.refresh_from_db()
    message.refresh_from_db()
    assert message.status == "completed"
    assert message.execution_token is None
    assert message.lease_expires_at is None
    assert run.execution_token is None
    assert run.lease_expires_at is None
    assert not _finish(message.id, token, None)


def test_failure_is_delayed_and_not_immediately_reclaimed(command):
    _, message = command
    token = _claim(1)[0].execution_token
    before = timezone.now()
    assert _finish(message.id, token, "Temporary provider outage")
    message.refresh_from_db()
    assert message.status == "pending"
    assert message.available_at > before
    assert message.last_error == "Temporary provider outage"
    assert _claim(1) == []
    OutboxMessage.objects.filter(id=message.id).update(available_at=before)
    assert _claim(1)[0].attempts == 2


@override_settings(OUTBOX_MAX_ATTEMPTS=2)
def test_retry_exhaustion_marks_the_run_failed_and_appends_one_event(command):
    run, message = command
    first = _claim(1)[0].execution_token
    assert _finish(message.id, first, "First failure")
    OutboxMessage.objects.filter(id=message.id).update(available_at=timezone.now())
    last = _claim(1)[0].execution_token
    assert _finish(message.id, last, "Second failure")
    run.refresh_from_db()
    message.refresh_from_db()
    assert message.status == "failed"
    assert message.attempts == 2
    assert run.status == "failed"
    assert run.execution_token is None
    assert "retry limit" in run.checkpoint["error"].lower()
    assert list(RunEvent.objects.filter(run=run).values_list("event_type", flat=True)) == [
        "status_changed"
    ]
    assert _claim(1) == []


@override_settings(OUTBOX_MAX_ATTEMPTS=1)
def test_crash_after_last_attempt_fails_run_when_expired_lease_is_revisited(command):
    run, message = command
    _claim(1)
    expire(run, message)
    assert _claim(1) == []
    run.refresh_from_db()
    message.refresh_from_db()
    assert run.status == "failed"
    assert message.status == "failed"
    assert run.event_records.count() == 1
    assert _claim(1) == []
    assert run.event_records.count() == 1


def test_a_terminal_run_is_not_executed_again(command):
    run, message = command
    WorkflowRun.objects.filter(id=run.id).update(status="completed")
    assert _claim(1) == []
    message.refresh_from_db()
    assert message.status == "completed"
    assert message.attempts == 0


@pytest.mark.postgresql
def test_independent_workers_cannot_claim_duplicate_commands_for_one_run(command):
    if connection.vendor != "postgresql":
        pytest.skip("Requires real PostgreSQL row-lock semantics")
    run, first = command
    second = OutboxMessage.objects.create(
        run=run, topic="run_workflow", payload={"run_id": str(run.id)}
    )
    ready = Barrier(2)

    def claim_from_independent_connection():
        close_old_connections()
        try:
            ready.wait(timeout=5)
            return [message.id for message in _claim(1)]
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(claim_from_independent_connection) for _ in range(2)]
        claimed = [value for future in futures for value in future.result(timeout=10)]
    assert len(claimed) == 1
    assert claimed[0] in {first.id, second.id}
    assert OutboxMessage.objects.filter(run=run, status="processing").count() == 1
    assert OutboxMessage.objects.filter(run=run, status="pending").count() == 1
    assert _claim(1) == []


@override_settings(OUTBOX_LEASE_SECONDS=0.3)
async def test_heartbeat_keeps_a_long_running_command_alive(
    command, monkeypatch, close_worker_connections
):
    from src.runs import outbox

    run, message = command
    pulses = []
    real_heartbeat = outbox._heartbeat

    def heartbeat(*args):
        pulses.append(args)
        return real_heartbeat(*args)

    monkeypatch.setattr(outbox, "_heartbeat", heartbeat)

    async def handler(topic, payload, token):
        assert topic == "run_workflow"
        assert payload["run_id"] == str(run.id)
        assert token is not None
        await asyncio.sleep(0.45)
        await WorkflowRun.objects.filter(id=run.id, execution_token=token).aupdate(
            status="completed"
        )

    assert await OutboxWorker.process_next_batch(handler, batch_size=1) == 1
    await message.arefresh_from_db()
    await run.arefresh_from_db()
    assert len(pulses) >= 2
    assert message.status == "completed"
    assert run.execution_token is None


@pytest.mark.parametrize("heartbeat_raises", [False, True])
@override_settings(OUTBOX_LEASE_SECONDS=0.15)
async def test_lost_or_failed_heartbeat_cancels_work_without_acknowledging(
    command, monkeypatch, heartbeat_raises, close_worker_connections
):
    from src.runs import outbox

    _, message = command
    cancelled = asyncio.Event()
    finish = Mock()

    def heartbeat(*_args):
        if heartbeat_raises:
            raise RuntimeError("Heartbeat database connection failed")
        return False

    monkeypatch.setattr(outbox, "_heartbeat", heartbeat)
    # Synchronous spy should never be invoked by the async boundary.
    monkeypatch.setattr(outbox, "_finish", finish)

    async def handler(*_args):
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    assert await asyncio.wait_for(OutboxWorker.process_next_batch(handler, 1), timeout=2) == 0
    assert cancelled.is_set()
    finish.assert_not_called()
    await message.arefresh_from_db()
    assert message.status == "processing"


async def test_worker_shutdown_cancels_child_and_leaves_command_recoverable(
    command, close_worker_connections
):
    _, message = command
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def handler(*_args):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    task = asyncio.create_task(OutboxWorker.process_next_batch(handler, 1))
    await asyncio.wait_for(started.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cancelled.is_set()
    await message.arefresh_from_db()
    assert message.status == "processing"
    assert message.execution_token is not None


async def test_worker_handler_uses_run_id_token_and_routes_resume(
    monkeypatch, close_worker_connections
):
    from src.runs.management.commands import runworker

    executor = type("FakeExecutor", (), {"execute": AsyncMock(), "resume": AsyncMock()})()
    seen = []

    def create(**kwargs):
        seen.append(kwargs)
        return executor

    monkeypatch.setattr(runworker, "WorkflowExecutor", create)
    from src.triage import access

    authorize = AsyncMock(return_value=True)
    monkeypatch.setattr(access, "authorize_queued_decision", authorize)
    run_id, token = uuid.uuid4(), uuid.uuid4()
    await runworker.executor_handler("run_workflow", {"run_id": str(run_id)}, token)
    await runworker.executor_handler(
        "resume_workflow", {"run_id": str(run_id), "human_input": {"approved": True}}, token
    )
    assert seen == [{"run_id": run_id, "execution_token": token}] * 2
    executor.execute.assert_awaited_once_with()
    executor.resume.assert_awaited_once_with({"approved": True})
    authorize.assert_awaited_once_with(
        run_id, {"run_id": str(run_id), "human_input": {"approved": True}}, execution_token=token
    )
    with pytest.raises(ValueError, match="Unknown"):
        await runworker.executor_handler("unknown_topic", {"run_id": str(run_id)}, token)


async def test_worker_handler_does_not_resume_when_live_authorization_is_revoked(
    monkeypatch, close_worker_connections
):
    from src.runs.management.commands import runworker
    from src.triage import access

    executor = type("FakeExecutor", (), {"execute": AsyncMock(), "resume": AsyncMock()})()
    monkeypatch.setattr(runworker, "WorkflowExecutor", lambda **kwargs: executor)
    authorize = AsyncMock(return_value=False)
    monkeypatch.setattr(access, "authorize_queued_decision", authorize)
    run_id, token = uuid.uuid4(), uuid.uuid4()
    payload = {"run_id": str(run_id), "human_input": {"node_id": "approval", "input": {}}}
    await runworker.executor_handler("resume_workflow", payload, token)
    authorize.assert_awaited_once_with(run_id, payload, execution_token=token)
    executor.execute.assert_not_awaited()
    executor.resume.assert_not_awaited()


def test_heartbeat_checks_expiry_after_waiting_for_run_lock(command, monkeypatch):
    from django.db.models.query import QuerySet

    run, message = command
    token = _claim(1)[0].execution_token
    run.refresh_from_db()
    initial = timezone.now()
    after_lock = run.lease_expires_at + timedelta(seconds=1)
    clock = {"now": initial}
    original_get = QuerySet.get

    def get_after_lock(queryset, *args, **kwargs):
        value = original_get(queryset, *args, **kwargs)
        if queryset.model is WorkflowRun:
            # Simulate time advancing while this select_for_update waited.
            clock["now"] = after_lock
        return value

    monkeypatch.setattr(QuerySet, "get", get_after_lock)
    monkeypatch.setattr(timezone, "now", lambda: clock["now"])
    assert not _heartbeat(message.id, token)


def running_attempt(command):
    run, message = command
    token = _claim(1)[0].execution_token
    WorkflowRun.objects.filter(pk=run.id).update(status="running")
    return run, message, token


def request_stop(run):
    from asgiref.sync import async_to_sync

    from src.runs.services import request_cancel

    return async_to_sync(request_cancel)(run.pk, run.workflow.owner)


def assert_terminal(run, message, status, attempts=1):
    run.refresh_from_db()
    message.refresh_from_db()
    assert run.status == status
    assert message.status == ("failed" if status == "failed" else "completed")
    assert message.attempts == attempts
    assert run.execution_token is run.lease_expires_at is None
    assert message.execution_token is message.lease_expires_at is None
    terminal = run.event_records.filter(
        event_type="status_changed", payload__status__in=["completed", "cancelled", "failed"]
    )
    assert list(terminal.values_list("payload__status", flat=True)) == [status]
    if status == "cancelled":
        assert message.last_error == ""
        assert "error" not in run.checkpoint


@override_settings(OUTBOX_MAX_ATTEMPTS=1)
def test_C01_cancel_survives_final_worker_crash(command):
    run, message, _ = running_attempt(command)
    assert request_stop(run).status == "running"
    expire(run, message)
    assert _claim(1) == _claim(1) == []
    assert_terminal(run, message, "cancelled")
    assert run.event_records.filter(payload__cancel_requested=True).count() == 1
    assert run.checkpoint["context"] == {"kept": "after-crash"}


@pytest.mark.parametrize("limit", [1, 2])
def test_C02_cancel_wins_on_handler_error(command, settings, limit):
    settings.OUTBOX_MAX_ATTEMPTS = limit
    run, message, token = running_attempt(command)
    request_stop(run)
    assert _finish(message.id, token, "transient")
    assert not _finish(message.id, token, "transient")
    assert_terminal(run, message, "cancelled")


@pytest.mark.parametrize("mode", ["crash", "error", "retry"])
def test_C03_no_cancel_keeps_failure_and_backoff(command, settings, mode):
    settings.OUTBOX_MAX_ATTEMPTS = 2 if mode == "retry" else 1
    run, message, token = running_attempt(command)
    before = timezone.now()
    if mode == "crash":
        expire(run, message)
    else:
        assert _finish(message.id, token, "transient")
    assert _claim(1) == []
    if mode == "retry":
        message.refresh_from_db()
        assert message.status == "pending"
        assert message.available_at >= before + timedelta(seconds=2)
        assert message.attempts == 1
        assert message.execution_token is message.lease_expires_at is None
    else:
        assert_terminal(run, message, "failed")
        with pytest.raises(ValueError, match="terminal"):
            request_stop(run)


@pytest.mark.postgresql
@pytest.mark.parametrize("first", ["cancel", "error"])
@override_settings(OUTBOX_MAX_ATTEMPTS=1)
def test_C04_terminal_choice_under_run_lock(command, first):
    from threading import Event

    from django.db import transaction

    assert connection.vendor == "postgresql"
    run, message, token = running_attempt(command)
    entered = Event()

    def choose(action):
        if action == "cancel":
            request_stop(run)
        else:
            assert _finish(message.id, token, "transient")

    def second():
        try:

            def notice(execute, sql, params, many, context):
                if "FOR UPDATE" in sql:
                    entered.set()
                return execute(sql, params, many, context)

            with connection.execute_wrapper(notice):
                choose("error" if first == "cancel" else "cancel")
        finally:
            connections.close_all()

    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            choose(first)
            contender = pool.submit(second)
            assert entered.wait(5)
        if first == "error":
            with pytest.raises(ValueError, match="terminal"):
                contender.result(timeout=10)
        else:
            contender.result(timeout=10)
    assert_terminal(run, message, "cancelled" if first == "cancel" else "failed")


@pytest.mark.parametrize(
    "status", ["pending", "waiting_human", "waiting_access", "completed", "successor"]
)
def test_C05_only_clean_the_owned_attempt(command, status):
    from asgiref.sync import async_to_sync

    from src.runs.persistence import save_progress

    run, message = command
    if status in {"pending", "waiting_human", "waiting_access"}:
        WorkflowRun.objects.filter(pk=run.id).update(status=status)
        request_stop(run)
        assert _claim(1) == []
        assert_terminal(run, message, "cancelled", 0)
        return
    run, message, token = running_attempt(command)
    if status == "completed":
        async_to_sync(save_progress)(
            run.pk, status="completed", checkpoint=run.checkpoint, execution_token=token
        )
        expire(run, message)
        assert _claim(1) == []
        assert_terminal(run, message, "completed")
    else:
        expire(run, message)
        successor = _claim(1)[0].execution_token
        request_stop(run)
        assert not _finish(message.id, token, "stale")
        assert _claim(1) == []
        run.refresh_from_db()
        message.refresh_from_db()
        assert run.execution_token == message.execution_token == successor != token
        assert _finish(message.id, successor, None)
        assert_terminal(run, message, "cancelled", 2)


@override_settings(OUTBOX_MAX_ATTEMPTS=1)
def test_C06_cancel_does_not_refund_dispatch(command):
    from asgiref.sync import async_to_sync

    from src.usage import services
    from src.usage.contracts import InvocationContext
    from src.usage.models import LLMInvocation, OwnerQuota, QuotaWindow
    from src.usage.recovery import reconcile_batch

    run, message, token = running_attempt(command)
    WorkflowRun.objects.filter(pk=run.id).update(
        billing_owner=run.workflow.owner, workflow_snapshot={}
    )
    OwnerQuota.objects.create(owner=run.workflow.owner, token_limit=500, request_limit=5)
    reserved = async_to_sync(services.reserve)(
        InvocationContext(run.pk, "node", 1, token),
        model_name="local",
        provider="test",
        estimated_tokens=20,
        max_output_tokens=10,
        operation="chat",
    )
    async_to_sync(services.mark_dispatched)(reserved.id, token)
    request_stop(run)
    expire(run, message)
    assert _claim(1) == []
    assert_terminal(run, message, "cancelled")
    window = QuotaWindow.objects.get()
    assert (window.used_calls, window.reserved_calls, window.reserved_tokens) == (1, 0, 20)
    assert LLMInvocation.objects.get().dispatched_at is not None
    assert reconcile_batch(apply=True, min_age_seconds=0)["marked_unknown"] == 1
    assert reconcile_batch(apply=True, min_age_seconds=0)["scanned"] == 0
    assert _claim(1) == []
    assert LLMInvocation.objects.get().status == "unknown"
    window.refresh_from_db()
    assert (window.used_calls, window.reserved_calls, window.reserved_tokens) == (1, 0, 20)
    assert_terminal(run, message, "cancelled")


def test_C07_cancel_during_backoff_drains_duplicates_without_execution(command):
    from asgiref.sync import async_to_sync

    run, message, token = running_attempt(command)
    assert _finish(message.id, token, "transient")
    request_stop(run)
    assert _claim(1) == []
    OutboxMessage.objects.filter(pk=message.id).update(available_at=timezone.now())
    duplicate = OutboxMessage.objects.create(run=run, topic=message.topic, payload=message.payload)
    handler = AsyncMock()
    assert async_to_sync(OutboxWorker.process_next_batch)(handler, 1) == 0
    handler.assert_not_called()
    assert_terminal(run, message, "cancelled")
    assert_terminal(run, duplicate, "cancelled", 0)


def test_R2_delay_is_capped_after_sixth_attempt(command, settings):
    settings.OUTBOX_MAX_ATTEMPTS = 7
    _, item = command
    OutboxMessage.objects.filter(pk=item.pk).update(attempts=5)
    now = timezone.now()
    with patch("django.utils.timezone.now", return_value=now):
        (claimed,) = _claim(1)
        assert claimed.attempts == 6
        assert _finish(claimed.pk, claimed.execution_token, "llm_timeout")
    item.refresh_from_db()
    assert item.available_at == now + timedelta(seconds=60)


def test_R5_entire_5xx_family_including_upper_boundary():
    assert all(retryable_provider_code(f"http_{code}") for code in range(500, 600))
    assert not retryable_provider_code("http_600")
