"""PostgreSQL selection, live access and workspace capacity under contention."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

import pytest
from django.contrib.auth import get_user_model
from django.db import connection, connections, transaction
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from src.runs.models import OutboxMessage, WorkflowRun
from src.runs.outbox import _claim, _finish
from src.saas.models import Membership, SaasCommandAuthorization, SaasRunScope, Workspace
from src.trials.models import TrialGrant
from src.workflows.models import Workflow

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.postgresql]


@pytest.fixture(autouse=True)
def local(settings):
    assert connection.vendor == "postgresql"
    settings.DEBUG = True
    settings.LOCAL_SAAS_ENABLED = True
    settings.BILLING_ENABLED = False


def queue(size, limit=1, *, legacy=False):
    owner = get_user_model().objects.create_user(username=uuid4().hex)
    workflow = Workflow.objects.create(
        owner=owner, name="Queue", nodes=[{"id": "approve", "kind": "hitl_approval"}]
    )
    now = timezone.now()
    runs = WorkflowRun.objects.bulk_create(
        [WorkflowRun(workflow=workflow, billing_owner=owner) for _ in range(size)]
    )
    commands = OutboxMessage.objects.bulk_create(
        [OutboxMessage(run=run, topic="run_workflow", available_at=now) for run in runs]
    )
    if legacy:
        return commands
    workspace = Workspace.objects.create(
        owner=owner, name="Test", enrollment_mode="managed", enrolled_at=now
    )
    Membership.objects.create(workspace=workspace, user=owner, role="owner")
    TrialGrant.objects.create(
        workspace=workspace,
        started_by=owner,
        starts_at=now - timedelta(minutes=1),
        ends_at=now + timedelta(days=14, minutes=-1),
        concurrent_command_limit=limit,
    )
    SaasRunScope.objects.bulk_create(
        [SaasRunScope(run=run, workspace=workspace, owner=owner) for run in runs]
    )
    SaasCommandAuthorization.objects.bulk_create(
        [
            SaasCommandAuthorization(
                command=command, workspace=workspace, actor=owner, action="runs_execute"
            )
            for command in commands
        ]
    )
    return commands


@pytest.mark.parametrize("size", [100, 1000])
def test_Q01_full_workspace_does_not_hide_another(size):
    active, *backlog = queue(size + 1)
    assert _claim(1)[0].pk == active.pk
    (other,) = queue(1)
    assert [item.pk for item in _claim(1)] == [other.pk]
    assert (
        OutboxMessage.objects.filter(
            pk__in=[item.pk for item in backlog],
            status="pending",
            attempts=0,
            execution_token=None,
            lease_expires_at=None,
        ).count()
        == size
    )


def concurrent_claim(barrier):
    try:
        barrier.wait(timeout=5)
        return _claim(1)
    finally:
        connections.close_all()


@pytest.mark.parametrize("limit", [1, 2])
def test_Q02_workspace_serializes_capacity(limit):
    commands = queue(limit + 1, limit=limit)
    barrier = Barrier(3)
    with ThreadPoolExecutor(max_workers=2) as pool:
        workers = [pool.submit(concurrent_claim, barrier) for _ in range(2)]
        barrier.wait(timeout=5)
        claims = [item for worker in workers for item in worker.result(timeout=10)]
    assert len({item.pk for item in claims}) == len(claims) == limit
    assert OutboxMessage.objects.filter(status="processing").count() == limit
    waiting = next(item for item in commands if item.pk not in {msg.pk for msg in claims})
    assert _claim(1) == []
    assert _finish(claims[0].pk, claims[0].execution_token, None)
    assert _claim(1)[0].pk == waiting.pk


@pytest.mark.parametrize("lock_run", [False, True], ids=["message", "run"])
def test_Q03_skip_locked_before_releasing_oldest(lock_run):
    (first,) = queue(1)
    (other,) = queue(1)
    barrier = Barrier(2)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            row = first.run if lock_run else first
            type(row).objects.select_for_update().get(pk=row.pk)
            future = pool.submit(concurrent_claim, barrier)
            barrier.wait(timeout=5)
            assert [item.pk for item in future.result(timeout=3)] == [other.pk]
    assert _claim(1)[0].pk == first.pk
    OutboxMessage.objects.create(run=first.run, topic="run_workflow")
    assert _claim(1) == []


def test_Q04_scope_access_time_and_maintenance():
    active, pending, cancelled, terminal, exhausted, held, future = queue(7)
    (revoked,) = queue(1)
    (legacy,) = queue(1, legacy=True)
    assert _claim(1, []) == []
    assert _claim(1, [active.run_id])[0].pk == active.pk
    WorkflowRun.objects.filter(pk=held.run_id).update(status="waiting_access")
    WorkflowRun.objects.filter(pk=cancelled.run_id).update(cancel_requested=True)
    WorkflowRun.objects.filter(pk=terminal.run_id).update(status="completed")
    OutboxMessage.objects.filter(pk=exhausted.pk).update(attempts=3)
    OutboxMessage.objects.filter(pk=future.pk).update(
        available_at=timezone.now() + timedelta(hours=1)
    )
    get_user_model().objects.filter(pk=revoked.run.billing_owner_id).update(is_active=False)
    assert [item.pk for item in _claim(1)] == [legacy.pk]
    for item, status in [
        (cancelled, "cancelled"),
        (terminal, "completed"),
        (exhausted, "failed"),
        (revoked, "waiting_access"),
    ]:
        item.refresh_from_db()
        assert item.run.status == status
        assert item.status == ("failed" if item == exhausted else "completed")
    for item in (pending, held, future):
        item.refresh_from_db()
        assert item.attempts == 0 and item.status == "pending"
    assert _claim(1, [active.run_id]) == []
    past = timezone.now() - timedelta(seconds=1)
    WorkflowRun.objects.filter(pk=active.run_id).update(lease_expires_at=past)
    OutboxMessage.objects.filter(pk=active.pk).update(lease_expires_at=past)
    assert _claim(1, [active.run_id])[0].attempts == 2


def test_Q05_work_and_locks_do_not_scale_with_backlog():
    counts = []
    for size in [100, 1000]:
        active, *backlog = queue(size + 1)
        (other,) = queue(1)
        scope = [cmd.run_id for cmd in (active, *backlog, other)]
        assert _claim(1, scope)[0].pk == active.pk
        with CaptureQueriesContext(connection) as queries:
            result = _claim(1, scope)
        counts.append(len(queries))
        locks = [
            q["sql"]
            for q in queries
            if 'FROM "runs_outbox_message"' in q["sql"] and "FOR UPDATE" in q["sql"]
        ]
        assert len(locks) == 2
        assert all(
            'LIMIT 1 FOR UPDATE OF "runs_outbox_message" SKIP LOCKED' in sql for sql in locks
        )
        assert [item.pk for item in result] == [other.pk]
    assert counts[0] == counts[1] < 100


def test_Q04_full_workspace_keeps_older_revoked_authority_visible():
    from src.accounts.models import AccountAccessRevocation

    active, pending, stale = queue(3)
    assert _claim(1)[0].pk == active.pk
    revoked = timezone.now() - timedelta(minutes=1)
    AccountAccessRevocation.objects.create(user_id=active.run.billing_owner_id, revoked_at=revoked)
    OutboxMessage.objects.filter(pk=stale.pk).update(
        authorization_issued_at=revoked - timedelta(seconds=1)
    )
    assert _claim(1) == []
    stale.refresh_from_db()
    pending.refresh_from_db()
    assert (stale.status, stale.run.status) == ("completed", "waiting_access")
    assert (pending.status, pending.attempts) == ("pending", 0)


def test_Q04_authorization_is_live_after_waiting_for_workspace():
    from threading import Event

    (command,) = queue(1)
    entered = Event()

    def observe(execute, sql, params, many, context):
        if Workspace._meta.db_table in sql and "FOR UPDATE" in sql:
            entered.set()
        return execute(sql, params, many, context)

    def claim():
        try:
            with connection.execute_wrapper(observe):
                return _claim(1)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            workspace = Workspace.objects.select_for_update().get(owner=command.run.billing_owner)
            future = pool.submit(claim)
            assert entered.wait(5)
            get_user_model().objects.filter(pk=workspace.owner_id).update(is_active=False)
        assert future.result(timeout=5) == []
    command.refresh_from_db()
    assert (command.status, command.run.status, command.attempts) == (
        "completed",
        "waiting_access",
        0,
    )


def test_locked_workspace_does_not_stall_an_independent_command():
    first, sibling = queue(2)
    (other,) = queue(1)
    barrier = Barrier(2)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            Workspace.objects.select_for_update().get(owner=first.run.billing_owner)
            future = pool.submit(concurrent_claim, barrier)
            barrier.wait(timeout=5)
            # Do not release the parent lock until an unrelated command is claimed.
            assert [item.pk for item in future.result(timeout=3)] == [other.pk]
            assert (
                OutboxMessage.objects.filter(
                    pk__in=[first.pk, sibling.pk], status="pending", attempts=0
                ).count()
                == 2
            )
    assert _claim(1)[0].pk == first.pk


def test_Q6_uuid_breaks_an_exact_timestamp_tie():
    pair = sorted(queue(2, legacy=True), key=lambda item: item.pk)
    now = timezone.now()
    OutboxMessage.objects.filter(pk__in=[m.pk for m in pair]).update(
        available_at=now, created_at=now
    )
    busy = pair[0].run
    busy.execution_token = uuid4()
    busy.lease_expires_at = now + timedelta(minutes=1)
    busy.save(update_fields=["execution_token", "lease_expires_at"])
    assert [m.pk for m in _claim(1)] == [pair[1].pk]


def test_Q7_defer_equivalent_grants_with_identical_issue_time():
    commands = queue(4)
    OutboxMessage.objects.update(authorization_issued_at=timezone.now())
    assert _claim(1)[0].pk == commands[0].pk
    with patch("src.runs.outbox.log") as log:
        assert _claim(1) == []
    assert sum(item.args[0] == "outbox_capacity_deferred" for item in log.info.call_args_list) == 1
    assert OutboxMessage.objects.filter(status="pending", attempts=0).count() == 3
