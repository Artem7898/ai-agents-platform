"""Additional PostgreSQL checks for the local approval and dispatch boundary."""

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import replace
from queue import Queue
from threading import Event
from time import monotonic
from uuid import uuid4

import pytest
from asgiref.sync import async_to_sync
from django.db import DatabaseError, IntegrityError, connection, connections, transaction
from django.utils import timezone

from src.side_effects import services, worker
from src.side_effects.models import ExternalOperation
from src.side_effects.monitoring import operation_review_status
from tests.integration import test_managed_side_effects as managed
from tests.integration import test_side_effect_services as effects
from tests.integration import test_side_effect_worker as fixtures

operation_factory = fixtures.operation_factory
setup = effects.setup
case = managed.case

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.postgresql]


@pytest.fixture(autouse=True)
def postgres():
    if connection.vendor != "postgresql":
        pytest.skip("Approval races require independent PostgreSQL sessions")


def _session(callback, started=None):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SET lock_timeout TO '12s'")
            if started is not None:
                cursor.execute("SELECT pg_backend_pid()")
                started.put(cursor.fetchone()[0])
        return callback()
    finally:
        connections.close_all()


def _contend(pool, operation, first, second):
    """Queue two transactions in order, checking PostgreSQL lock waits before releasing."""
    started = Queue()
    contenders = []
    with transaction.atomic(), connection.cursor() as cursor:
        ExternalOperation.objects.select_for_update().get(pk=operation.pk)
        cursor.execute("SELECT pg_backend_pid()")
        holders = {cursor.fetchone()[0]}
        for callback in (first, second):
            future = pool.submit(_session, callback, started)
            contenders.append(future)
            pid = started.get(timeout=5)
            assert pid not in holders
            deadline = monotonic() + 5
            # The second contender may queue on the first one's parent run lock.
            while monotonic() < deadline:
                cursor.execute("SELECT pg_blocking_pids(%s)", [pid])
                if holders.intersection(cursor.fetchone()[0]):
                    break
                if future.done():
                    pytest.fail(f"Contender did not wait for a row lock: {future.exception()}")
            else:
                pytest.fail("PostgreSQL did not report the expected lock wait")
            holders.add(pid)
    return contenders


def _transport(calls):
    def observe(request):
        calls.append(request.url.path)
        return fixtures.response(request)

    return fixtures.adapter(observe)


def _retry(operation):
    first = services.claim_dispatch(operation.pk)
    services.complete_attempt(operation.pk, first.token, effects.rejected())
    request = effects.decision(operation, operation.owner, "retry")
    assert request.result == "queued"
    return request


def test_one_retry_token_authorizes_only_one_concurrent_transport_entry(operation_factory):
    operation = operation_factory()
    _retry(operation)
    effects.reconciled(operation, effects.rejected())
    assert services.prepare_authorized_retry(operation.pk).retry_ready
    claim = services.claim_dispatch(operation.pk)
    calls = []
    arrived, release = Event(), Event()

    def receive(request):
        calls.append(request.url.path)
        if not arrived.is_set():
            arrived.set()
            assert release.wait(timeout=10)
        return fixtures.response(request)

    def dispatch():
        return async_to_sync(worker._dispatch)(claim, fixtures.adapter(receive))

    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            futures = _contend(pool, operation, dispatch, dispatch)
            assert arrived.wait(timeout=5)
            done, pending = wait(futures, timeout=5, return_when=FIRST_COMPLETED)
            assert len(done) == len(pending) == 1
            done.pop().result()
            assert calls == ["/send"]
        finally:
            release.set()
        for future in futures:
            future.result(timeout=5)
    operation.refresh_from_db()
    assert operation.state == "accepted"
    assert calls == ["/send"]
    assert operation.transitions.filter(reason_code="dispatch_authorized").count() == 1


@pytest.fixture
def approved(operation_factory, settings):
    settings.SIDE_EFFECTS_REQUIRE_INITIAL_APPROVAL = True
    operation = operation_factory()
    return operation, effects.decision(operation, operation.owner, "approve")


def _revoke(operation, decision):
    return services.request_revocation(
        operation.pk, decision.pk, operation.owner_id, "changed_mind"
    )


@pytest.mark.parametrize("first", ["revoke", "dispatch"])
def test_lock_order_decides_between_revoke_and_dispatch(approved, first):
    operation, decision = approved
    claim = services.claim_dispatch(operation.pk)
    calls, release = [], Event()

    def receive(request):
        calls.append(request.url.path)
        assert release.wait(timeout=10)
        return fixtures.response(request)

    def dispatch():
        return async_to_sync(worker._dispatch)(claim, fixtures.adapter(receive))

    def revoke():
        return _revoke(operation, decision)

    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            if first == "revoke":
                revocation, sending = _contend(pool, operation, revoke, dispatch)
            else:
                sending, revocation = _contend(pool, operation, dispatch, revoke)
            event, created = revocation.result(timeout=5)
            assert created
            operation.refresh_from_db()
            assert operation.state == ("held" if first == "revoke" else "dispatching")
        finally:
            release.set()
        sending.result(timeout=5)

    operation.refresh_from_db()
    attempt = operation.attempts.get()
    assert event.attempt_id == attempt.pk == claim.attempt_id
    assert event.approval_id == decision.pk == attempt.authorization_id
    if first == "revoke":
        assert event.local_effect == "blocked_before_dispatch"
        assert calls == [] and attempt.dispatch_authorized_at is None
        assert attempt.transport_outcome == "not_sent"
    else:
        assert event.local_effect == "revoked_after_dispatch"
        assert calls == ["/send"] and attempt.dispatch_authorized_at is not None
        assert operation.state == "accepted" and operation.provider_reference == "message-original"
    assert not effects.begin_reviewed_dispatch(claim)


def test_concurrent_revocation_and_lost_response_keep_one_immutable_event(approved):
    operation, decision = approved
    claim = services.claim_dispatch(operation.pk)
    assert operation.decisions.get(request=decision).result == "applied"

    def revoke():
        return _revoke(operation, decision)

    with ThreadPoolExecutor(max_workers=2) as pool:
        winner, duplicate = _contend(pool, operation, revoke, revoke)
        event, created = winner.result(timeout=5)
        assert created and duplicate.result(timeout=5) == (event, False)
    replacement = effects.decision(operation, operation.owner, "approve")
    assert replacement.pk != decision.pk and replacement.result == "queued"
    assert revoke() == (event, False)
    operation.refresh_from_db()
    assert operation.pending_decision_id == replacement.pk
    assert operation.revocations.get() == event
    assert operation.decisions.get(request=decision).result == "applied"
    assert event.attempt_id == claim.attempt_id
    assert event.actor_id == operation.owner_id
    assert event.reason_code == "changed_mind"
    assert event.requested_at.utcoffset().total_seconds() == 0
    transition = operation.transitions.get(reason_code="revocation_requested")
    assert transition.decision_id == decision.pk and transition.state_version == event.state_version
    assert transition.payload_hash == operation.payload_hash
    assert transition.provider_binding_hash == operation.provider_binding_hash
    assert list(operation.transitions.values_list("state_version", flat=True)) == list(
        range(operation.state_version + 1)
    )
    for method in (event.save, event.delete, operation.revocations.all().delete):
        with pytest.raises(ValueError, match="append-only"):
            method()
    with pytest.raises(ValueError, match="append-only"):
        operation.revocations.update(reason_code="other")
    with pytest.raises(ValueError, match="append-only"):
        operation.revocations.bulk_create(
            [event], update_conflicts=True, update_fields=["reason_code"], unique_fields=["id"]
        )
    # Use another event UUID and version. The approval itself must be unique in PostgreSQL.
    with pytest.raises(IntegrityError), transaction.atomic():
        type(event).objects.create(
            operation=operation,
            approval=decision,
            actor=operation.owner,
            attempt=event.attempt,
            reason_code="other",
            phase_at_request=event.phase_at_request,
            local_effect=event.local_effect,
            state_version=operation.state_version + 1,
        )
    assert operation.revocations.get() == event


def _read_from_another_session(operation):
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(_session, lambda: ExternalOperation.objects.get(pk=operation.pk)).result(
            timeout=5
        )


def test_revocation_journal_failure_rolls_back_event_lease_and_outcome(approved, monkeypatch):
    operation, decision = approved
    claim = services.claim_dispatch(operation.pk)
    original = services._transition

    def fail_after_insert(*args, **kwargs):
        original(*args, **kwargs)
        raise IntegrityError("synthetic transition failure")

    monkeypatch.setattr(services, "_transition", fail_after_insert)
    with pytest.raises(IntegrityError, match="synthetic transition failure"):
        _revoke(operation, decision)
    snapshot = _read_from_another_session(operation)
    assert snapshot.state == "claimed" and snapshot.state_version == claim.state_version
    assert snapshot.lease_token == claim.token
    assert snapshot.attempts.get().transport_outcome == "pending"
    assert not snapshot.revocations.exists()
    assert snapshot.transitions.count() == claim.state_version + 1


@pytest.mark.parametrize("commit_applied", [False, True])
def test_unconfirmed_dispatch_commit_never_starts_transport(approved, monkeypatch, commit_applied):
    operation, _ = approved
    claim = services.claim_dispatch(operation.pk)
    db = transaction.get_connection()
    commit = db.commit
    calls = []

    def lose_confirmation():
        if commit_applied:
            commit()
        raise DatabaseError("synthetic commit error")

    with monkeypatch.context() as patch:
        patch.setattr(db, "commit", lose_confirmation)
        with pytest.raises(DatabaseError, match="synthetic commit error"):
            async_to_sync(worker._dispatch)(claim, _transport(calls))
    assert calls == []
    snapshot = _read_from_another_session(operation)
    assert snapshot.state == ("dispatching" if commit_applied else "claimed")
    assert snapshot.state_version == claim.state_version + int(commit_applied)
    assert (snapshot.attempts.get().dispatch_authorized_at is not None) == commit_applied
    assert not snapshot.evidence.exists()
    if commit_applied:
        assert not effects.begin_reviewed_dispatch(claim)


def test_outer_transaction_cannot_supply_dispatch_permission(approved):
    operation, _ = approved
    claim = services.claim_dispatch(operation.pk)
    calls = []
    with transaction.atomic(), pytest.raises(RuntimeError, match="committed transaction"):
        async_to_sync(worker._dispatch)(claim, _transport(calls))
    snapshot = _read_from_another_session(operation)
    assert calls == [] and snapshot.state == "claimed"
    assert snapshot.attempts.get().dispatch_authorized_at is None


@pytest.mark.parametrize("phase", ["lookup", "prepared"])
def test_revocation_cannot_be_lost_across_retry_preparation(
    operation_factory, setup, monkeypatch, settings, phase
):
    # The fixtures create different owners. Bind both operations to the same local adapter.
    settings.SIDE_EFFECTS_DEMO_PROVIDER_URL = "http://127.0.0.1:18232"
    operation = operation_factory()
    decision = _retry(operation)
    ready = effects.create(setup)
    assert ready.owner_id != operation.owner_id
    calls = []
    paused, release = Event(), Event()
    prepare = services.prepare_authorized_retry

    def barrier():
        paused.set()
        assert release.wait(timeout=10)

    def prepare_and_pause(*args, **kwargs):
        result = prepare(*args, **kwargs)
        assert result.retry_ready
        barrier()
        return result

    def receive(request):
        calls.append(request.url.path)
        if request.url.path == "/reconcile":
            if phase == "lookup":
                barrier()
            return fixtures.response(request, "not_accepted_proven")
        return fixtures.response(request)

    if phase == "prepared":
        monkeypatch.setattr(services, "prepare_authorized_retry", prepare_and_pause)
    monkeypatch.setattr(worker, "configured_provider", lambda: fixtures.adapter(receive))
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(_session, lambda: async_to_sync(worker.process_batch)(1))
        try:
            assert paused.wait(timeout=5)
            operation.refresh_from_db()
            token = operation.lease_token
            assert operation.reconciliation_count == 1
            if phase == "lookup":
                assert operation.state == "reconciling" and token is not None
            else:
                assert operation.retry_ready and operation.state == "retry_authorized"
            event, created = _revoke(operation, decision)
            assert created and event.approval_id == decision.pk
            operation.refresh_from_db()
            assert operation.lease_token == token and not operation.retry_ready
        finally:
            release.set()
        assert pending.result(timeout=5) == 1
    operation.refresh_from_db()
    assert operation.reconciliation_count == operation.attempt_count == 1
    assert operation.evidence.filter(source="reconciliation").count() == 1
    assert operation.pending_decision_id is None
    assert services.claim_dispatch(operation.pk) is None
    assert async_to_sync(worker._due_operations)(1, None) == [ready.pk]
    assert async_to_sync(worker.process_batch)(1) == 1
    assert calls == ["/reconcile", "/send"]
    ready.refresh_from_db()
    assert ready.state == "accepted"


@pytest.mark.parametrize("accepted", [True, False])
def test_revoking_applied_grant_does_not_cancel_independent_lookup(approved, accepted):
    operation, decision = approved
    dispatch = services.claim_dispatch(operation.pk)
    assert effects.begin_reviewed_dispatch(dispatch)
    services.complete_attempt(operation.pk, dispatch.token, effects.unknown())
    manual = effects.decision(operation, operation.owner, "reconcile")
    lookup = services.claim_reconciliation(operation.pk)
    event, created = _revoke(operation, decision)
    assert created and event.attempt_id == dispatch.attempt_id
    operation.refresh_from_db()
    assert operation.lease_token == lookup.token
    assert operation.pending_decision_id == manual.pk
    assert services.heartbeat(operation.pk, lookup.token)
    result = effects.accepted() if accepted else effects.unknown()
    operation = services.apply_reconciliation(operation.pk, lookup.token, result)
    assert operation.state == ("accepted" if accepted else "review_required")
    assert operation.reconciliation_count == 1 and operation.pending_decision_id is None
    assert (
        operation.evidence.get(source="reconciliation").external_event_id
        == result.external_event_id
    )
    # Acceptance always supersedes a pending manual request in the existing contract.
    assert operation.decisions.get(request=manual).result == (
        "superseded" if accepted else "applied"
    )
    assert operation.revocations.get() == event


@pytest.mark.parametrize(
    "field", ["recipient_ref", "correlation_id", "intent_key", "attempt_id", "token", "binding"]
)
def test_mismatched_worker_material_cannot_authorize_the_send(approved, field, settings):
    operation, _ = approved
    claim = services.claim_dispatch(operation.pk)
    if field in ("recipient_ref", "correlation_id"):
        claim.payload[field] += "-changed"
    elif field == "binding":
        # The old adapter still agrees with the claim, but the server binding changed.
        settings.SIDE_EFFECTS_DEMO_PROVIDER_URL = "http://127.0.0.1:18233"
    else:
        claim = replace(claim, **{field: "other" if field == "intent_key" else uuid4()})
    calls = []
    async_to_sync(worker._dispatch)(claim, _transport(calls))
    operation.refresh_from_db()
    assert calls == []
    assert operation.attempts.get().dispatch_authorized_at is None
    assert not operation.transitions.filter(to_state="dispatching").exists()


def test_initial_policy_and_recipient_are_immutable_and_retry_cannot_bypass_hold(setup, settings):
    settings.SIDE_EFFECTS_REQUIRE_INITIAL_APPROVAL = True
    operation = effects.create(setup)
    settings.SIDE_EFFECTS_REQUIRE_INITIAL_APPROVAL = False
    assert effects.create(setup).requires_initial_approval
    with pytest.raises(services.IntentConflict):
        effects.create(setup, payload=operation.payload | {"recipient_ref": "demo-recipient-other"})
    with pytest.raises(ValueError, match="immutable"):
        ExternalOperation.objects.filter(pk=operation.pk).update(requires_initial_approval=False)
    assert effects.decision(operation, operation.owner, "retry").result == "denied"
    assert services.claim_dispatch(operation.pk) is None
    assert not services.prepare_authorized_retry(operation.pk).retry_ready
    assert services.claim_reconciliation(operation.pk) is None
    assert operation.attempts.count() == 0
    assert not operation.evidence.exists()


def test_expired_uncommitted_claim_preserves_budget_and_requires_a_new_approval(approved, settings):
    settings.SIDE_EFFECTS_MAX_ATTEMPTS = 1
    operation, decision = approved
    claim = services.claim_dispatch(operation.pk)
    assert services.heartbeat(operation.pk, claim.token)
    effects.expire(operation)
    operation.refresh_from_db()
    assert operation_review_status(operation)["expired_lease"]
    assert async_to_sync(worker._due_operations)(1, None) == [operation.pk]
    assert not effects.begin_reviewed_dispatch(claim)
    async_to_sync(worker.process_batch)(1)
    operation.refresh_from_db()
    attempt = operation.attempts.get()
    assert attempt.transport_outcome == "not_sent" and attempt.dispatch_authorized_at is None
    assert operation.lease_token is None and not services.heartbeat(operation.pk, claim.token)
    assert operation.reconciliation_count == 0
    assert services.claim_dispatch(operation.pk) is None
    replacement = effects.decision(operation, operation.owner, "approve")
    assert replacement.result == "queued" and replacement.pk != decision.pk
    retry = services.claim_dispatch(operation.pk)
    assert effects.begin_reviewed_dispatch(retry)
    operation = services.complete_attempt(operation.pk, retry.token, effects.accepted())
    assert operation.attempt_count == 2 and operation.state == "accepted"
    assert operation.attempts.get(pk=retry.attempt_id).authorization_id == replacement.pk


def test_revoke_remains_available_when_managed_access_expires(case, monkeypatch):
    operation = case.operation
    approval = _retry(operation)
    monkeypatch.setattr(timezone, "now", lambda: case.grant.ends_at)
    assert effects.decision(operation, operation.owner, "retry").result == "denied"
    event, created = _revoke(operation, approval)
    assert created and event.approval_id == approval.pk
    assert not services.prepare_authorized_retry(operation.pk).retry_ready
    assert services.claim_dispatch(operation.pk) is None


def test_approval_result_is_not_a_revocation_target_and_before_c_cannot_complete(approved):
    operation, approval = approved
    claim = services.claim_dispatch(operation.pk)
    assert not services.is_dispatch_current(operation.pk, claim.token)
    with pytest.raises(services.StaleLease):
        services.complete_attempt(operation.pk, claim.token, effects.accepted())
    with pytest.raises(services.SideEffectError):
        _revoke(operation, operation.decisions.get(request=approval))
    assert not operation.revocations.exists() and not operation.evidence.exists()
    assert effects.begin_reviewed_dispatch(claim)
    services.complete_attempt(operation.pk, claim.token, effects.accepted())
    event, created = _revoke(operation, approval)
    assert created and event.local_effect == "already_accepted"
    operation.refresh_from_db()
    assert operation.state == "accepted" and operation.provider_reference == "provider-receipt-1"


def test_exactly_one_commit_for_two_concurrent_begins_under_one_lease(approved):
    operation, decision = approved
    claim = services.claim_dispatch(operation.pk)

    def begin():
        return effects.begin_reviewed_dispatch(claim)

    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = _contend(pool, operation, begin, begin)
        assert [future.result(timeout=5) for future in attempts] == [True, False]
    assert not begin()
    operation.refresh_from_db()
    assert operation.state == "dispatching" and operation.state_version == claim.state_version + 1
    granted = operation.transitions.get(reason_code="dispatch_authorized")
    assert granted.decision_id == decision.pk and granted.attempt_id == claim.attempt_id
    assert operation.attempts.get().dispatch_authorized_at is not None
    assert operation.lease_token == claim.token


def test_final_clock_is_read_again_after_authorization_checks(approved, monkeypatch):
    operation, _ = approved
    claim = services.claim_dispatch(operation.pk)
    operation.refresh_from_db()
    clock = [timezone.now()]
    check = services._reviewer_current

    def cross_expiry(*args, **kwargs):
        allowed = check(*args, **kwargs)
        assert allowed
        clock[0] = operation.lease_expires_at
        return allowed

    monkeypatch.setattr(services, "_reviewer_current", cross_expiry)
    monkeypatch.setattr(timezone, "now", lambda: clock[0])
    assert not effects.begin_reviewed_dispatch(claim)
    assert clock[0] == operation.lease_expires_at
    assert operation.attempts.get().dispatch_authorized_at is None


@pytest.mark.parametrize("phase", ["legacy", "reconciliation"])
def test_legacy_and_observation_workers_also_refuse_nested_http(operation_factory, phase):
    operation = operation_factory()
    if phase == "reconciliation":
        first = services.claim_dispatch(operation.pk)
        services.complete_attempt(operation.pk, first.token, effects.unknown())
    calls = []
    transport = _transport(calls)
    with pytest.raises(RuntimeError, match="commit"), transaction.atomic():
        async_to_sync(worker.process_operation)(operation.pk, adapter=transport)
    assert not calls


@pytest.mark.parametrize("revoke_before_lookup", [True, False])
def test_negative_lookup_cannot_settle_an_authorized_but_delayed_post(
    approved, revoke_before_lookup
):
    operation, decision = approved
    claim = services.claim_dispatch(operation.pk)
    assert effects.begin_reviewed_dispatch(claim)
    # The worker is paused between COMMIT and HTTP. Its lease can expire while
    # the independent provider still truthfully reports an empty result.
    if revoke_before_lookup:
        _revoke(operation, decision)
    effects.expire(operation)
    lookup = services.claim_reconciliation(operation.pk)
    services.apply_reconciliation(operation.pk, lookup.token, effects.rejected())
    if not revoke_before_lookup:
        _revoke(operation, decision)
    operation.refresh_from_db()
    assert operation.evidence.get().finding == "not_accepted_proven"
    assert operation.attempts.get().transport_outcome == "unknown"
    assert operation.state == "review_required" and operation.last_finding == "unknown"
    assert effects.decision(operation, operation.owner, "retry").result == "denied"
    assert services.claim_dispatch(operation.pk) is None
    with pytest.raises(services.StaleLease):
        services.complete_attempt(operation.pk, claim.token, effects.accepted())
    operation = services.record_evidence(operation.pk, effects.accepted(), source="webhook")
    assert operation.state == "accepted" and operation.revocations.count() == 1
    assert operation.attempt_count == operation.reconciliation_count == 1


def test_audit_fields_reference_claim_before_stop(operation_factory, settings):
    settings.SIDE_EFFECTS_REQUIRE_INITIAL_APPROVAL = True
    op = operation_factory()
    decision = effects.decision(op, op.owner, "approve")
    claim = services.claim_dispatch(op.pk)
    event, _ = services.request_revocation(op.pk, decision.pk, op.owner_id, "changed_mind")
    op.refresh_from_db()
    transition = op.transitions.get(state_version=event.state_version)
    assert op.state == "held"
    assert event.phase_at_request == "claimed"
    assert transition.attempt_id == claim.attempt_id == event.attempt_id
