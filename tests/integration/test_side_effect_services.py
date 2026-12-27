"""Real PostgreSQL invariants for a separate external-effect lifecycle."""

import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.db import IntegrityError, close_old_connections, connection, transaction
from django.utils import timezone

from src.runs.models import WorkflowRun
from src.side_effects import services
from src.side_effects.models import (
    ExternalAttempt,
    ExternalOperation,
    HumanDecision,
    ProviderEvidence,
)
from src.side_effects.providers.base import Finding, ReconciliationFinding
from src.workflows.models import Workflow

pytestmark = pytest.mark.django_db(transaction=True)
TOOL_ID = str(
    uuid.uuid5(uuid.UUID("9f2b24fe-fbe1-4ef9-8d8a-196eb378a659"), "record_demo_email_intent")
)


@pytest.fixture
def setup(settings):
    settings.SIDE_EFFECTS_ENABLED = True
    settings.SIDE_EFFECTS_DEMO_PROVIDER_URL = "http://127.0.0.1:9911"
    settings.SIDE_EFFECTS_DEMO_IDEMPOTENCY_WINDOW_SECONDS = 0
    settings.SIDE_EFFECTS_LEASE_SECONDS = 30
    settings.SIDE_EFFECTS_RECONCILE_BACKOFF_SECONDS = 0
    owner = get_user_model().objects.create_user(username="effect-owner-" + uuid.uuid4().hex)
    owner.user_permissions.add(Permission.objects.get(codename="review_externaloperation"))
    nodes = [{"id": "email", "kind": "tool_exec", "tool_id": TOOL_ID}]
    workflow = Workflow.objects.create(
        owner=owner, name="Effect " + uuid.uuid4().hex, nodes=nodes, edges=[]
    )
    run = WorkflowRun.objects.create(
        workflow=workflow,
        billing_owner=owner,
        workflow_snapshot=workflow.to_spec().model_dump(mode="json"),
    )
    payload = {
        "recipient_ref": "demo-recipient-abc",
        "template_id": "demo_notification_v1",
        "correlation_id": "abc",
    }
    kwargs = {
        "owner_id": owner.id,
        "run_id": run.id,
        "node_id": "email",
        "intent_key": f"{run.id}:email:tool",
        "provider": "fake_email",
        "payload": payload,
    }
    return owner, run, kwargs


def create(setup, **kwargs):
    return services.create_operation(**(setup[2] | kwargs))


def accepted(*, event_id=None, reference="provider-receipt-1"):
    return ReconciliationFinding(
        finding=Finding.ACCEPTED,
        provider_reference=reference,
        authoritative=True,
        external_event_id=event_id or str(uuid.uuid4()),
        event_type="accepted",
    )


def unknown():
    return ReconciliationFinding(finding=Finding.UNKNOWN, event_type="unknown")


def rejected():
    return ReconciliationFinding(
        finding=Finding.NOT_ACCEPTED_PROVEN,
        authoritative=True,
        completeness_scope="intent",
        event_type="not_accepted",
    )


def expire(operation):
    ExternalOperation.objects.filter(pk=operation.pk).update(
        lease_expires_at=timezone.now() - timedelta(seconds=1)
    )


def decision(operation, owner, action="retry"):
    operation.refresh_from_db()
    return services.queue_decision(
        operation_id=operation.pk,
        reviewer_id=owner.pk,
        decision=action,
        reason="Reviewed synthetic operation",
        expected_state_version=operation.state_version,
    )


def begin_reviewed_dispatch(claim):
    """Simulate the worker's final authorization, including the exact bytes it will send."""
    return services.begin_dispatch(
        claim.operation_id,
        claim.attempt_id,
        claim.token,
        payload=services.canonical_payload_bytes(claim.payload),
        intent_key=claim.intent_key,
        provider_binding_hash=claim.provider_binding_hash,
    )


def reconciled(operation, finding):
    claim = services.claim_reconciliation(operation.pk)
    assert claim is not None
    return services.apply_reconciliation(operation.pk, claim.token, finding)


def test_duplicate_intent_replays_same_immutable_row(setup):
    operation = create(setup)
    assert create(setup).pk == operation.pk
    assert ExternalOperation.objects.count() == 1
    assert operation.state == "intent_recorded" and operation.state_version == 0
    assert operation.provider_binding_hash


def test_same_intent_different_payload_rejected_before_attempt(setup):
    operation = create(setup)
    changed = setup[2]["payload"] | {"correlation_id": "changed"}
    with pytest.raises(services.IntentConflict):
        create(setup, payload=changed)
    assert operation.attempts.count() == 0
    assert ExternalOperation.objects.count() == 1


def test_disabled_feature_creates_nothing(setup, settings):
    settings.SIDE_EFFECTS_ENABLED = False
    with pytest.raises(services.FeatureDisabled):
        create(setup)
    assert not ExternalOperation.objects.exists()


def test_context_identity_and_owner_are_server_verified(setup):
    other = get_user_model().objects.create_user(username="other-" + uuid.uuid4().hex)
    with pytest.raises(services.PermissionDenied):
        create(setup, owner_id=other.pk)
    with pytest.raises(services.IntentConflict):
        create(setup, intent_key="caller-controlled")
    with pytest.raises(services.PermissionDenied):
        create(setup, node_id="other", intent_key=f"{setup[1].id}:other:tool")
    assert not ExternalOperation.objects.exists()


def test_capability_cannot_be_forged_by_caller(setup):
    with pytest.raises(services.IntentConflict):
        create(setup, supports_idempotent_dispatch=True, idempotency_window_seconds=3600)
    with pytest.raises(services.IntentConflict):
        create(setup, provider_binding_hash="0" * 64)
    assert not ExternalOperation.objects.exists()


def test_rebinding_provider_cannot_reinterpret_existing_intent(setup, settings):
    operation = create(setup)
    settings.SIDE_EFFECTS_DEMO_PROVIDER_URL = "http://127.0.0.1:9912"
    with pytest.raises(services.IntentConflict):
        create(setup)
    held = services.hold_for_provider_change(operation.pk)
    assert held.state == "held" and held.attempt_count == 0
    assert services.claim_dispatch(operation.pk) is None


@pytest.mark.parametrize(
    "field,value",
    [
        ("intent_key", "changed"),
        ("payload_hash", "0" * 64),
        ("provider_binding_hash", "f" * 64),
        ("payload", {"sensitive": "invalid"}),
        ("policy", "provider_idempotent"),
    ],
)
def test_intent_identity_is_immutable_through_save_and_update(setup, field, value):
    operation = create(setup)
    setattr(operation, field, value)
    with pytest.raises(ValueError, match="immutable"):
        operation.save()
    with pytest.raises(ValueError, match="immutable"):
        ExternalOperation.objects.filter(pk=operation.pk).update(**{field: value})


def test_crash_expiry_marks_unknown_and_never_claims_another_dispatch(setup):
    operation = create(setup)
    claim = services.claim_dispatch(operation.pk)
    assert claim is not None and claim.intent_key == operation.intent_key
    expire(operation)
    assert services.claim_dispatch(operation.pk) is None
    operation.refresh_from_db()
    assert operation.state == "outcome_unknown"
    assert operation.unknown_since is not None
    assert operation.attempt_count == 1
    assert operation.attempts.get().transport_outcome == "unknown"


def test_old_worker_cannot_finish_or_heartbeat_expired_claim(setup):
    operation = create(setup)
    claim = services.claim_dispatch(operation.pk)
    expire(operation)
    with pytest.raises(services.StaleLease):
        services.complete_attempt(operation.pk, claim.token, accepted())
    assert not services.heartbeat(operation.pk, claim.token)
    services.expire_to_unknown(operation.pk)
    successor = services.claim_reconciliation(operation.pk)
    assert successor is not None and successor.token != claim.token
    with pytest.raises(services.StaleLease):
        services.complete_attempt(operation.pk, claim.token, accepted())
    assert not operation.evidence.exists()


def test_reconciliation_proves_acceptance_without_second_attempt(setup):
    operation = create(setup)
    services.claim_dispatch(operation.pk)
    expire(operation)
    operation = reconciled(operation, accepted())
    assert operation.state == "accepted"
    assert operation.provider_reference == "provider-receipt-1"
    assert operation.attempt_count == 1
    assert operation.unknown_since is None
    assert services.claim_dispatch(operation.pk) is None


def test_missing_delayed_provider_log_never_becomes_rejection(setup):
    operation = create(setup)
    first = services.claim_dispatch(operation.pk)
    services.complete_attempt(operation.pk, first.token, unknown())
    operation.refresh_from_db()
    since = operation.unknown_since
    operation = reconciled(operation, unknown())
    assert operation.state == "review_required" and operation.last_finding == "unknown"
    assert operation.unknown_since == since
    assert operation.attempt_count == 1
    assert services.claim_dispatch(operation.pk) is None


def test_non_authoritative_rejection_is_still_unknown(setup):
    operation = create(setup)
    claim = services.claim_dispatch(operation.pk)
    result = ReconciliationFinding(
        finding=Finding.NOT_ACCEPTED_PROVEN,
        authoritative=False,
        completeness_scope="intent",
        event_type="not_accepted",
    )
    operation = services.complete_attempt(operation.pk, claim.token, result)
    assert operation.state == "review_required" and operation.last_finding == "unknown"


def test_strict_unknown_human_click_does_not_permit_send(setup):
    owner, _, _ = setup
    operation = create(setup)
    claim = services.claim_dispatch(operation.pk)
    services.complete_attempt(operation.pk, claim.token, unknown())
    request = decision(operation, owner)
    assert request.result == "queued"
    assert services.claim_dispatch(operation.pk) is None
    operation = reconciled(operation, unknown())
    operation = services.prepare_authorized_retry(operation.pk)
    assert operation.state == "review_required"
    assert services.claim_dispatch(operation.pk) is None
    assert HumanDecision.objects.get(request=request).result == "denied"
    assert operation.attempt_count == 1


def test_authoritative_nonacceptance_requires_fresh_check_after_review(setup):
    owner, _, _ = setup
    operation = create(setup)
    claim = services.claim_dispatch(operation.pk)
    services.complete_attempt(operation.pk, claim.token, rejected())
    request = decision(operation, owner)
    assert services.claim_dispatch(operation.pk) is None
    operation = services.prepare_authorized_retry(operation.pk)
    assert operation.state == "review_required"
    assert HumanDecision.objects.get(request=request).result == "denied"
    decision(operation, owner)
    operation = reconciled(operation, rejected())
    operation = services.prepare_authorized_retry(operation.pk)
    assert operation.state == "retry_authorized" and operation.retry_ready
    second = services.claim_dispatch(operation.pk)
    assert second is not None and second.intent_key == claim.intent_key
    assert second.attempt_id != claim.attempt_id
    assert ExternalAttempt.objects.filter(operation=operation).count() == 2


def test_late_receipt_supersedes_review_before_dispatch(setup):
    owner, _, _ = setup
    operation = create(setup)
    claim = services.claim_dispatch(operation.pk)
    services.complete_attempt(operation.pk, claim.token, unknown())
    request = decision(operation, owner)
    operation = services.record_evidence(operation.pk, accepted(), source="webhook")
    assert operation.state == "accepted"
    assert services.claim_dispatch(operation.pk) is None
    assert operation.attempt_count == 1
    assert HumanDecision.objects.get(request=request).result == "superseded"


def test_late_receipt_invalidates_prepared_retry_and_final_guard(setup):
    owner, _, _ = setup
    operation = create(setup)
    claim = services.claim_dispatch(operation.pk)
    services.complete_attempt(operation.pk, claim.token, rejected())
    decision(operation, owner)
    reconciled(operation, rejected())
    services.prepare_authorized_retry(operation.pk)
    retry = services.claim_dispatch(operation.pk)
    assert begin_reviewed_dispatch(retry)
    services.record_evidence(operation.pk, accepted(), source="webhook")
    operation.refresh_from_db()
    assert operation.state == "accepted" and operation.lease_token is None
    assert not begin_reviewed_dispatch(retry)
    with pytest.raises(services.StaleLease):
        services.complete_attempt(operation.pk, retry.token, accepted(reference="different"))


def test_positive_acceptance_cannot_be_downgraded_by_late_missing_log(setup):
    operation = create(setup)
    services.record_evidence(operation.pk, accepted())
    operation = services.record_evidence(operation.pk, unknown())
    assert operation.state == "accepted"
    assert operation.provider_reference == "provider-receipt-1"
    assert operation.evidence.count() == 2


def test_event_replay_deduplicates_across_delivery_channels(setup):
    operation = create(setup)
    event = accepted(event_id="same-event-1")
    services.record_evidence(operation.pk, event, source="provider")
    services.record_evidence(operation.pk, event, source="webhook")
    assert operation.evidence.count() == 1
    with pytest.raises(services.IntentConflict):
        services.record_evidence(
            operation.pk, accepted(event_id="same-event-1", reference="different")
        )


def test_evidence_and_human_decisions_are_append_only(setup):
    owner, _, _ = setup
    operation = create(setup)
    row = decision(operation, owner, "hold")
    services.record_evidence(operation.pk, accepted())
    evidence = operation.evidence.get()
    for obj in [row, evidence]:
        with pytest.raises(ValueError, match="append-only"):
            obj.save()
        with pytest.raises(ValueError, match="append-only"):
            obj.delete()
        with pytest.raises(ValueError, match="append-only"):
            type(obj).objects.filter(pk=obj.pk).delete()
        with pytest.raises(ValueError, match="append-only"):
            type(obj).objects.filter(pk=obj.pk).update(
                **(
                    {"result": "changed"}
                    if isinstance(obj, HumanDecision)
                    else {"source": "changed"}
                )
            )


def test_stale_review_is_audited_and_cannot_queue_again(setup):
    owner, _, _ = setup
    operation = create(setup)
    services.queue_decision(
        operation_id=operation.pk,
        reviewer_id=owner.pk,
        decision="hold",
        reason="hold",
        expected_state_version=0,
    )
    with pytest.raises(services.StateConflict) as error:
        services.queue_decision(
            operation_id=operation.pk,
            reviewer_id=owner.pk,
            decision="retry",
            reason="duplicate click",
            expected_state_version=0,
        )
    assert HumanDecision.objects.get(pk=error.value.decision_id).result == "stale"
    assert not HumanDecision.objects.filter(result="queued").exists()


def test_review_permission_is_not_implied_by_ownership(setup):
    owner, _, _ = setup
    operation = create(setup)
    owner.user_permissions.clear()
    with pytest.raises(services.PermissionDenied):
        decision(operation, owner)
    assert not operation.decisions.exists()


def test_idempotent_unknown_retry_is_bounded_by_original_window(setup, settings):
    owner, _, _ = setup
    settings.SIDE_EFFECTS_DEMO_IDEMPOTENCY_WINDOW_SECONDS = 60
    operation = create(
        setup,
        policy="provider_idempotent",
        supports_idempotent_dispatch=True,
        idempotency_window_seconds=60,
    )
    first = services.claim_dispatch(operation.pk)
    services.complete_attempt(operation.pk, first.token, unknown())
    decision(operation, owner)
    reconciled(operation, unknown())
    operation = services.prepare_authorized_retry(operation.pk)
    assert operation.retry_ready
    ExternalOperation.objects.filter(pk=operation.pk).update(
        idempotency_expires_at=timezone.now() + timedelta(seconds=5)
    )
    assert services.claim_dispatch(operation.pk) is None
    operation.refresh_from_db()
    assert operation.state == "review_required"
    assert operation.attempt_count == 1


def test_reconciliation_budget_stops_automatic_polling(setup, settings):
    settings.SIDE_EFFECTS_MAX_RECONCILIATIONS = 1
    operation = create(setup)
    claim = services.claim_dispatch(operation.pk)
    services.complete_attempt(operation.pk, claim.token, unknown())
    operation = reconciled(operation, unknown())
    assert operation.reconciliation_count == 1
    assert operation.next_reconcile_at is None
    assert services.claim_reconciliation(operation.pk) is None


def _parallel(count, callback):
    if connection.vendor != "postgresql":
        pytest.skip("Concurrent row locking requires PostgreSQL")
    barrier = Barrier(count)

    def run():
        close_old_connections()
        try:
            barrier.wait(timeout=10)
            return callback()
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=count) as pool:
        return list(pool.map(lambda _: run(), range(count)))


def test_duplicate_intent_concurrency_creates_one_row(setup):
    identities = _parallel(2, lambda: create(setup).pk)
    assert len(set(identities)) == 1
    assert ExternalOperation.objects.count() == 1


def test_two_workers_cannot_claim_same_operation(setup):
    operation = create(setup)
    claims = _parallel(2, lambda: services.claim_dispatch(operation.pk))
    assert sum(claim is not None for claim in claims) == 1
    assert operation.attempts.count() == 1


def test_double_click_and_two_reviewers_queue_one_authorization(setup):
    owner, _, _ = setup
    operation = create(setup)

    def queue():
        try:
            return services.queue_decision(
                operation_id=operation.pk,
                reviewer_id=owner.pk,
                decision="retry",
                reason="concurrent review",
                expected_state_version=0,
            ).result
        except services.StateConflict:
            return "stale"

    results = _parallel(2, queue)
    assert sorted(results) == ["queued", "stale"]
    assert operation.decisions.filter(result="queued").count() == 1


def test_intent_creation_and_dispatch_preserve_workflow_state(setup):
    run = setup[1]
    original = {
        "checkpoint": run.checkpoint,
        "snapshot": run.workflow_snapshot,
        "status": run.status,
    }
    operation = create(setup)
    services.claim_dispatch(operation.pk)
    run.refresh_from_db()
    assert {
        "checkpoint": run.checkpoint,
        "snapshot": run.workflow_snapshot,
        "status": run.status,
    } == original
    assert not run.commands.exists()


def test_no_payload_or_recipient_in_audit_evidence(setup):
    operation = create(setup)
    services.record_evidence(operation.pk, accepted())
    evidence = ProviderEvidence.objects.get(operation=operation)
    assert evidence.evidence_hash
    assert not hasattr(evidence, "payload")
    assert "demo-recipient-abc" not in str(
        {key: value for key, value in evidence.__dict__.items() if key != "_state"}
    )


def test_existing_audit_uuid_cannot_be_overwritten_by_fresh_instance(setup):
    operation = create(setup)
    services.record_evidence(operation.pk, accepted())
    row = operation.evidence.get()
    copied = ProviderEvidence(
        **{key: value for key, value in row.__dict__.items() if key != "_state"}
    )
    copied.source = "webhook"
    with pytest.raises(ValueError, match="append-only"):
        copied.save()
    row.refresh_from_db()
    assert row.source == "provider"
    with pytest.raises(ValueError, match="append-only"):
        ProviderEvidence.objects.bulk_create(
            [copied], update_conflicts=True, update_fields=["source"], unique_fields=["id"]
        )


def test_existing_operation_uuid_cannot_be_overwritten_by_fresh_instance(setup):
    operation = create(setup)
    copied = ExternalOperation(
        **{key: value for key, value in operation.__dict__.items() if key != "_state"}
    )
    copied.payload_hash = "f" * 64
    with pytest.raises(IntegrityError), transaction.atomic():
        copied.save()
    operation.refresh_from_db()
    assert operation.payload_hash != "f" * 64
    with pytest.raises(ValueError, match="immutable"):
        ExternalOperation.objects.bulk_create(
            [copied], update_conflicts=True, update_fields=["payload_hash"], unique_fields=["id"]
        )


def test_provider_event_namespace_includes_frozen_binding(setup, settings):
    operation = create(setup)
    services.record_evidence(operation.pk, accepted(event_id="provider-event-1"))
    owner, run, args = setup
    other_run = WorkflowRun.objects.create(
        workflow=run.workflow, billing_owner=owner, workflow_snapshot=run.workflow_snapshot
    )
    settings.SIDE_EFFECTS_DEMO_PROVIDER_URL = "http://127.0.0.1:9912"
    second = services.create_operation(
        **(args | {"run_id": other_run.id, "intent_key": f"{other_run.id}:email:tool"})
    )
    services.record_evidence(second.pk, accepted(event_id="provider-event-1"))
    assert operation.evidence.count() == second.evidence.count() == 1
    assert operation.provider_binding_hash != second.provider_binding_hash


def test_payload_validation_error_does_not_echo_rejected_pii(setup):
    secret = "private-person@example.test"
    with pytest.raises(services.SideEffectError) as error:
        create(setup, payload=setup[2]["payload"] | {"email": secret})
    assert secret not in str(error.value)
    assert "payload" in str(error.value)
    assert not ExternalOperation.objects.exists()


@pytest.mark.parametrize("finding", [unknown(), rejected()])
def test_async_nonpositive_evidence_does_not_revoke_active_dispatch(setup, finding):
    operation = create(setup)
    claim = services.claim_dispatch(operation.pk)
    services.record_evidence(operation.pk, finding, source="webhook")
    operation.refresh_from_db()
    assert operation.state == "dispatching"
    assert operation.lease_token == claim.token
    assert services.is_dispatch_current(operation.pk, claim.token)


def test_late_negative_observation_cannot_reuse_prior_reconciliation_timestamp(setup):
    owner, _, _ = setup
    operation = create(setup)
    claim = services.claim_dispatch(operation.pk)
    services.complete_attempt(operation.pk, claim.token, unknown())
    decision(operation, owner)
    reconciled(operation, unknown())
    services.record_evidence(operation.pk, rejected(), source="webhook")
    operation = services.prepare_authorized_retry(operation.pk)
    assert operation.state == "review_required" and not operation.retry_ready
    assert services.claim_dispatch(operation.pk) is None
    assert operation.attempt_count == 1


def test_reviewer_with_permission_cannot_review_another_owner_operation(setup):
    operation = create(setup)
    reviewer = get_user_model().objects.create_user(username="foreign-reviewer-" + uuid.uuid4().hex)
    reviewer.user_permissions.add(Permission.objects.get(codename="review_externaloperation"))
    with pytest.raises(services.PermissionDenied):
        decision(operation, reviewer)
    assert not operation.decisions.exists()


def test_permission_revocation_invalidates_queued_retry(setup):
    owner, _, _ = setup
    operation = create(setup)
    first = services.claim_dispatch(operation.pk)
    services.complete_attempt(operation.pk, first.token, rejected())
    request = decision(operation, owner)
    reconciled(operation, rejected())
    owner.user_permissions.clear()
    operation = services.prepare_authorized_retry(operation.pk)
    assert not operation.retry_ready and operation.state == "review_required"
    assert HumanDecision.objects.get(request=request).result == "denied"
    assert services.claim_dispatch(operation.pk) is None


@pytest.mark.parametrize("revocation", ["permission", "inactive", "ownership"])
def test_review_authorization_is_rechecked_after_retry_claim(setup, revocation):
    owner, run, _ = setup
    operation = create(setup)
    first = services.claim_dispatch(operation.pk)
    services.complete_attempt(operation.pk, first.token, rejected())
    decision(operation, owner)
    reconciled(operation, rejected())
    services.prepare_authorized_retry(operation.pk)
    retry = services.claim_dispatch(operation.pk)
    assert retry is not None
    if revocation == "permission":
        owner.user_permissions.clear()
    elif revocation == "inactive":
        get_user_model().objects.filter(pk=owner.pk).update(is_active=False)
    else:
        other = get_user_model().objects.create_user(
            username="new-workflow-owner-" + uuid.uuid4().hex
        )
        Workflow.objects.filter(pk=run.workflow_id).update(owner=other)
    assert not begin_reviewed_dispatch(retry)
    operation.refresh_from_db()
    assert operation.state == "review_required"
    assert operation.attempts.get(pk=retry.attempt_id).transport_outcome == "not_sent"
    assert operation.decisions.filter(result="denied").exists()


def test_idempotency_window_rechecked_immediately_before_network_guard(setup, settings):
    owner, _, _ = setup
    settings.SIDE_EFFECTS_DEMO_IDEMPOTENCY_WINDOW_SECONDS = 60
    operation = create(
        setup,
        policy="provider_idempotent",
        supports_idempotent_dispatch=True,
        idempotency_window_seconds=60,
    )
    first = services.claim_dispatch(operation.pk)
    services.complete_attempt(operation.pk, first.token, unknown())
    decision(operation, owner)
    reconciled(operation, unknown())
    services.prepare_authorized_retry(operation.pk)
    retry = services.claim_dispatch(operation.pk)
    assert retry is not None
    ExternalOperation.objects.filter(pk=operation.pk).update(
        idempotency_expires_at=timezone.now() + timedelta(seconds=5)
    )
    assert not begin_reviewed_dispatch(retry)
    assert operation.attempts.get(pk=retry.attempt_id).error_kind == "idempotency_window_expired"
    operation.refresh_from_db()
    assert operation.state == "review_required"


@pytest.mark.parametrize("status", ["cancelled", "failed", "completed"])
def test_terminal_runs_allow_existing_intent_replay_but_no_new_intent(setup, status):
    run = setup[1]
    WorkflowRun.objects.filter(pk=run.pk).update(status=status)
    with pytest.raises(services.PermissionDenied):
        create(setup)
    WorkflowRun.objects.filter(pk=run.pk).update(status="pending")
    operation = create(setup)
    WorkflowRun.objects.filter(pk=run.pk).update(status=status)
    assert create(setup).pk == operation.pk


def test_initial_dispatch_checks_owner_still_active_before_claim(setup):
    owner, _, _ = setup
    operation = create(setup)
    get_user_model().objects.filter(pk=owner.pk).update(is_active=False)
    assert services.claim_dispatch(operation.pk) is None
    operation.refresh_from_db()
    assert operation.state == "held" and operation.attempt_count == 0


def test_suspension_fences_unstarted_effects_and_preserves_reconciliation(setup):
    from src.accounts.revocation import suspend_account

    owner, run, _ = setup
    sent = create(setup)
    claim = services.claim_dispatch(sent.pk)
    services.complete_attempt(sent.pk, claim.token, unknown())
    new_run = WorkflowRun.objects.create(
        workflow=run.workflow, billing_owner=owner, workflow_snapshot=run.workflow_snapshot
    )
    pending = create(setup, run_id=new_run.pk, intent_key=f"{new_run.pk}:email:tool")
    suspend_account(owner.pk)
    assert services.claim_reconciliation(sent.pk) is not None
    get_user_model().objects.filter(pk=owner.pk).update(is_active=True)
    assert services.claim_dispatch(pending.pk) is None
    pending.refresh_from_db()
    assert pending.state == "held" and pending.attempt_count == 0
    assert pending.access_hold_reason == "account_access_revoked"


def test_initial_dispatch_checks_ownership_again_at_final_guard(setup):
    _, run, _ = setup
    operation = create(setup)
    claim = services.claim_dispatch(operation.pk)
    other = get_user_model().objects.create_user(username="changed-owner-" + uuid.uuid4().hex)
    Workflow.objects.filter(pk=run.workflow_id).update(owner=other)
    assert not services.is_dispatch_current(operation.pk, claim.token)
    operation.refresh_from_db()
    assert operation.state == "review_required"
    assert operation.attempts.get(pk=claim.attempt_id).error_kind == "intent_owner_changed"


def test_one_manual_reconciliation_request_has_bounded_crash_reclaims(setup, settings):
    owner, _, _ = setup
    settings.SIDE_EFFECTS_MAX_RECONCILIATIONS = 2
    operation = create(setup)
    send = services.claim_dispatch(operation.pk)
    services.complete_attempt(operation.pk, send.token, unknown())
    request = decision(operation, owner, "reconcile")
    assert request.reconciliation_count_at_request == 0
    for _ in range(2):
        claim = services.claim_reconciliation(operation.pk)
        assert claim is not None
        expire(operation)
    assert services.claim_reconciliation(operation.pk) is None
    operation.refresh_from_db()
    assert operation.state == "review_required"
    assert operation.reconciliation_count == 2
    assert operation.pending_decision_id is None
    assert HumanDecision.objects.get(request=request).result == "denied"
    assert operation.attempt_count == 1


def test_new_manual_review_rearms_only_a_fresh_bounded_budget(setup, settings):
    owner, _, _ = setup
    settings.SIDE_EFFECTS_MAX_RECONCILIATIONS = 1
    operation = create(setup)
    send = services.claim_dispatch(operation.pk)
    services.complete_attempt(operation.pk, send.token, unknown())
    reconciled(operation, unknown())
    assert services.claim_reconciliation(operation.pk) is None
    request = decision(operation, owner, "reconcile")
    assert request.reconciliation_count_at_request == 1
    claim = services.claim_reconciliation(operation.pk)
    assert claim is not None
    expire(operation)
    assert services.claim_reconciliation(operation.pk) is None
    operation.refresh_from_db()
    assert operation.reconciliation_count == 2
    assert HumanDecision.objects.get(request=request).result == "denied"
    third_request = decision(operation, owner, "reconcile")
    assert third_request.reconciliation_count_at_request == 2
    assert services.claim_reconciliation(operation.pk) is not None
