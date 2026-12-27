"""Review and retry boundaries between dispatch, observation and recovery."""

from dataclasses import replace
from time import monotonic, sleep

import pytest
from django.db import connection
from django.utils import timezone

from src.side_effects import api, services, views
from src.side_effects.review_copy import page_copy
from tests.integration import test_side_effect_approval_revocation as gates
from tests.integration import test_side_effect_services as ledger
from tests.integration import test_side_effects_crash as proof

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.postgresql]
setup = ledger.setup


@pytest.fixture(autouse=True)
def postgres(settings):
    proof.require_postgresql()
    settings.SIDE_EFFECTS_REQUIRE_INITIAL_APPROVAL = True


def observe_before_late_post(operation):
    """Wait out the real lease without modifying database clocks."""
    deadline = monotonic() + 5
    while timezone.now() <= operation.lease_expires_at:
        assert monotonic() < deadline
        sleep(0.02)
    assert gates.batch(operation) == 1
    operation.refresh_from_db()
    assert operation.attempts.get().transport_outcome == "unknown"
    assert operation.evidence.get().finding == "not_accepted_proven"
    assert operation.last_finding == "unknown" and operation.state == "review_required"
    assert not any(o["enabled"] and o["value"] == "retry" for o in api.review_options(operation))


@pytest.mark.parametrize("withdraw", [True, False])
def test_strict_delayed_post_does_not_duplicate(settings, tmp_path, monkeypatch, withdraw):
    with proof.provider_fixture(tmp_path, idempotent=False) as provider:
        operation, approval = gates.grant(settings, provider)
        assert operation.policy == "strict" and not operation.supports_idempotent_dispatch
        settings.SIDE_EFFECTS_LEASE_SECONDS = 1
        provider.lookup = "not_accepted"
        begin = services.begin_dispatch
        with (
            gates.paused_at_commit(operation, monkeypatch, before=False),
            monkeypatch.context() as second,
        ):
            # Worker A is paused after commit and before entering the transport.
            # Worker B uses the real, unpaused implementation of begin_dispatch.
            second.setattr(services, "begin_dispatch", begin)
            assert operation.attempts.get().dispatch_authorized_at is not None
            if withdraw:
                proof.revoke(operation, approval)
            observe_before_late_post(operation)
            retry = ledger.decision(operation, operation.owner)
            if withdraw:
                assert retry.result == "denied"
            else:
                # Even a direct review request can only trigger a fresh lookup.
                assert retry.result == "queued"
                assert gates.batch(operation) == 1
                assert retry.outcome.result == "denied"
            assert provider.observations()["send_requests"] == 0
        observed = provider.observations()
        assert observed["reconcile_requests"] == (1 if withdraw else 2)
        assert observed["send_requests"] == observed["simulated_delivery_count"] == 1
        assert operation.attempts.count() == 1
        assert operation.state == "review_required" and operation.pending_decision_id is None


@pytest.mark.parametrize("historical", [False, True])
def test_negative_lookup_does_not_settle_unreviewed_or_historical_post(setup, settings, historical):
    settings.SIDE_EFFECTS_REQUIRE_INITIAL_APPROVAL = False
    operation = ledger.create(setup)
    claim = services.claim_dispatch(operation.pk)
    assert services.is_dispatch_current(operation.pk, claim.token)
    if historical:
        # Before the approval migration neither timestamp was recorded.
        operation.attempts.update(claimed_at=None, dispatch_authorized_at=None)
    ledger.expire(operation)
    observed = ledger.reconciled(operation, ledger.rejected())
    assert observed.last_finding == "unknown"
    assert api.provider_outcome(observed) == "unknown"
    retry = ledger.decision(operation, operation.owner)
    ledger.reconciled(operation, ledger.rejected())
    assert not services.prepare_authorized_retry(operation.pk).retry_ready
    assert retry.outcome.result == "denied"


@pytest.mark.parametrize("withdraw", [False, True])
def test_older_prepared_retry_cannot_use_snapshot_to_authorize_delayed_post(setup, withdraw):
    operation = ledger.create(setup)
    ledger.decision(operation, operation.owner, "approve")
    first = services.claim_dispatch(operation.pk)
    assert ledger.begin_reviewed_dispatch(first)
    services.complete_attempt(operation.pk, first.token, ledger.rejected())
    retry = ledger.decision(operation, operation.owner)
    ledger.reconciled(operation, ledger.rejected())
    assert services.prepare_authorized_retry(operation.pk).retry_ready
    # Simulate a pre-upgrade retry prepared from a negative lookup even
    # though the original authorized POST never returned a terminal refusal.
    operation.attempts.filter(pk=first.attempt_id).update(transport_outcome="unknown")
    if withdraw:
        services.request_revocation(operation.pk, retry.pk, operation.owner_id, "changed_mind")
        operation.refresh_from_db()
        assert retry.outcome.result == "revoked"
        assert operation.state == "review_required" and operation.last_finding == "unknown"
        assert operation.unknown_since is not None and operation.next_reconcile_at is not None
    else:
        assert services.claim_dispatch(operation.pk) is None
        assert retry.outcome.result == "denied"
    assert operation.attempts.count() == 1


@pytest.mark.parametrize(
    ("maximum", "interrupt", "result"),
    [(5, False, "applied"), (5, True, "applied"), (1, True, "denied")],
)
def test_reviewed_retry_resolves_after_last_automatic_lookup(
    maximum, interrupt, result, settings, tmp_path, monkeypatch
):
    settings.SIDE_EFFECTS_MAX_RECONCILIATIONS = maximum
    with proof.provider_fixture(tmp_path, idempotent=True) as provider:
        operation, _ = gates.grant(settings, provider)
        provider.incomplete_response = True
        provider.lookup = "unknown"
        assert gates.batch(operation) == 1
        for _ in range(maximum - 1):
            gates.wait_for_lookup(operation)
        provider.incomplete_response = False
        approval = ledger.decision(operation, operation.owner)
        assert approval.result == "queued"
        if interrupt:

            def interrupt_after_observation(*args, **kwargs):
                assert not connection.in_atomic_block
                raise InterruptedError("worker stopped after reconciliation commit")

            with monkeypatch.context() as patch:
                patch.setattr(services, "prepare_authorized_retry", interrupt_after_observation)
                with pytest.raises(InterruptedError):
                    gates.batch(operation)
            operation.refresh_from_db()
            assert operation.pending_decision_id == approval.pk
            assert operation.state == "review_required" and operation.next_reconcile_at is None
            # The replacement can perform only a fresh check within the separate
            # review budget. If exhausted, resolve the request without sending.
            gates.batch(operation)
        else:
            assert gates.batch(operation) == 1
        assert gates.batch(operation) == 0
        operation.refresh_from_db()
        assert operation.pending_decision_id is None and approval.outcome.result == result
        assert operation.reconciliation_count == maximum + int(interrupt and result == "applied")
        assert operation.state == ("accepted" if result == "applied" else "review_required")
        observed = provider.observations()
        assert observed["reconcile_requests"] == operation.reconciliation_count
        assert observed["send_requests"] == (2 if result == "applied" else 1)
        assert observed["simulated_delivery_count"] == 1


@pytest.mark.parametrize("event", ["none", "replay", "conflict", "new"])
def test_only_new_evidence_can_invalidate_a_fresh_retry_lookup(event, setup):
    operation = ledger.create(setup)
    ledger.decision(operation, operation.owner, "approve")
    first = services.claim_dispatch(operation.pk)
    assert ledger.begin_reviewed_dispatch(first)
    original = ledger.rejected()
    services.complete_attempt(operation.pk, first.token, original)
    approval = ledger.decision(operation, operation.owner)
    ledger.reconciled(operation, ledger.rejected())
    assert services.prepare_authorized_retry(operation.pk).retry_ready
    retry = services.claim_dispatch(operation.pk)
    operation.refresh_from_db()
    version = operation.state_version
    freshness = operation.last_reconciled_at
    if event == "replay":
        services.record_evidence(operation.pk, original, source="webhook")
    elif event == "conflict":
        with pytest.raises(services.IntentConflict):
            services.record_evidence(
                operation.pk, replace(original, authoritative=False), source="webhook"
            )
    elif event == "new":
        services.record_evidence(operation.pk, ledger.rejected(), source="webhook")
    operation.refresh_from_db()
    assert operation.evidence.count() == 2 + int(event == "new")
    assert operation.state_version == version + int(event == "new")
    assert operation.last_reconciled_at == (None if event == "new" else freshness)
    assert ledger.begin_reviewed_dispatch(retry) == (event != "new")
    attempt = operation.attempts.get(authorization=approval)
    if event == "new":
        assert attempt.error_kind == "provider_evidence_changed"
        assert attempt.transport_outcome == "not_sent"
    else:
        assert attempt.dispatch_authorized_at is not None


def test_live_lookup_can_report_a_previously_recorded_event(setup):
    operation = ledger.create(setup)
    ledger.decision(operation, operation.owner, "approve")
    first = services.claim_dispatch(operation.pk)
    assert ledger.begin_reviewed_dispatch(first)
    refusal = ledger.rejected()
    services.complete_attempt(operation.pk, first.token, refusal)
    ledger.decision(operation, operation.owner)
    observed = ledger.reconciled(operation, refusal)
    assert observed.evidence.count() == 1
    assert observed.lease_token is None and observed.reconciliation_count == 1
    assert services.prepare_authorized_retry(operation.pk).retry_ready
    assert ledger.begin_reviewed_dispatch(services.claim_dispatch(operation.pk))


@pytest.mark.parametrize("hold_first", [False, True])
def test_revoking_after_a_hold_preserves_uncertainty(hold_first, settings, tmp_path, monkeypatch):
    with proof.provider_fixture(tmp_path, idempotent=False) as provider:
        operation, approval = gates.grant(settings, provider)
        settings.SIDE_EFFECTS_LEASE_SECONDS = 1
        provider.lookup = "not_accepted"
        with gates.paused_at_commit(operation, monkeypatch, before=False):
            observe_before_late_post(operation)
            if hold_first:
                assert proof.review(operation, "hold").result == "held"
            proof.revoke(operation, approval)
            assert services.revocation_blocks_retry(operation)
        assert provider.observations()["simulated_delivery_count"] == 1
        detail = proof.card(operation)
        assert detail["state"] == ("held" if hold_first else "review_required")
        assert detail["provider_outcome"] == "unknown"
        copy = page_copy("en")
        assert views._revocation_notice(detail, copy) == copy["notice_unknown"]
        if hold_first:
            assert operation.next_reconcile_at is None and gates.batch(operation) == 0


@pytest.mark.parametrize("hold_first", [False, True])
def test_historical_negative_snapshot_does_not_imply_refusal(
    hold_first, setup, django_assert_num_queries
):
    operation = ledger.create(setup)
    approval = ledger.decision(operation, operation.owner, "approve")
    claim = services.claim_dispatch(operation.pk)
    assert ledger.begin_reviewed_dispatch(claim)
    services.complete_attempt(operation.pk, claim.token, ledger.rejected())
    ledger.reconciled(operation, ledger.rejected())
    if hold_first:
        assert ledger.decision(operation, operation.owner, "hold").result == "held"
    # Restore the combination written by older workers before the fix.
    operation.attempts.filter(pk=claim.attempt_id).update(transport_outcome="unknown")
    owner = operation.owner
    with django_assert_num_queries(1):
        listed = api.review_operations_for(owner).get(pk=operation.pk)
        row = api.operation_row(listed, can_review=True)
    assert row["provider_outcome"] == "unknown"
    expected = "held" if hold_first else "review_required"
    assert row["state_label"] == api.STATE_PRESENTATION[expected][0]
    assert not any(o["enabled"] and o["value"] == "retry" for o in api.review_options(listed))
    services.request_revocation(operation.pk, approval.pk, owner.pk, "changed_mind")
    operation.refresh_from_db()
    assert operation.last_finding == "unknown" and operation.unknown_since is not None
    assert operation.state == expected
    assert (operation.next_reconcile_at is None) == hold_first
