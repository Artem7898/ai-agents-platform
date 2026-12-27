"""Upgrade actual 0004 rows without inferring whether a historical POST ran."""

from datetime import timedelta
from uuid import uuid4

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from src.side_effects import services
from src.side_effects.models import ApprovalRevocation, ExternalOperation
from src.side_effects.providers.base import Finding
from tests.integration import test_recovery_safety_audit as audit

operations = audit.operations

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.postgresql]


def test_upgrade_preserves_legacy_dispatch_and_explicit_retry(operations, settings):
    if connection.vendor != "postgresql":
        pytest.skip("Requires the PostgreSQL migration path")
    owner, create = operations
    original, pending, used = create(), create(), create()
    legacy = [("side_effects", "0004_solana_recovery_ledger")]
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    settings.SIDE_EFFECTS_REQUIRE_INITIAL_APPROVAL = True
    try:
        executor = MigrationExecutor(connection)
        executor.migrate(legacy)
        apps = executor.loader.project_state(legacy).apps
        Operation = apps.get_model("side_effects", "ExternalOperation")
        Attempt = apps.get_model("side_effects", "ExternalAttempt")
        Decision = apps.get_model("side_effects", "HumanDecision")
        Transition = apps.get_model("side_effects", "OperationTransition")
        grants = {}
        lease = uuid4()
        past = timezone.now() - timedelta(seconds=1)
        for item in (pending, used):
            old = Operation.objects.get(pk=item.pk)
            attempt = Attempt.objects.create(
                operation=old,
                attempt_no=1,
                worker_token=uuid4(),
                transport_outcome="not_accepted_proven",
                response_at=past,
            )
            identity = dict(
                operation=old,
                payload_hash=old.payload_hash,
                provider_binding_hash=old.provider_binding_hash,
            )
            Transition.objects.create(
                **identity,
                state_version=1,
                from_state="intent_recorded",
                to_state="dispatching",
                reason_code="dispatch_claimed",
            )
            Transition.objects.create(
                **identity,
                state_version=2,
                from_state="dispatching",
                to_state="not_accepted_proven",
                reason_code="dispatch_observed",
            )
            request = Decision.objects.create(
                operation=old,
                reviewer_id=owner.pk,
                decision="retry",
                reason="synthetic",
                expected_state_version=2,
                result="queued",
            )
            grants[item.pk] = request.pk
            Transition.objects.create(
                **identity,
                state_version=3,
                from_state="not_accepted_proven",
                to_state="retry_authorized",
                reason_code="review_queued",
                decision_id=request.pk,
            )
            old.state = "retry_authorized"
            old.state_version = 3
            old.attempt_count = attempt.attempt_no
            old.last_finding = "not_accepted_proven"
            old.pending_decision = request
            if item == used:
                Transition.objects.create(
                    **identity,
                    state_version=4,
                    from_state="retry_authorized",
                    to_state="dispatching",
                    reason_code="dispatch_claimed",
                    decision_id=request.pk,
                )
                Attempt.objects.create(
                    operation=old, attempt_no=2, worker_token=lease, authorization=request
                )
                Decision.objects.create(
                    operation=old,
                    reviewer_id=owner.pk,
                    decision="retry",
                    reason="synthetic",
                    expected_state_version=2,
                    result="applied",
                    request=request,
                    applied_at=past,
                )
                old.pending_decision = None
                old.state_version = 4
                old.state = "dispatching"
                old.attempt_count = 2
                old.lease_token = lease
                old.lease_expires_at = past
            old.save()
        history = list(Transition.objects.order_by("id").values_list("pk", "state_version"))
        MigrationExecutor(connection).migrate(leaves)
        for item in (original, pending, used):
            upgraded = ExternalOperation.objects.get(pk=item.pk)
            assert not upgraded.requires_initial_approval
            assert upgraded.current_approval_id == grants.get(item.pk)
            assert (upgraded.intent_key, upgraded.payload_hash, upgraded.provider_binding_hash) == (
                item.intent_key,
                item.payload_hash,
                item.provider_binding_hash,
            )
        assert history == list(Transition.objects.order_by("id").values_list("pk", "state_version"))
        assert not ApprovalRevocation.objects.exists()
        assert services.claim_dispatch(original.pk) is not None
        event, created = services.request_revocation(
            pending.pk, grants[pending.pk], owner.pk, "changed_mind"
        )
        assert created and event.local_effect == "blocked_before_dispatch"
        assert services.claim_dispatch(pending.pk) is None

        used.refresh_from_db()
        historical = used.attempts.get(worker_token=lease)
        assert (
            historical.sent_at
            and not historical.claimed_at
            and not historical.dispatch_authorized_at
        )
        assert used.state == "dispatching" and used.state_version == 4
        event, created = services.request_revocation(used.pk, grants[used.pk], owner.pk, "other")
        assert created and event.local_effect == "prior_outcome_uncertain"
        assert event.attempt_id == historical.pk
        lookup = services.claim_reconciliation(used.pk)
        assert lookup and lookup.token != lease
        historical.refresh_from_db()
        assert (
            historical.transport_outcome == "unknown" and historical.error_kind == "lease_expired"
        )
        assert not services.heartbeat(used.pk, lease)
        assert used.transitions.filter(
            to_state="outcome_unknown", reason_code="lease_expired"
        ).exists()
        with pytest.raises(services.StaleLease):
            services.complete_attempt(used.pk, lease, audit.finding(Finding.ACCEPTED))
        observed = services.apply_reconciliation(
            used.pk, lookup.token, audit.finding(Finding.NOT_ACCEPTED_PROVEN)
        )
        assert observed.state == "review_required"
        assert services.claim_dispatch(used.pk) is None
        accepted = services.record_evidence(used.pk, audit.finding(Finding.ACCEPTED))
        assert accepted.state == "accepted" and accepted.revocations.get() == event
        assert list(accepted.transitions.values_list("state_version", flat=True)) == list(
            range(accepted.state_version + 1)
        )
    finally:
        MigrationExecutor(connection).migrate(leaves)


def test_offline_history_follows_the_actual_grant_across_withdrawal(operations, settings):
    from src.side_effects.evidence import EvidenceError, _trace
    from tests.integration.test_side_effect_services import begin_reviewed_dispatch, decision
    from tests.integration.test_side_effects_crash import operation_trace

    settings.SIDE_EFFECTS_REQUIRE_INITIAL_APPROVAL = True
    owner, create = operations
    operation = create()
    first = decision(operation, owner, "approve")
    stopped = services.claim_dispatch(operation.pk)
    services.request_revocation(operation.pk, first.pk, owner.pk, "incorrect_content")
    assert not begin_reviewed_dispatch(stopped)
    second = decision(operation, owner, "approve")
    claim = services.claim_dispatch(operation.pk)
    assert begin_reviewed_dispatch(claim)
    services.request_revocation(operation.pk, second.pk, owner.pk, "other")
    services.complete_attempt(operation.pk, claim.token, audit.finding(Finding.ACCEPTED))
    trace = operation_trace(operation)
    assert _trace(trace, operation.intent_key, operation.payload_hash)["state"] == "accepted"
    commit = next(
        row for row in trace["transitions"] if row["reason_code"] == "dispatch_authorized"
    )
    assert commit["decision_id"] == str(second.pk) and commit["attempt_id"] == str(claim.attempt_id)
    commit["decision_id"] = str(first.pk)
    with pytest.raises(EvidenceError, match="unrevoked claim"):
        _trace(trace, operation.intent_key, operation.payload_hash)
