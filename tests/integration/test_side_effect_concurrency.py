"""HR-02B. Race real database claims with a local synthetic transport."""

import json
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import timedelta
from threading import Barrier, Event, Lock
from uuid import uuid4

import pytest
from asgiref.sync import async_to_sync, sync_to_async
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, connections, transaction
from django.utils import timezone

from src.saas.models import Workspace
from src.side_effects import services, worker
from src.side_effects.models import ExternalOperation
from src.side_effects.providers.base import Finding, ReconciliationFinding
from tests.integration import test_side_effect_worker as fixtures

operation_factory = fixtures.operation_factory

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.postgresql]


@pytest.fixture(autouse=True)
def postgres():
    if connection.vendor != "postgresql":
        pytest.skip("Concurrent external-operation claims require PostgreSQL")


class Mailbox:
    """Count sends, provider acceptances and lookups independently."""

    def __init__(self):
        self.sends = []
        self.accepted = []
        self.lookups = []
        self.delayed_key = None
        self.started = Event()
        self.release = Event()
        self.inconclusive = False
        self.lock = Lock()

    def __call__(self, request):
        key = json.loads(request.content)["intent_key"]
        with self.lock:
            if request.url.path == "/reconcile":
                self.lookups.append(key)
                found = key in self.accepted and not self.inconclusive
                return fixtures.response(request, "accepted" if found else "unknown")
            self.sends.append(key)
            self.accepted.append(key)
        if key == self.delayed_key:
            self.started.set()
            assert self.release.wait(timeout=15)
        return fixtures.response(request)


@pytest.fixture
def mailbox(monkeypatch):
    provider = Mailbox()
    monkeypatch.setattr(worker, "configured_provider", lambda: fixtures.adapter(provider))
    return provider


def _batch(batch_size=1, operation_ids=None):
    try:
        return async_to_sync(worker.process_batch)(
            batch_size=batch_size, operation_ids=operation_ids
        )
    finally:
        connections.close_all()


def _race_first_page(monkeypatch, first, *, wait_for_send=None):
    """Both sessions read the same candidate before either can claim it."""
    select = worker._due_operations
    barrier = Barrier(2)

    async def synchronized(*args, **kwargs):
        rows = await select(*args, **kwargs)
        if kwargs.get("after") is None:
            assert getattr(rows[0], "id", rows[0]) == first.pk
            position = barrier.wait(timeout=10)
            if wait_for_send is not None and position == 1:
                assert wait_for_send.wait(timeout=10)
        return rows

    monkeypatch.setattr(worker, "_due_operations", synchronized)


def _assert_settled(operation, *, lookups=0):
    operation.refresh_from_db()
    assert operation.state == "accepted"
    assert operation.attempt_count == operation.attempts.count() == 1
    assert operation.reconciliation_count == lookups
    transitions = operation.transitions
    assert transitions.filter(reason_code="dispatch_claimed").count() == 1
    assert transitions.filter(reason_code="reconciliation_claimed").count() == lookups
    assert list(transitions.values_list("state_version", flat=True)) == list(
        range(operation.state_version + 1)
    )


def _lose_reply(operation, mailbox):
    claim = services.claim_dispatch(operation.pk)
    receipt = async_to_sync(fixtures.adapter(mailbox).send)(
        intent_key=claim.intent_key, payload=services.canonical_payload_bytes(claim.payload)
    )
    assert receipt.finding == Finding.ACCEPTED
    ExternalOperation.objects.filter(pk=operation.pk).update(
        lease_expires_at=timezone.now() - timedelta(seconds=1)
    )
    return receipt


@pytest.mark.parametrize("race", ["simultaneous", "after_commit"])
def test_e01_loser_fills_batch_before_first_response(operation_factory, mailbox, monkeypatch, race):
    first, second = operation_factory(), operation_factory()
    mailbox.delayed_key = first.intent_key
    _race_first_page(
        monkeypatch, first, wait_for_send=mailbox.started if race == "after_commit" else None
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(_batch) for _ in range(2)]
        try:
            assert mailbox.started.wait(timeout=10)
            done, pending = wait(futures, return_when=FIRST_COMPLETED, timeout=5)
            assert len(done) == len(pending) == 1
            assert done.pop().result() == 1
            first.refresh_from_db()
            assert first.state == "dispatching"
            _assert_settled(second)
        finally:
            mailbox.release.set()
        assert [future.result() for future in futures] == [1, 1]
    _assert_settled(first)
    assert (
        sorted(mailbox.sends)
        == sorted(mailbox.accepted)
        == sorted([first.intent_key, second.intent_key])
    )
    assert mailbox.lookups == []


@pytest.mark.parametrize("phase", ["dispatch", "reconcile"])
def test_e02_only_one_claim_per_operation(operation_factory, mailbox, monkeypatch, phase):
    operation = operation_factory()
    if phase == "reconcile":
        _lose_reply(operation, mailbox)
    _race_first_page(monkeypatch, operation)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(_batch) for _ in range(2)]
        assert sorted(future.result(timeout=10) for future in futures) == [0, 1]
    _assert_settled(operation, lookups=int(phase == "reconcile"))
    assert mailbox.sends == mailbox.accepted == [operation.intent_key]
    assert mailbox.lookups == ([operation.intent_key] if phase == "reconcile" else [])


@pytest.mark.parametrize("lock", ["operation", "operation_only", "run", "workspace"])
def test_e03_skip_locked_operation(operation_factory, mailbox, lock):
    first = operation_factory()
    second = operation_factory() if lock in {"operation", "run"} else None
    held = first
    if lock == "run":
        held = first.run
    if lock == "workspace":
        held = Workspace.objects.create(owner_id=first.owner_id, name="Synthetic workspace")
    with ThreadPoolExecutor(max_workers=1) as pool, transaction.atomic():
        type(held).objects.select_for_update().get(pk=held.pk)
        assert pool.submit(_batch).result(timeout=3) == int(second is not None)
        first.refresh_from_db()
        assert first.state == "intent_recorded" and first.attempt_count == 0
        if second:
            _assert_settled(second)
        assert mailbox.sends == mailbox.accepted == ([second.intent_key] if second else [])
        assert mailbox.lookups == []


@pytest.mark.parametrize("phase", ["expired_dispatch", "outcome_unknown"])
def test_locked_run_does_not_stall_reconciliation_batch(operation_factory, mailbox, phase):
    first, second = operation_factory(), operation_factory()
    _lose_reply(first, mailbox)
    if phase == "outcome_unknown":
        services.expire_to_unknown(first.pk)
    first.refresh_from_db()
    before = first.state_version

    with ThreadPoolExecutor(max_workers=1) as pool, transaction.atomic():
        type(first.run).objects.select_for_update().get(pk=first.run_id)
        assert pool.submit(_batch, 2, [first.pk, second.pk]).result(timeout=3) == 1
        first.refresh_from_db()
        assert first.state_version == before and first.reconciliation_count == 0
        _assert_settled(second)
        assert mailbox.lookups == []

    assert _batch(operation_ids=[first.pk]) == 1
    _assert_settled(first, lookups=1)
    assert mailbox.lookups == [first.intent_key]
    assert mailbox.sends == mailbox.accepted == [first.intent_key, second.intent_key]


def test_run_locked_during_lookup_defers_only_the_reviewed_retry(
    operation_factory, mailbox, monkeypatch
):
    first, second = operation_factory(), operation_factory()
    claim = services.claim_dispatch(first.pk)
    rejected = ReconciliationFinding(
        Finding.NOT_ACCEPTED_PROVEN,
        authoritative=True,
        completeness_scope="intent",
        event_type="not_accepted",
    )
    services.complete_attempt(first.pk, claim.token, rejected)
    async_to_sync(fixtures.authorize)(first)

    def provider(request):
        if request.url.path == "/reconcile":
            mailbox.lookups.append(json.loads(request.content)["intent_key"])
            mailbox.started.set()
            assert mailbox.release.wait(timeout=10)
            return fixtures.response(request, "not_accepted_proven")
        return mailbox(request)

    monkeypatch.setattr(worker, "configured_provider", lambda: fixtures.adapter(provider))
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(_batch, 2, [first.pk, second.pk])
        assert mailbox.started.wait(timeout=5)
        with transaction.atomic():
            type(first.run).objects.select_for_update().get(pk=first.run_id)
            mailbox.release.set()
            assert pending.result(timeout=3) == 2
            first.refresh_from_db()
            assert first.state == "retry_authorized" and first.retry_ready
            assert first.attempt_count == first.reconciliation_count == 1
            assert mailbox.sends == mailbox.accepted == [second.intent_key]
            _assert_settled(second)

    # A later batch obtains fresh provider evidence before sending the retry.
    assert _batch(operation_ids=[first.pk]) == 1
    first.refresh_from_db()
    assert first.state == "accepted" and first.attempt_count == 2
    assert mailbox.lookups == [first.intent_key, first.intent_key]
    assert mailbox.sends == mailbox.accepted == [second.intent_key, first.intent_key]


@pytest.mark.parametrize("outcome", ["accepted", "unknown"])
def test_e04_once_after_provider_acceptance(operation_factory, mailbox, outcome, monkeypatch):
    operation = operation_factory()
    receipt = _lose_reply(operation, mailbox)
    mailbox.inconclusive = outcome == "unknown"

    def unexpected_dispatch(*args, **kwargs):
        pytest.fail("An observation without a reviewed retry must not request dispatch")

    monkeypatch.setattr(services, "claim_dispatch", unexpected_dispatch)
    call_command("reconcile_effects", "--once", "--operation-id", str(operation.pk))
    operation.refresh_from_db()
    assert operation.transitions.filter(reason_code="lease_expired").count() == 1
    assert operation.attempt_count == operation.attempts.count() == 1
    assert operation.reconciliation_count == 1
    assert mailbox.lookups == [operation.intent_key]
    if outcome == "accepted":
        _assert_settled(operation, lookups=1)
        assert operation.provider_reference == receipt.provider_reference
    else:
        assert operation.state == "review_required"
        assert not operation.retry_ready and operation.provider_reference is None
    assert mailbox.sends == mailbox.accepted == [operation.intent_key]


def test_e05_scope_and_configuration(operation_factory, mailbox, settings):
    excluded, rebound, target = operation_factory(), operation_factory(), operation_factory()
    batch = async_to_sync(worker.process_batch)
    assert batch(operation_ids=[]) == 0
    settings.SIDE_EFFECTS_ENABLED = False
    assert batch() == 0
    with pytest.raises(CommandError):
        call_command("reconcile_effects", "--once")
    settings.SIDE_EFFECTS_ENABLED = True
    for options in ({"batch_size": 0}, {"batch_size": 101}, {"operation_id": [target.pk] * 1001}):
        with pytest.raises(CommandError):
            call_command("reconcile_effects", "--once", **options)
    old_url = settings.SIDE_EFFECTS_DEMO_PROVIDER_URL
    settings.SIDE_EFFECTS_DEMO_PROVIDER_URL = "http://127.0.0.1:18233"
    assert batch(operation_ids=[rebound.pk]) == 1
    rebound.refresh_from_db()
    assert rebound.state == "held" and rebound.attempt_count == 0
    assert rebound.transitions.last().reason_code == "provider_binding_changed"
    settings.SIDE_EFFECTS_DEMO_PROVIDER_URL = old_url
    assert batch(operation_ids=[target.pk, target.pk]) == 1
    _assert_settled(target)
    excluded.refresh_from_db()
    assert excluded.state == "intent_recorded" and excluded.attempt_count == 0
    assert mailbox.sends == mailbox.accepted == [target.intent_key]
    assert mailbox.lookups == []


@pytest.mark.parametrize("change", ["late_receipt", "version_only"])
def test_e05_stale_page_is_rechecked(operation_factory, mailbox, monkeypatch, change):
    first, second = operation_factory(), operation_factory()
    receipt = _lose_reply(first, mailbox)
    finding = receipt if change == "late_receipt" else ReconciliationFinding(Finding.UNKNOWN)
    select = worker._due_operations

    async def publish_evidence(*args, **kwargs):
        rows = await select(*args, **kwargs)
        if kwargs.get("after") is None:
            await sync_to_async(services.record_evidence)(first.pk, finding, source="webhook")
        return rows

    monkeypatch.setattr(worker, "_due_operations", publish_evidence)
    assert async_to_sync(worker.process_batch)(batch_size=1) == 1
    first.refresh_from_db()
    assert first.state == ("accepted" if change == "late_receipt" else "dispatching")
    assert first.attempt_count == 1 and first.reconciliation_count == 0
    _assert_settled(second)
    assert mailbox.sends == mailbox.accepted == [first.intent_key, second.intent_key]
    assert mailbox.lookups == []


def test_e05_exhausted_lookup_refills_scoped_batch(operation_factory, mailbox, settings):
    settings.SIDE_EFFECTS_MAX_RECONCILIATIONS = 1
    first, excluded, ready = operation_factory(), operation_factory(), operation_factory()
    _lose_reply(first, mailbox)
    assert services.claim_reconciliation(first.pk) is not None
    ExternalOperation.objects.filter(pk=first.pk).update(
        lease_expires_at=timezone.now() - timedelta(seconds=1)
    )
    assert async_to_sync(worker.process_batch)(1, operation_ids=[first.pk, ready.pk]) == 1
    first.refresh_from_db()
    assert first.state == "review_required" and first.next_reconcile_at is None
    assert first.reconciliation_count == first.attempt_count == 1
    assert first.transitions.last().reason_code == "reconciliation_budget_exhausted"
    excluded.refresh_from_db()
    assert excluded.attempt_count == 0
    _assert_settled(ready)
    assert mailbox.sends == mailbox.accepted == [first.intent_key, ready.intent_key]
    assert mailbox.lookups == []


def test_E1_scope_accepts_a_thousand_ids():
    ids = tuple(uuid4() for _ in range(1000))
    assert worker._scope(ids) == ids


def test_E2_expiration_exactly_at_cutoff_is_due(operation_factory):
    item = operation_factory()
    assert services.claim_dispatch(item.pk)
    item.refresh_from_db()
    assert worker._due_query(None, item.lease_expires_at).filter(pk=item.pk).exists()


def test_E7_batch_size_of_a_hundred_is_valid(settings):
    settings.SIDE_EFFECTS_ENABLED = True
    assert async_to_sync(worker.process_batch)(100, operation_ids=[]) == 0
