"""HR-01. Recovery never spends, forgives or replays an uncertain provider call."""

import asyncio
import json
import os
import signal
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
from threading import Barrier, Event, Thread
from unittest.mock import Mock, patch
from urllib.parse import quote
from uuid import uuid4

import pytest
from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, connections, transaction
from django.db.models.signals import post_save
from django.utils import timezone

from src.runs.exceptions import ExecutionLeaseLost
from src.runs.management.commands import runworker
from src.runs.models import OutboxMessage, RunEvent, WorkflowRun
from src.usage import recovery, services
from src.usage.contracts import InvocationContext
from src.usage.models import LLMInvocation, OwnerQuota, QuotaWindow
from src.workflows.models import Workflow

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.postgresql]


@pytest.fixture
def leased():
    assert connection.vendor == "postgresql"
    owner = get_user_model().objects.create_user(username=f"recovery-{uuid4()}")
    OwnerQuota.objects.create(owner=owner, token_limit=1000, request_limit=50)
    workflow = Workflow.objects.create(
        name="Synthetic accounting",
        owner=owner,
        nodes=[{"id": "start", "kind": "hitl_approval"}],
        edges=[],
    )
    return WorkflowRun.objects.create(
        workflow=workflow,
        billing_owner=owner,
        status="running",
        execution_token=uuid4(),
        lease_expires_at=timezone.now() + timedelta(minutes=5),
    )


def reserve(run):
    return async_to_sync(services.reserve)(
        InvocationContext(run.pk, "answer", 1, run.execution_token),
        model_name="test-model",
        provider="openai",
        operation="chat",
        estimated_tokens=20,
        max_output_tokens=10,
    ).id


def expire(run):
    WorkflowRun.objects.filter(pk=run.pk).update(
        lease_expires_at=timezone.now() - timedelta(seconds=1)
    )


class StopWorker(Exception):
    pass


@pytest.mark.parametrize("dispatched", [False, True], ids=["reserved", "dispatched"])
def test_u08_periodic_worker_recovers_orphans_during_processing(
    leased, monkeypatch, settings, dispatched
):
    settings.LLM_RECOVERY_ENABLED = True
    pk = reserve(leased)
    if dispatched:
        async_to_sync(services.mark_dispatched)(pk, leased.execution_token)
    LLMInvocation.objects.filter(pk=pk).update(started_at=timezone.now() - timedelta(minutes=10))
    expire(leased)
    updated = asyncio.Event()
    loop = None

    def notify(sender, instance, **kwargs):
        if instance.pk == pk and loop:
            transaction.on_commit(lambda: loop.call_soon_threadsafe(updated.set))

    async def process(*args, **kwargs):
        nonlocal loop
        loop = asyncio.get_running_loop()
        try:
            await asyncio.wait_for(updated.wait(), timeout=3)
        except TimeoutError:
            pass
        raise StopWorker

    post_save.connect(notify, sender=LLMInvocation)
    try:
        monkeypatch.setattr(runworker.OutboxWorker, "process_next_batch", process)
        with pytest.raises(StopWorker):
            call_command("runworker")
    finally:
        post_save.disconnect(notify, sender=LLMInvocation)
    item = LLMInvocation.objects.get(pk=pk)
    assert item.status == ("unknown" if dispatched else "cancelled")
    window = QuotaWindow.objects.get(pk=item.quota_window_id)
    assert (window.reserved_calls, window.used_calls, window.reserved_tokens) == (
        (0, 1, 20) if dispatched else (0, 0, 0)
    )
    assert RunEvent.objects.filter(run=leased, payload__source="auto").count() == 1


def sweep(**options):
    return recovery.reconcile_batch(apply=True, min_age_seconds=0, **options)


def balances():
    return QuotaWindow.objects.values_list(
        "reserved_calls", "used_calls", "reserved_tokens", "used_tokens"
    ).get()


# Only the parent may kill this synthetic worker. The marker follows the commit
# (and in the final case a successful HTTP response), never a guessed delay.
CHILD = """
import sys
from urllib.request import ProxyHandler, build_opener

import django
django.setup()
from asgiref.sync import async_to_sync
from src.runs.models import WorkflowRun
from src.usage import services
from src.usage.contracts import InvocationContext

run_id, stage, url = sys.argv[1:]
run = WorkflowRun.objects.get(pk=run_id)
reservation = async_to_sync(services.reserve)(
    InvocationContext(run.pk, "answer", 1, run.execution_token),
    model_name="test-model", provider="openai", operation="chat",
    estimated_tokens=20, max_output_tokens=10,
)
if stage != "reserved":
    async_to_sync(services.mark_dispatched)(reservation.id, run.execution_token)
if stage == "accepted":
    with build_opener(ProxyHandler({})).open(url, b"synthetic", timeout=5) as response:
        assert response.status == 204
print("COMMITTED", flush=True)
sys.stdin.read()
"""


def worker_environment():
    config = connection.settings_dict
    assert connection.vendor == "postgresql" and config["NAME"].startswith("test_")
    url = "postgresql://{}:{}@{}:{}/{}".format(
        quote(str(config.get("USER", "")), safe=""),
        quote(str(config.get("PASSWORD", "")), safe=""),
        config.get("HOST") or "127.0.0.1",
        config.get("PORT") or 5432,
        quote(str(config["NAME"]), safe=""),
    )
    return dict(os.environ, DJANGO_SETTINGS_MODULE="config.settings.test", DATABASE_URL=url)


@pytest.fixture
def receiver():
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(204)
            self.end_headers()

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/synthetic", received
        finally:
            server.shutdown()
            thread.join(timeout=5)


@pytest.mark.parametrize(
    "stage",
    [
        pytest.param("reserved", id="U01-reserved"),
        pytest.param("dispatched", id="U02-before-http"),
        pytest.param("accepted", id="U02-after-acceptance"),
    ],
)
def test_u01_u02_crash_barriers(leased, receiver, stage):
    url, received = receiver
    sent = stage != "reserved"
    command = OutboxMessage.objects.create(
        run=leased,
        topic="run_workflow",
        status="processing",
        attempts=1,
        execution_token=leased.execution_token,
        lease_expires_at=leased.lease_expires_at,
    )
    with (
        subprocess.Popen(
            [sys.executable, "-c", CHILD, str(leased.pk), stage, url],
            env=worker_environment(),
            stdout=subprocess.PIPE,
            stdin=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        ) as child,
        ThreadPoolExecutor(max_workers=1) as reader,
    ):
        try:
            assert reader.submit(
                lambda: any(line.strip() == "COMMITTED" for line in child.stdout)
            ).result(timeout=20)
            item = LLMInvocation.objects.get(run=leased)
            assert item.status == ("dispatched" if sent else "reserved")
            assert balances() == ((0, 1, 20, 0) if sent else (1, 0, 20, 0))
            assert leased.lease_expires_at > timezone.now()
            child.kill()
            code = child.wait(timeout=5)
            if os.name == "posix":
                assert code == -signal.SIGKILL
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)

    assert sweep()["skipped_active"] == 1
    assert LLMInvocation.objects.filter(run=leased, status=item.status).count() == 1
    assert not RunEvent.objects.filter(run=leased, payload__source="auto").exists()
    previous = item.dispatched_at
    deadline = timezone.now() - timedelta(seconds=1)
    WorkflowRun.objects.filter(pk=leased.pk).update(lease_expires_at=deadline)
    OutboxMessage.objects.filter(pk=command.pk).update(lease_expires_at=deadline)
    assert sweep()["marked_unknown" if sent else "released"] == 1
    assert sweep()["scanned"] == 0
    item.refresh_from_db()
    command.refresh_from_db()
    assert (command.status, command.attempts) == ("processing", 1)
    assert item.dispatched_at == previous and item.reservation_active == sent
    assert item.total_tokens is None and item.cost is None
    assert (item.status, item.usage_status, item.error_code) == (
        ("unknown", "unknown", None) if sent else ("cancelled", "reconciled", "reconciled_not_sent")
    )
    assert (item.finished_at is None) == sent
    assert balances() == ((0, 1, 20, 0) if sent else (0, 0, 0, 0))
    event = RunEvent.objects.get(run=leased, payload__source="auto")
    assert event.event_type == ("llm.recovery_unknown" if sent else "llm.reconciled")
    assert event.payload["invocation_id"] == str(item.pk)
    assert str(leased.execution_token) not in json.dumps(event.payload)
    assert LLMInvocation.objects.filter(run=leased).count() == 1
    assert received == ([b"synthetic"] if stage == "accepted" else [])


def _compete(operation, waiting):
    def observe(execute, sql, params, many, context):
        if "FOR UPDATE" in sql and WorkflowRun._meta.db_table in sql:
            waiting.set()
        return execute(sql, params, many, context)

    try:
        with connection.execute_wrapper(observe):
            return operation()
    finally:
        connections.close_all()


def test_u03_lease_extended_after_selection(leased):
    reserve(leased)
    assert sweep()["skipped_active"] == 1
    expire(leased)
    waiting = Event()
    with ThreadPoolExecutor(max_workers=1) as executor:
        with transaction.atomic():
            run = WorkflowRun.objects.select_for_update().get(pk=leased.pk)
            task = executor.submit(_compete, sweep, waiting)
            assert waiting.wait(timeout=5)
            run.lease_expires_at = timezone.now() + timedelta(minutes=5)
            run.save(update_fields=["lease_expires_at"])
        assert task.result(timeout=5)["skipped_active"] == 1
    assert balances() == (1, 0, 20, 0)
    assert LLMInvocation.objects.get().status == "reserved"


@pytest.mark.parametrize(
    "problem",
    [
        "no_token",
        "no_deadline",
        "no_owner",
        "live_command",
        "provider_id",
        "metric",
        "dispatch_marker",
        "missing_dispatch",
        "missing_hold",
        "wrong_owner",
    ],
)
def test_u03_unverifiable(leased, problem):
    pk = reserve(leased)
    expire(leased)
    if problem == "live_command":
        OutboxMessage.objects.create(
            run=leased,
            topic="run_workflow",
            status="processing",
            execution_token=leased.execution_token,
            lease_expires_at=leased.lease_expires_at,
        )
    elif problem == "no_deadline":
        WorkflowRun.objects.filter(pk=leased.pk).update(lease_expires_at=None)
    elif problem == "no_owner":
        WorkflowRun.objects.filter(pk=leased.pk).update(execution_token=None)
    elif problem == "missing_hold":
        QuotaWindow.objects.update(reserved_tokens=0)
    else:
        mutation = {
            "no_token": {"execution_token": None},
            "provider_id": {"provider_request_id": "synthetic"},
            "metric": {"prompt_tokens": 0},
            "dispatch_marker": {"dispatched_at": timezone.now()},
            "missing_dispatch": {"status": "dispatched"},
            "wrong_owner": {"owner_id": None},
        }
        LLMInvocation.objects.filter(pk=pk).update(**mutation[problem])
    before = LLMInvocation.objects.values().get(), balances()
    assert sweep()["skipped_unverifiable"] == 1
    assert before == (LLMInvocation.objects.values().get(), balances())
    assert not RunEvent.objects.filter(payload__source="auto").exists()


def test_u03_successor_and_completed_rows_are_untouched(leased):
    finished = reserve(leased)
    async_to_sync(services.mark_dispatched)(finished, leased.execution_token)
    async_to_sync(services.finalize)(
        finished, status="unknown", execution_token=leased.execution_token
    )
    old = reserve(leased)
    leased.execution_token = uuid4()
    leased.save(update_fields=["execution_token"])
    new = reserve(leased)
    before = list(LLMInvocation.objects.exclude(pk=old).values())
    original = WorkflowRun.objects.values().get()
    assert sweep()["released"] == 1
    assert before == list(LLMInvocation.objects.exclude(pk=old).values())
    assert original == WorkflowRun.objects.values().get()
    assert LLMInvocation.objects.get(pk=old).status == "cancelled"
    assert LLMInvocation.objects.get(pk=new).status == "reserved"
    assert balances() == (1, 1, 40, 0)


@pytest.mark.parametrize("not_sent", [False, True])
def test_u03_cancelled_dispatch_without_error_code_blocks_until_reconciled(leased, not_sent):
    pk = reserve(leased)
    async_to_sync(services.mark_dispatched)(pk, leased.execution_token)
    async_to_sync(services.finalize)(pk, status="cancelled", execution_token=leased.execution_token)
    # Existing cancellations may have a finish time and no diagnostic code.
    previous = LLMInvocation.objects.get(pk=pk)
    assert previous.finished_at and previous.error_code is None
    leased.execution_token = uuid4()
    leased.save(update_fields=["execution_token"])
    with pytest.raises(ValueError, match="llm_dispatch_unresolved"):
        reserve(leased)
    assert balances() == (0, 1, 20, 0)
    assert LLMInvocation.objects.count() == 1

    evidence = {"not_sent": True} if not_sent else {"total_tokens": 7}
    for _ in range(2):
        async_to_sync(services.reconcile)(pk, **evidence)
    assert balances() == ((0, 0, 0, 0) if not_sent else (0, 1, 0, 7))
    assert LLMInvocation.objects.get(pk=reserve(leased)).attempt == 2


def test_u04_two_sweepers(leased, monkeypatch):
    reserve(leased)
    expire(leased)
    barrier = Barrier(2)
    original = recovery.reconcile_one

    def race(*args, **kwargs):
        barrier.wait(timeout=5)
        return original(*args, **kwargs)

    monkeypatch.setattr(recovery, "reconcile_one", race)
    with ThreadPoolExecutor(max_workers=2) as executor:
        tasks = [executor.submit(_compete, sweep, Event()) for _ in range(2)]
        summaries = [task.result(timeout=10) for task in tasks]
    assert all(s["scanned"] == 1 and s["errors"] == 0 for s in summaries)
    assert sum(s["released"] for s in summaries) == 1
    assert sum(s["skipped_changed"] for s in summaries) == 1
    assert balances() == (0, 0, 0, 0)
    assert RunEvent.objects.filter(payload__source="auto").count() == 1


@pytest.mark.parametrize("first", ["dispatch", "recovery"])
def test_u04_dispatch_race(leased, first):
    pk = reserve(leased)

    def send():
        async_to_sync(services.mark_dispatched)(pk, leased.execution_token)

    waiting = Event()
    with ThreadPoolExecutor(max_workers=1) as executor:
        with transaction.atomic():
            WorkflowRun.objects.select_for_update().get(pk=leased.pk)
            task = executor.submit(_compete, sweep if first == "dispatch" else send, waiting)
            assert waiting.wait(timeout=5)
            if first == "dispatch":
                send()
            expire(leased)
            if first == "recovery":
                assert sweep()["released"] == 1
        if first == "dispatch":
            assert task.result(timeout=5)["marked_unknown"] == 1
            assert balances() == (0, 1, 20, 0)
            assert LLMInvocation.objects.get().dispatched_at is not None
        else:
            with pytest.raises(ExecutionLeaseLost):
                task.result(timeout=5)
            assert balances() == (0, 0, 0, 0)
            assert LLMInvocation.objects.get().dispatched_at is None
    assert RunEvent.objects.filter(payload__source="auto").count() == 1


@pytest.mark.parametrize("manual", [False, True], ids=["late", "manual"])
def test_u05_late_answer(leased, manual):
    pk = reserve(leased)
    original = leased.execution_token
    async_to_sync(services.mark_dispatched)(pk, original)
    leased.execution_token = uuid4()
    leased.save(update_fields=["execution_token"])
    assert sweep()["marked_unknown"] == 1
    usage = {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}

    def answer(token):
        async_to_sync(services.finalize)(pk, status="succeeded", usage=usage, execution_token=token)

    with pytest.raises(ExecutionLeaseLost):
        answer(leased.execution_token)
    assert balances() == (0, 1, 20, 0)
    if manual:
        async_to_sync(services.reconcile)(pk, total_tokens=8)
        with pytest.raises(ValueError, match="cannot change"):
            answer(original)
    else:
        answer(original)
        answer(original)
    item = LLMInvocation.objects.get(pk=pk)
    assert (item.status, item.usage_status) == (
        ("unknown", "reconciled") if manual else ("succeeded", "reported")
    )
    assert balances() == (0, 1, 0, 8 if manual else 10)
    assert sweep()["scanned"] == 0
    assert RunEvent.objects.filter(event_type="llm.finalized").count() == int(not manual)


def test_u08_dry_run_paging_and_limits(leased):
    first = reserve(leased)
    second = reserve(leased)
    third = reserve(leased)
    LLMInvocation.objects.filter(pk=second).update(execution_token=uuid4())
    async_to_sync(services.mark_dispatched)(third, leased.execution_token)
    LLMInvocation.objects.filter(pk=third).update(execution_token=uuid4())
    before = list(LLMInvocation.objects.values()), balances(), list(RunEvent.objects.values())

    def page(*args):
        stream = StringIO()
        call_command("reconcile_llm_reservations", "--min-age-seconds", "0", *args, stdout=stream)
        return json.loads(stream.getvalue())

    assert page()["would_release"] == 1
    assert page("--dry-run")["would_mark_unknown"] == 1
    assert before == (
        list(LLMInvocation.objects.values()),
        balances(),
        list(RunEvent.objects.values()),
    )
    for args in [
        ["--dry-run", "--apply"],
        ["--limit", "0"],
        ["--limit", "1001"],
        ["--min-age-seconds", "-1"],
        ["--min-age-seconds", "86401"],
        ["--cursor", "bad"],
    ]:
        with pytest.raises(CommandError):
            page(*args)
    result = page("--apply", "--limit", "1")
    assert result["skipped_active"] == result["scanned"] == 1
    next_page = page("--apply", "--limit", "2", "--cursor", result["next_cursor"])
    assert next_page["next_cursor"] is None
    assert next_page["marked_unknown"] == next_page["released"] == 1
    assert LLMInvocation.objects.get(pk=first).status == "reserved"
    assert balances() == (1, 1, 40, 0)


def test_u08_failed_event_rolls_back_only_one_item(leased, monkeypatch, capsys):
    first, bad, last = [reserve(leased) for _ in range(3)]
    expire(leased)
    original = recovery._append_locked

    def fail_middle(run, event, payload, snapshot):
        if payload["invocation_id"] == str(bad):
            raise RuntimeError("MUST_NOT_LOG_PROVIDER_TEXT")
        return original(run, event, payload, snapshot)

    monkeypatch.setattr(recovery, "_append_locked", fail_middle)
    stream = StringIO()
    with pytest.raises(CommandError):
        call_command(
            "reconcile_llm_reservations", "--apply", "--min-age-seconds", "0", stdout=stream
        )
    summary = json.loads(stream.getvalue())
    assert summary["errors"] == 1 and summary["released"] == 2
    assert "MUST_NOT_LOG_PROVIDER_TEXT" not in str(capsys.readouterr())
    assert balances() == (1, 0, 20, 0)
    assert set(LLMInvocation.objects.filter(status="cancelled").values_list("pk", flat=True)) == {
        first,
        last,
    }
    assert LLMInvocation.objects.get(pk=bad).reservation_active
    assert RunEvent.objects.filter(payload__source="auto").count() == 2


def test_u08_failed_post_commit_log_keeps_committed_results(leased, monkeypatch):
    unsent, sent = reserve(leased), reserve(leased)
    async_to_sync(services.mark_dispatched)(sent, leased.execution_token)
    expire(leased)
    logger = Mock()
    logger.info.side_effect = OSError("synthetic logging failure")
    monkeypatch.setattr(recovery, "log", logger)

    summary = sweep()
    assert logger.info.call_count == 2
    logger.error.assert_not_called()
    assert (summary["released"], summary["marked_unknown"], summary["errors"]) == (1, 1, 0)
    assert LLMInvocation.objects.get(pk=unsent).status == "cancelled"
    assert LLMInvocation.objects.get(pk=sent).status == "unknown"
    assert balances() == (0, 1, 20, 0)
    assert sweep()["scanned"] == 0
    assert RunEvent.objects.filter(run=leased, payload__source="auto").count() == 2


@pytest.mark.parametrize("once", [False, True], ids=["disabled", "once"])
def test_u08_no_global_sweep(leased, settings, monkeypatch, once):
    settings.LLM_RECOVERY_ENABLED = once
    settings.LLM_RECOVERY_MIN_AGE_SECONDS = 0
    reserve(leased)
    expire(leased)

    async def process(*args, **kwargs):
        await asyncio.sleep(0)
        if not once:
            raise StopWorker
        return 0

    monkeypatch.setattr(runworker.OutboxWorker, "process_next_batch", process)
    if once:
        call_command("runworker", "--once")
    else:
        with pytest.raises(StopWorker):
            call_command("runworker")
    assert balances() == (1, 0, 20, 0)
    assert LLMInvocation.objects.get().status == "reserved"


def test_u08_periodic_progress_and_stop(leased, settings, monkeypatch):
    settings.LLM_RECOVERY_BATCH_SIZE = 1
    settings.LLM_RECOVERY_MIN_AGE_SECONDS = 0
    settings.LLM_RECOVERY_INTERVAL_SECONDS = 0.01
    reserve(leased)
    pk = reserve(leased)
    LLMInvocation.objects.filter(pk=pk).update(execution_token=uuid4())
    tick = recovery._tick
    sequence = []

    async def run():
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()

        def observe(cursor, event):
            sequence.append(cursor)
            summary = tick(cursor, event)
            if summary["released"] or len(sequence) > 2:
                loop.call_soon_threadsafe(stop.set)
            return summary

        monkeypatch.setattr(recovery, "_tick", observe)
        await asyncio.wait_for(recovery.periodic_recovery(stop), timeout=5)

    asyncio.run(run())
    assert len(sequence) == 2 and sequence[0] is None and sequence[1]
    assert balances() == (1, 0, 20, 0)
    assert LLMInvocation.objects.get(pk=pk).status == "cancelled"


def test_u08_settings_reject_out_of_range_values():
    from pydantic import ValidationError

    from config.settings.base import EnvSettings

    for name, values in {
        "LLM_RECOVERY_BATCH_SIZE": (0, 1001),
        "LLM_RECOVERY_MIN_AGE_SECONDS": (-1, 86401),
        "LLM_RECOVERY_INTERVAL_SECONDS": (0, 86401),
        "LLM_RECOVERY_ENABLED": ("maybe",),
    }.items():
        for value in values:
            with pytest.raises(ValidationError) as error:
                EnvSettings(**{name: value})
            assert (name,) in {issue["loc"] for issue in error.value.errors()}


def test_u08_worker_shutdown_drains_recovery(leased):
    reserve(leased)
    expire(leased)
    # A committed decision proves the independent task is running. Interrupt the
    # actual worker while its main loop and its recovery interval are both idle.
    script = """
import django
django.setup()
from django.core.management import call_command
from django.db import transaction
from django.db.models.signals import post_save
from src.usage.models import LLMInvocation

def notify(**kwargs):
    transaction.on_commit(lambda: print("RECOVERED",flush=True))

post_save.connect(notify, sender=LLMInvocation)
call_command("runworker","--poll-interval","60")
"""
    env = worker_environment()
    env.update(LLM_RECOVERY_ENABLED="true", LLM_RECOVERY_MIN_AGE_SECONDS="0")
    with (
        subprocess.Popen(
            [sys.executable, "-c", script],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        ) as child,
        ThreadPoolExecutor(max_workers=1) as reader,
    ):
        try:
            assert reader.submit(
                lambda: any(line.strip() == "RECOVERED" for line in child.stdout)
            ).result(timeout=20)
            if os.name == "posix":
                child.send_signal(signal.SIGINT)
                assert child.wait(timeout=10) == 0
            else:
                child.terminate()
                child.wait(timeout=10)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)
    assert balances() == (0, 0, 0, 0)
    assert RunEvent.objects.filter(payload__source="auto").count() == 1


def test_U1_equal_lease_is_expired(leased):
    reserve(leased)
    with patch("django.utils.timezone.now", return_value=leased.lease_expires_at):
        summary = recovery.reconcile_batch(min_age_seconds=0)
    assert summary["would_release"] == 1 and summary["skipped_active"] == 0


def test_U10_largest_reservation_page_is_valid():
    assert recovery.reconcile_batch(limit=1000)["scanned"] == 0
