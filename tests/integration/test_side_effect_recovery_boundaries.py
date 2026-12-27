"""Review and retry boundaries between dispatch, observation and recovery."""

from time import monotonic, sleep

import pytest
from django.utils import timezone

from src.side_effects import api, services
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


def test_older_prepared_retry_cannot_use_snapshot_to_authorize_delayed_post(setup):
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
    assert services.claim_dispatch(operation.pk) is None
    assert retry.outcome.result == "denied"
    assert operation.attempts.count() == 1
