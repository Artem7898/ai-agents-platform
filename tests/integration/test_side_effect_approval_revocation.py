"""Race real PostgreSQL workers with an independent, synthetic HTTP server."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
from threading import Event

import pytest
from asgiref.sync import async_to_sync
from django.db import connection, connections
from django.utils import timezone

from src.side_effects import services, worker
from src.side_effects.providers.base import Finding, ReconciliationFinding
from src.side_effects.providers.fake_email import (
    REQUEST_TIMEOUT_SECONDS,
    FakeEmailProvider,
    configured_provider,
)
from tests.integration import test_side_effects_crash as proof

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.postgresql]

POLICIES = pytest.mark.parametrize("policy", ["strict", "provider_idempotent"])


@pytest.fixture(autouse=True)
def postgres(settings):
    proof.require_postgresql()
    settings.SIDE_EFFECTS_REQUIRE_INITIAL_APPROVAL = True


@pytest.fixture
def entries(monkeypatch):
    """Observe entry before delegation, independently of the HTTP ledger."""
    entered = []
    send = FakeEmailProvider.send

    async def count(self, **kwargs):
        index = len(entered)
        entered.append(None)
        result = await send(self, **kwargs)
        entered[index] = result
        return result

    monkeypatch.setattr(FakeEmailProvider, "send", count)
    return entered


def batch(operation):
    return async_to_sync(worker.process_batch)(1, operation_ids=[operation.pk])


def _worker(operation):
    try:
        return batch(operation)
    finally:
        connections.close_all()


@contextmanager
def paused_worker(operation, started, release):
    """The main thread issues the request on its own connection while the worker waits."""
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(_worker, operation)
        try:
            if not started.wait(timeout=8):
                if future.done():
                    future.result()
                pytest.fail("Worker did not reach the requested dispatch phase")
            operation.refresh_from_db()
            yield
            assert not connection.in_atomic_block
        finally:
            release.set()
        assert future.result(timeout=12) == 1
    operation.refresh_from_db()


@contextmanager
def paused_at_commit(operation, monkeypatch, *, before):
    """Exercise the real begin_dispatch, with a gate outside its transaction."""
    begin = services.begin_dispatch
    started, release = Event(), Event()
    calls = []

    def gated(*args, **kwargs):
        assert not connection.in_atomic_block
        calls.append((args, kwargs))
        if not before:
            authorized = begin(*args, **kwargs)
            assert authorized
        assert not connection.in_atomic_block
        started.set()
        assert release.wait(timeout=10)
        return begin(*args, **kwargs) if before else authorized

    with monkeypatch.context() as patch:
        patch.setattr(services, "begin_dispatch", gated)
        with paused_worker(operation, started, release):
            (call,) = calls
            yield call


def snapshot(operation):
    (candidate,) = async_to_sync(worker._due_operations)(1, (operation.pk,), cutoff=timezone.now())
    return candidate


def replay_stale(candidate):
    assert not async_to_sync(worker._process)(candidate, from_batch=True, scope=(candidate.pk,))


def delta(provider, entries, baseline):
    return tuple(
        end - start
        for end, start in zip(proof.counts(provider, len(entries)), baseline, strict=True)
    )


def retry_ready(operation):
    """Complete a real, fresh provider lookup but stop before the dispatch claim."""
    claim = services.claim_reconciliation(operation.pk)
    assert claim is not None
    observation = async_to_sync(configured_provider().reconcile)(
        intent_key=claim.intent_key,
        provider_reference=claim.provider_reference,
        payload_hash=claim.payload_hash,
    )
    services.apply_reconciliation(operation.pk, claim.token, observation)
    prepared = services.prepare_authorized_retry(operation.pk)
    assert prepared.retry_ready and prepared.state == "retry_authorized"
    operation.refresh_from_db()


def grant(settings, provider, mode="initial"):
    _, _, operation = proof.make_operation(settings, provider)
    approval = proof.review(operation, "approve")
    assert approval.result == "queued"
    if mode != "initial":
        provider.incomplete_response = mode == "prior-unknown"
        provider.reject_next_send = mode == "retry"
        provider.lookup = "unknown" if mode == "prior-unknown" else "not_accepted"
        assert batch(operation) == 1
        operation.refresh_from_db()
        assert operation.last_finding == (
            "unknown" if mode == "prior-unknown" else "not_accepted_proven"
        )
        approval = proof.review(operation, "retry")
        assert approval.result == "queued"
        retry_ready(operation)
    operation.refresh_from_db()
    assert operation.pending_decision_id == approval.pk
    return operation, approval


def check_live_window(operation):
    if operation.policy == "provider_idempotent":
        assert operation.idempotency_expires_at > timezone.now() + timedelta(
            seconds=REQUEST_TIMEOUT_SECONDS
        )


def test_queue_waits_for_initial_approval_even_when_setting_is_later_disabled(settings, tmp_path):
    with proof.provider_fixture(tmp_path) as provider:
        _, _, operation = proof.make_operation(settings, provider)
        settings.SIDE_EFFECTS_REQUIRE_INITIAL_APPROVAL = False
        batch(operation)
        async_to_sync(worker.process_operation)(operation.pk)
        operation.refresh_from_db()
        observed = provider.observations()
        assert (
            operation.state,
            operation.attempt_count,
            observed["send_requests"],
            observed["simulated_delivery_count"],
        ) == ("held", 0, 0, 0)


@pytest.mark.parametrize("mode", ["initial", "retry"])
def test_revocation_before_claim_blocks_dispatch(settings, tmp_path, request, entries, mode):
    with proof.provider_fixture(tmp_path) as provider:
        operation, approval = grant(settings, provider, mode)
        original = proof.identity(operation)
        candidate = snapshot(operation)
        attempts = operation.attempt_count
        baseline = proof.counts(provider, len(entries))
        event = proof.revoke(operation, approval)
        assert proof.revoke(operation, approval, repeat=True) == event
        replay_stale(candidate)
        assert services.claim_dispatch(operation.pk) is None
        assert batch(operation) == 0
        assert batch(operation) == 0
        operation.refresh_from_db()
        assert not operation.retry_ready and not operation.pending_decision_id
        assert operation.attempt_count == operation.attempts.count() == attempts
        measured = delta(provider, entries, baseline)
        assert measured == (0, 0, 0, 0)
        detail = proof.assert_proof(
            request,
            "R1",
            operation,
            approval,
            event,
            original,
            provider,
            measured,
            stale="snapshot rejected",
            setup_reconcile=baseline[3],
        )
        assert detail["revocation"]["local_effect"] == "blocked_before_dispatch"
        assert not detail["can_revoke"]

        # Same canonical bytes under another workflow key, independent approval.
        _, _, other = proof.make_operation(settings, provider, payload=operation.payload)
        assert (
            other.payload_hash == operation.payload_hash
            and other.intent_key != operation.intent_key
        )
        proof.review(other, "approve")
        assert async_to_sync(worker.process_batch)(1, operation_ids=[operation.pk, other.pk]) == 1
        other.refresh_from_db()
        assert other.state == "accepted" and other.attempt_count == 1
        assert provider.observations()["receipts"][-1]["intent_key"] == other.intent_key


@pytest.mark.parametrize("mode", ["initial", "retry", "prior-unknown"])
def test_revocation_after_claim_before_dispatch_marks_not_sent(
    settings, tmp_path, request, entries, monkeypatch, mode
):
    with proof.provider_fixture(tmp_path, idempotent=mode == "prior-unknown") as provider:
        operation, approval = grant(settings, provider, mode)
        original = proof.identity(operation)
        opened = proof.card(operation)
        assert opened["approval_id"] == str(approval.pk)
        baseline = proof.counts(provider, len(entries))
        attempts = operation.attempt_count
        expiry = operation.idempotency_expires_at
        with paused_at_commit(operation, monkeypatch, before=True) as (args, kwargs):
            assert (
                operation.state == "claimed" and operation.state_version > opened["state_version"]
            )
            attempt = operation.attempts.get(authorization=approval)
            assert attempt.dispatch_authorized_at is None
            assert services.claim_dispatch(operation.pk) is None
            assert batch(operation) == 0
            event = proof.revoke(operation, approval)
        assert not services.begin_dispatch(*args, **kwargs)
        proof.check_stale(operation, attempt)
        attempt.refresh_from_db()
        assert attempt.dispatch_authorized_at is None
        assert (attempt.transport_outcome, attempt.error_kind) == ("not_sent", "approval_revoked")
        assert operation.attempt_count == operation.attempts.count() == attempts + 1
        assert operation.idempotency_expires_at == expiry
        assert approval.outcome.result == "applied"
        assert services.claim_dispatch(operation.pk) is None
        batch(operation)
        if mode == "prior-unknown":
            operation.refresh_from_db()
            assert operation.attempts.first().transport_outcome == "unknown"
            assert operation.last_finding == "unknown" and operation.unknown_since
            assert operation.state in {"outcome_unknown", "review_required"}
            check_live_window(operation)
        measured = delta(provider, entries, baseline)
        assert measured[:3] == (0, 0, 0)
        detail = proof.assert_proof(
            request,
            "R2",
            operation,
            approval,
            event,
            original,
            provider,
            measured,
            stale="rejected",
            setup_reconcile=baseline[3],
        )
        assert detail["revocation"]["local_effect"] == "blocked_before_dispatch"


def test_local_stop_preserves_dispatch_budget_and_allows_fresh_initial_grant(
    settings, tmp_path, entries, monkeypatch
):
    settings.SIDE_EFFECTS_MAX_ATTEMPTS = 1
    with proof.provider_fixture(tmp_path) as provider:
        operation, approval = grant(settings, provider)
        with paused_at_commit(operation, monkeypatch, before=True):
            proof.revoke(operation, approval)
        assert not entries
        new = proof.review(operation, "approve")
        assert new.pk != approval.pk
        assert batch(operation) == 1
        operation.refresh_from_db()
        assert operation.state == "accepted" and operation.attempt_count == 2
        assert operation.attempts.last().authorization_id == new.pk
        assert proof.counts(provider, len(entries)) == (1, 1, 1, 0)


def wait_for_lookup(operation):
    """Respect the persisted reconciliation backoff, independent of thread ordering."""
    operation.refresh_from_db()
    assert operation.next_reconcile_at is not None
    remaining = (operation.next_reconcile_at - timezone.now()).total_seconds()
    assert remaining <= 2
    if remaining > 0:
        Event().wait(timeout=remaining)
    assert batch(operation) == 1


def revoke_in_flight(operation, approval):
    assert operation.state == "dispatching"
    attempt = operation.attempts.get(authorization=approval)
    assert attempt.dispatch_authorized_at and attempt.transport_outcome == "pending"
    event = proof.revoke(operation, approval)
    assert operation.state == "dispatching"
    assert operation.lease_token == attempt.worker_token
    visible = proof.card(operation)
    assert visible["revocation"]["local_effect"] == "revoked_after_dispatch"
    assert visible["provider_outcome"] == "unknown" and visible["requires_human_attention"]
    assert not visible["can_revoke"]
    return event


@POLICIES
def test_revocation_during_inflight_request_preserves_unknown_and_reconciles(
    settings, tmp_path, request, entries, policy
):
    settings.SIDE_EFFECTS_MAX_RECONCILIATIONS = 2
    with proof.provider_fixture(
        tmp_path, idempotent=policy == "provider_idempotent", block_send=True
    ) as provider:
        provider.incomplete_response = True
        provider.lookup = "unknown"
        operation, approval = grant(settings, provider)
        original = proof.identity(operation)
        with paused_worker(operation, provider.accepted, provider.release):
            assert proof.counts(provider, len(entries)) == (1, 1, 1, 0)
            event = revoke_in_flight(operation, approval)
            expiry = operation.idempotency_expires_at
        assert operation.attempts.get().transport_outcome == "unknown"
        proof.check_stale(operation, operation.attempts.get())
        wait_for_lookup(operation)
        wait_for_lookup(operation)
        operation.refresh_from_db()
        assert operation.state == "review_required" and operation.last_finding == "unknown"
        assert operation.unknown_since and not operation.provider_reference
        assert operation.idempotency_expires_at == expiry
        check_live_window(operation)
        assert proof.review(operation, "retry").result == "denied"
        assert services.claim_dispatch(operation.pk) is None
        assert not services.prepare_authorized_retry(operation.pk).retry_ready
        assert batch(operation) == 0
        measured = proof.counts(provider, len(entries))
        assert measured == (1, 1, 1, 2)
        detail = proof.assert_proof(
            request,
            "R3",
            operation,
            approval,
            event,
            original,
            provider,
            measured,
            stale="rejected",
        )
        assert detail["provider_outcome"] == "unknown" and detail["requires_human_attention"]
        assert not operation.evidence.exclude(finding="unknown").exists()


@POLICIES
@pytest.mark.parametrize("gate", ["before-acceptance", "before-response", "before-http"])
def test_provider_acceptance_after_revocation_preserves_both_facts(
    settings, tmp_path, request, entries, policy, gate, monkeypatch
):
    with proof.provider_fixture(tmp_path, idempotent=policy == "provider_idempotent") as provider:
        operation, approval = grant(settings, provider)
        original = proof.identity(operation)
        if gate == "before-http":
            barrier = paused_at_commit(operation, monkeypatch, before=False)
            expected = (0, 0, 0, 0)
        elif gate == "before-acceptance":
            provider.block_before_acceptance = True
            barrier = paused_worker(operation, provider.received, provider.release)
            expected = (1, 1, 0, 0)
        else:
            provider.block_send = True
            barrier = paused_worker(operation, provider.accepted, provider.release)
            expected = (1, 1, 1, 0)
        with barrier:
            assert proof.counts(provider, len(entries)) == expected
            event = revoke_in_flight(operation, approval)
            assert proof.counts(provider, len(entries)) == expected
        assert operation.state == "accepted"
        original_reference = provider.observations()["receipts"][0]["provider_reference"]
        assert operation.provider_reference == original_reference
        proof.check_stale(operation, operation.attempts.get())
        (finding,) = entries
        assert finding.finding == Finding.ACCEPTED
        services.record_evidence(operation.pk, finding, source="webhook")
        assert operation.evidence.count() == 1
        for later in (
            ReconciliationFinding(Finding.UNKNOWN),
            ReconciliationFinding(
                Finding.NOT_ACCEPTED_PROVEN,
                authoritative=True,
                completeness_scope="intent",
                event_type="not_accepted",
            ),
        ):
            services.record_evidence(operation.pk, later)
        assert batch(operation) == 0
        assert services.claim_dispatch(operation.pk) is None
        measured = proof.counts(provider, len(entries))
        assert measured == (1, 1, 1, 0)
        detail = proof.assert_proof(
            request,
            "R4",
            operation,
            approval,
            event,
            original,
            provider,
            measured,
            gate=gate,
            stale="rejected",
        )
        assert detail["revocation"]["local_effect"] == "revoked_after_dispatch"
        assert detail["provider_outcome"] == operation.state == "accepted"
        assert detail["provider_reference"] == original_reference
        assert not detail["requires_human_attention"]


@POLICIES
@pytest.mark.parametrize("outcome", ["confirmed", "partial", "unconfirmed", "late", "receipt"])
def test_non_acceptance_after_revocation_requires_fresh_approval_and_lookup(
    settings, tmp_path, request, entries, policy, outcome
):
    with proof.provider_fixture(tmp_path, idempotent=policy == "provider_idempotent") as provider:
        operation, approval = grant(settings, provider)
        original = proof.identity(operation)
        stale = snapshot(operation)
        provider.block_before_acceptance = True
        provider.reject_next_send = outcome != "late"
        provider.incomplete_response = outcome == "late"
        provider.lookup = "not_accepted"
        with paused_worker(operation, provider.received, provider.release):
            event = revoke_in_flight(operation, approval)
        first = operation.attempts.get()
        proof.check_stale(operation, first)
        if outcome == "late":
            # A negative snapshot cannot settle a lost response. The independent
            # provider actually committed the first request, hidden from the app.
            assert first.transport_outcome == "unknown"
            wait_for_lookup(operation)
            operation.refresh_from_db()
            assert operation.state == "review_required" and operation.last_finding == "unknown"
            assert proof.review(operation, "retry").result == "denied"
            check_live_window(operation)
            batch(operation)
            measured = proof.counts(provider, len(entries))
            assert measured[:3] == (1, 1, 1) and measured[3] >= 1
            detail = proof.assert_proof(
                request,
                "R5a",
                operation,
                approval,
                event,
                original,
                provider,
                measured,
                stale="rejected",
                outcome=outcome,
            )
            assert detail["provider_outcome"] == "unknown"
            return

        assert first.transport_outcome == "not_accepted_proven"
        assert proof.review(operation, "reconcile").result == "queued"
        assert batch(operation) == 1
        operation.refresh_from_db()
        assert operation.state == "not_accepted_proven"
        assert (
            operation.evidence.filter(
                source="reconciliation",
                is_authoritative=True,
                completeness_scope="intent",
                finding="not_accepted_proven",
            ).count()
            == 1
        )
        replay_stale(stale)
        assert services.claim_dispatch(operation.pk) is None
        assert not services.prepare_authorized_retry(operation.pk).retry_ready
        for _ in range(2):
            assert batch(operation) == 0
        check_live_window(operation)
        measured = proof.counts(provider, len(entries))
        assert measured == (1, 1, 0, 1)
        detail = proof.assert_proof(
            request,
            "R5a",
            operation,
            approval,
            event,
            original,
            provider,
            measured,
            stale="rejected",
            outcome=outcome,
        )
        assert detail["provider_outcome"] == "not_accepted_proven"

        next_approval = proof.review(operation, "retry")
        assert next_approval.pk != approval.pk and next_approval.result == "queued"
        operation.refresh_from_db()
        assert proof.revoke(operation, approval, repeat=True) == event
        assert operation.pending_decision_id == next_approval.pk
        assert services.claim_dispatch(operation.pk) is None
        assert proof.counts(provider, len(entries)) == measured
        provider.lookup = outcome if outcome in {"partial", "unconfirmed"} else "not_accepted"
        if outcome == "receipt":
            # A trusted late positive callback wins over the fresh lookup
            # between the preparation of B and its dispatch claim.
            retry_ready(operation)
            previous = snapshot(operation)
            services.record_evidence(
                operation.pk,
                ReconciliationFinding(
                    Finding.ACCEPTED,
                    provider_reference="late-receipt",
                    authoritative=True,
                    event_type="accepted",
                ),
            )
            replay_stale(previous)
        else:
            assert batch(operation) == 1
        batch(operation)
        operation.refresh_from_db()
        totals = proof.counts(provider, len(entries))
        second = operation.attempts.filter(authorization=next_approval).first()
        if outcome == "confirmed":
            assert totals == (2, 2, 1, 2) and operation.state == "accepted"
            assert second and second.transport_outcome == "accepted"
            assert (
                second.dispatch_authorized_at
                >= operation.last_reconciled_at
                >= next_approval.created_at
            )
        else:
            assert totals[:3] == (1, 1, 0) and totals[3] >= 2
            assert second is None and not operation.retry_ready
            if outcome == "receipt":
                assert (
                    operation.state == "accepted" and operation.provider_reference == "late-receipt"
                )
            else:
                assert operation.state == "review_required" and operation.last_finding == "unknown"
        assert services.claim_dispatch(operation.pk) is None
        proof.assert_proof(
            request,
            "R5b",
            operation,
            approval,
            event,
            original,
            provider,
            totals,
            stale="rejected",
            outcome=outcome,
            approval_b=str(next_approval.pk)[:8],
            callback=outcome == "receipt",
            attempt_b=str(second.pk)[:8] if second else None,
        )
