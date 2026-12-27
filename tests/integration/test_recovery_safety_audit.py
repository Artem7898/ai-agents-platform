"""Regression proofs for audited retry gates and honest transition history."""

import json
import uuid
from datetime import timedelta

import httpx
import pytest
from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from src.runs.models import WorkflowRun
from src.side_effects import services, worker
from src.side_effects.models import (
    ExternalAttempt,
    ExternalOperation,
    OperationTransition,
    TransitionReason,
)
from src.side_effects.providers.base import Finding, ReconciliationFinding
from src.side_effects.providers.fake_email import FakeEmailProvider
from src.workflows.models import Workflow
from tests.integration.test_side_effect_services import begin_reviewed_dispatch

pytestmark = pytest.mark.django_db(transaction=True)
TOOL_ID = str(
    uuid.uuid5(uuid.UUID("9f2b24fe-fbe1-4ef9-8d8a-196eb378a659"), "record_demo_email_intent")
)


@pytest.fixture
def operations(settings):
    settings.SIDE_EFFECTS_ENABLED = True
    settings.SIDE_EFFECTS_DEMO_PROVIDER_URL = "http://127.0.0.1:9911"
    settings.SIDE_EFFECTS_DEMO_PROVIDER_TOKEN = "isolated-synthetic-audit-token"
    settings.SIDE_EFFECTS_DEMO_IDEMPOTENCY_WINDOW_SECONDS = 0
    settings.SIDE_EFFECTS_LEASE_SECONDS = 30
    settings.SIDE_EFFECTS_RECONCILE_BACKOFF_SECONDS = 0
    owner = get_user_model().objects.create_user(username="safety-audit-" + uuid.uuid4().hex)
    owner.user_permissions.add(Permission.objects.get(codename="review_externaloperation"))
    workflow = Workflow.objects.create(
        owner=owner,
        name="Synthetic audit",
        edges=[],
        nodes=[{"id": "notify", "kind": "tool_exec", "tool_id": TOOL_ID}],
    )

    def create():
        run = WorkflowRun.objects.create(
            workflow=workflow,
            billing_owner=owner,
            workflow_snapshot=workflow.to_spec().model_dump(mode="json"),
        )
        return services.create_operation(
            owner_id=owner.pk,
            run_id=run.pk,
            node_id="notify",
            intent_key=f"{run.pk}:notify:tool",
            provider="fake_email",
            payload={"recipient_ref": "demo-recipient-audit", "correlation_id": "audit"},
        )

    return owner, create


def finding(kind):
    return ReconciliationFinding(
        finding=kind,
        provider_reference="audit-receipt" if kind == Finding.ACCEPTED else None,
        authoritative=kind != Finding.UNKNOWN,
        completeness_scope="intent" if kind == Finding.NOT_ACCEPTED_PROVEN else "none",
        event_type={
            Finding.ACCEPTED: "accepted",
            Finding.UNKNOWN: "unknown",
            Finding.NOT_ACCEPTED_PROVEN: "not_accepted",
        }[kind],
    )


def retry_claim(operation, owner):
    first = services.claim_dispatch(operation.pk)
    services.complete_attempt(operation.pk, first.token, finding(Finding.NOT_ACCEPTED_PROVEN))
    operation.refresh_from_db()
    request = services.queue_decision(
        operation_id=operation.pk,
        reviewer_id=owner.pk,
        decision="retry",
        reason="Check exact synthetic intent",
        expected_state_version=operation.state_version,
    )
    reconciliation = services.claim_reconciliation(operation.pk)
    services.apply_reconciliation(
        operation.pk, reconciliation.token, finding(Finding.NOT_ACCEPTED_PROVEN)
    )
    services.prepare_authorized_retry(operation.pk)
    return services.claim_dispatch(operation.pk), request


@pytest.mark.parametrize("late_kind", [Finding.UNKNOWN, Finding.NOT_ACCEPTED_PROVEN])
def test_evidence_invalidated_after_retry_claim_stops_the_final_send(operations, late_kind):
    owner, create = operations
    operation = create()
    retry, request = retry_claim(operation, owner)
    services.record_evidence(operation.pk, finding(late_kind), source="webhook")
    operation.refresh_from_db()
    assert operation.last_reconciled_at is None
    assert not begin_reviewed_dispatch(retry)
    operation.refresh_from_db()
    assert operation.state == "review_required"
    attempt = operation.attempts.get(pk=retry.attempt_id)
    assert attempt.transport_outcome == "not_sent"
    assert attempt.error_kind == "provider_evidence_changed"
    event = operation.transitions.last()
    assert event.reason_code == "dispatch_guard_denied"
    assert event.decision_id == request.pk


def test_invalidated_retry_does_not_reach_the_provider_transport(operations):
    owner, create = operations
    operation = create()
    retry, _ = retry_claim(operation, owner)
    services.record_evidence(operation.pk, finding(Finding.UNKNOWN), source="webhook")
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(500)

    provider = FakeEmailProvider(
        "http://127.0.0.1:9911",
        "isolated-synthetic-audit-token",
        transport=httpx.MockTransport(respond),
    )
    async_to_sync(worker._dispatch)(retry, provider)
    assert requests == []
    operation.refresh_from_db()
    assert operation.state == "review_required"


def test_automatic_budget_exhaustion_after_crash_does_not_starve_new_intents(
    operations, settings, monkeypatch
):
    _, create = operations
    settings.SIDE_EFFECTS_MAX_RECONCILIATIONS = 1
    exhausted = create()
    first = services.claim_dispatch(exhausted.pk)
    services.complete_attempt(exhausted.pk, first.token, finding(Finding.UNKNOWN))
    assert services.claim_reconciliation(exhausted.pk) is not None
    # Domain-level fault injection; actual SIGKILL/lease waiting has its own
    # independent-provider subprocess suite.
    ExternalOperation.objects.filter(pk=exhausted.pk).update(
        lease_expires_at=timezone.now() - timedelta(seconds=1)
    )
    assert services.claim_reconciliation(exhausted.pk) is None
    exhausted.refresh_from_db()
    assert exhausted.state == "review_required"
    assert exhausted.next_reconcile_at is None
    assert exhausted.transitions.last().reason_code == "reconciliation_budget_exhausted"
    ready = create()
    assert async_to_sync(worker._due_operations)(1, None) == [ready.pk]
    requests = []

    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        return httpx.Response(
            200,
            json={
                "finding": "accepted",
                "intent_key": body["intent_key"],
                "payload_hash": body["payload_hash"],
                "provider_reference": "new-intent-receipt",
                "event_id": "new-intent-event",
                "authoritative": True,
                "completeness_scope": "intent",
                "event_type": "accepted",
            },
        )

    provider = FakeEmailProvider(
        "http://127.0.0.1:9911",
        "isolated-synthetic-audit-token",
        transport=httpx.MockTransport(respond),
    )
    monkeypatch.setattr(worker, "configured_provider", lambda: provider)
    assert async_to_sync(worker.process_batch)(batch_size=1) == 1
    ready.refresh_from_db()
    assert ready.state == "accepted"
    assert [body["intent_key"] for body in requests] == [ready.intent_key]


def test_every_state_version_has_one_ordered_transition_without_payload(operations):
    owner, create = operations
    operation = create()
    retry, approval = retry_claim(operation, owner)
    assert begin_reviewed_dispatch(retry)
    services.complete_attempt(operation.pk, retry.token, finding(Finding.ACCEPTED))
    operation.refresh_from_db()
    history = list(operation.transitions.all())
    assert [row.state_version for row in history] == list(range(operation.state_version + 1))
    assert history[0].from_state is None
    assert history[0].reason_code == "intent_recorded"
    authorization = history[-2]
    assert authorization.reason_code == "dispatch_authorized"
    assert authorization.from_state == "claimed" and authorization.to_state == "dispatching"
    assert authorization.decision_id == approval.pk and authorization.attempt_id == retry.attempt_id
    assert history[-1].to_state == "accepted"
    assert history[-1].evidence_id is not None
    assert operation.evidence.filter(pk=history[-1].evidence_id).exists()
    assert all(a.to_state == b.from_state for a, b in zip(history, history[1:]))
    assert all(row.payload_hash == operation.payload_hash for row in history)
    assert all(row.provider_binding_hash == operation.provider_binding_hash for row in history)
    assert all(row.reason_code in TransitionReason.values for row in history)
    assert "payload" not in {field.name for field in OperationTransition._meta.fields}
    assert "reason" not in {field.name for field in OperationTransition._meta.fields}


def test_transition_failure_rolls_back_state_and_dispatch_attempt(operations, monkeypatch):
    _, create = operations
    operation = create()

    def fail(**kwargs):
        raise RuntimeError("synthetic journal storage failure")

    monkeypatch.setattr(OperationTransition.objects, "create", fail)
    with pytest.raises(RuntimeError, match="synthetic journal"):
        services.claim_dispatch(operation.pk)
    operation.refresh_from_db()
    assert operation.state == "intent_recorded" and operation.state_version == 0
    assert operation.attempt_count == 0
    assert not ExternalAttempt.objects.exists()
    assert operation.transitions.count() == 1


def test_initial_transition_failure_rolls_back_the_intent(operations, monkeypatch):
    _, create = operations

    def fail(**kwargs):
        raise RuntimeError("synthetic journal storage failure")

    monkeypatch.setattr(OperationTransition.objects, "create", fail)
    with pytest.raises(RuntimeError, match="synthetic journal"):
        create()
    assert not ExternalOperation.objects.exists()
    assert not OperationTransition.objects.exists()


def test_transition_history_is_append_only_and_unique_per_version(operations):
    _, create = operations
    operation = create()
    row = operation.transitions.get()
    with pytest.raises(ValueError, match="append-only"):
        OperationTransition.objects.filter(pk=row.pk).update(to_state="accepted")
    with pytest.raises(ValueError, match="append-only"):
        row.delete()
    copy = OperationTransition.objects.get(pk=row.pk)
    copy._state.adding = True
    with pytest.raises(ValueError, match="append-only"):
        copy.save()
    with pytest.raises(IntegrityError), transaction.atomic():
        OperationTransition.objects.create(
            operation=operation,
            state_version=0,
            to_state="accepted",
            reason_code="provider_evidence_observed",
            payload_hash=operation.payload_hash,
            provider_binding_hash=operation.provider_binding_hash,
        )
    assert operation.transitions.count() == 1


def test_stale_local_state_cannot_overwrite_a_new_version_or_history(operations):
    _, create = operations
    operation = create()
    stale = ExternalOperation.objects.get(pk=operation.pk)
    assert services.claim_dispatch(operation.pk) is not None
    stale.state = "held"
    with pytest.raises(services.StateConflict):
        services._save(stale, reason_code=TransitionReason.REVIEW_HOLD)
    operation.refresh_from_db()
    assert operation.state == "dispatching" and operation.state_version == 1
    assert operation.transitions.count() == 2


@pytest.mark.parametrize("version", [0, 7])
def test_migration_imports_one_honest_baseline_without_inventing_earlier_history(
    operations, version
):
    _, create = operations
    operation = create()
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        executor = MigrationExecutor(connection)
        executor.migrate([("side_effects", "0001_initial")])
        old_apps = executor.loader.project_state([("side_effects", "0001_initial")]).apps
        OldOperation = old_apps.get_model("side_effects", "ExternalOperation")
        OldOperation.objects.filter(pk=operation.pk).update(
            state_version=version, state="outcome_unknown", provider_reference="legacy-receipt"
        )
        observed_before = timezone.now()
        MigrationExecutor(connection).migrate(leaves)
        baseline = OperationTransition.objects.get(operation_id=operation.pk)
        assert baseline.state_version == version
        assert baseline.from_state is None and baseline.to_state == "outcome_unknown"
        assert baseline.reason_code == "baseline_imported"
        assert baseline.provider_reference == "legacy-receipt"
        assert baseline.created_at >= observed_before
        operation.refresh_from_db()
        assert operation.state_version == version and operation.state == "outcome_unknown"
    finally:
        MigrationExecutor(connection).migrate(leaves)
