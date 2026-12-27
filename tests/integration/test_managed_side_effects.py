"""Separate effect workers recheck live workspace authority before a new send."""

import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from types import SimpleNamespace

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.db import connection, connections, transaction
from django.test import Client
from django.utils import timezone
from rest_framework.test import APIClient

from src.billing.models import (
    BillingAccount,
    BillingPeriod,
    Invoice,
    PaymentReceipt,
    PlanVersion,
    Subscription,
)
from src.runs.models import OutboxMessage, WorkflowRun
from src.saas.models import Membership, SaasCommandAuthorization, SaasRunScope, Workspace
from src.side_effects import services
from src.side_effects.api import review_options
from src.side_effects.models import ExternalOperation, ExternalOperationAuthority
from src.side_effects.providers.base import Finding, ReconciliationFinding
from src.trials.models import TrialGrant
from src.workflows.models import Workflow
from tests.integration.test_side_effect_services import begin_reviewed_dispatch

pytestmark = pytest.mark.django_db(transaction=True)
API = "/api/v1/external-operations/"
TOOL_ID = str(
    uuid.uuid5(uuid.UUID("9f2b24fe-fbe1-4ef9-8d8a-196eb378a659"), "record_demo_email_intent")
)


@pytest.fixture
def case(settings):
    settings.DEBUG = True
    settings.LOCAL_SAAS_ENABLED = True
    settings.BILLING_ENABLED = False
    settings.BILLING_MODE = "test"
    settings.SIDE_EFFECTS_ENABLED = True
    settings.SIDE_EFFECTS_DEMO_PROVIDER_URL = "http://127.0.0.1:19991"
    settings.SIDE_EFFECTS_DEMO_IDEMPOTENCY_WINDOW_SECONDS = 0
    settings.SIDE_EFFECTS_RECONCILE_BACKOFF_SECONDS = 0
    settings.SIDE_EFFECTS_LEASE_SECONDS = 30
    now = timezone.now()
    owner = get_user_model().objects.create_user(username="managed-effect-" + uuid.uuid4().hex)
    owner.user_permissions.add(Permission.objects.get(codename="review_externaloperation"))
    actor = get_user_model().objects.create_user(username="effect-actor-" + uuid.uuid4().hex)
    workspace = Workspace.objects.create(
        owner=owner, name="Managed effects", enrollment_mode="managed", enrolled_at=now
    )
    Membership.objects.create(workspace=workspace, user=owner, role="owner")
    member = Membership.objects.create(workspace=workspace, user=actor, role="admin")
    grant = TrialGrant.objects.create(
        workspace=workspace,
        started_by=owner,
        starts_at=now - timedelta(minutes=1),
        ends_at=now - timedelta(minutes=1) + timedelta(days=14),
    )
    payload = {
        "recipient_ref": "demo-recipient-managed",
        "template_id": "demo_notification_v1",
        "correlation_id": "managed",
    }
    workflow = Workflow.objects.create(
        owner=owner,
        name="Managed notification",
        nodes=[
            {
                "id": "notify",
                "kind": "tool_exec",
                "tool_id": TOOL_ID,
                "config": {"arguments": payload},
            }
        ],
        edges=[],
    )
    token = uuid.uuid4()
    run = WorkflowRun.objects.create(
        workflow=workflow,
        billing_owner=owner,
        status="running",
        workflow_snapshot=workflow.to_spec().model_dump(mode="json"),
        execution_token=token,
        lease_expires_at=grant.ends_at + timedelta(hours=1),
    )
    SaasRunScope.objects.create(run=run, workspace=workspace, owner=owner)
    command = OutboxMessage.objects.create(
        run=run,
        topic="run_workflow",
        payload={"run_id": str(run.pk)},
        status="processing",
        execution_token=token,
        lease_expires_at=run.lease_expires_at,
    )
    SaasCommandAuthorization.objects.create(
        command=command, workspace=workspace, actor=actor, action="runs_execute"
    )
    kwargs = dict(
        owner_id=owner.pk,
        run_id=run.pk,
        node_id="notify",
        intent_key=f"{run.pk}:notify:tool",
        provider="fake_email",
        payload=payload,
    )
    operation = services.create_operation(**kwargs)
    return SimpleNamespace(
        owner=owner,
        actor=actor,
        member=member,
        workspace=workspace,
        grant=grant,
        run=run,
        command=command,
        operation=operation,
        kwargs=kwargs,
        payload=payload,
    )


def accepted():
    return ReconciliationFinding(
        Finding.ACCEPTED,
        authoritative=True,
        provider_reference="local-accepted",
        event_type="accepted",
    )


def rejected():
    return ReconciliationFinding(
        Finding.NOT_ACCEPTED_PROVEN,
        authoritative=True,
        completeness_scope="intent",
        event_type="not_accepted",
    )


def request_review(case, action="retry"):
    case.operation.refresh_from_db()
    return services.queue_decision(
        operation_id=case.operation.pk,
        reviewer_id=case.owner.pk,
        decision=action,
        reason="Independent local contract review",
        expected_state_version=case.operation.state_version,
    )


def paid_access(case):
    now = timezone.now()
    plan = PlanVersion.objects.create(
        code="effects-paid",
        version=uuid.uuid4().hex,
        name="Local evidence",
        price_minor=100,
        currency="USD",
        included_tokens=100000,
        included_requests=1000,
        overage_per_million_tokens_minor=0,
        overage_per_request_minor=0,
    )
    account = BillingAccount.objects.create(owner=case.owner, mode="test")
    subscription = Subscription.objects.create(
        account=account, plan=plan, status="active", anchor_day=now.day
    )
    period = BillingPeriod.objects.create(
        subscription=subscription,
        plan=plan,
        starts_at=now - timedelta(minutes=1),
        ends_at=now + timedelta(days=30),
        paid_at=now,
    )
    invoice = Invoice.objects.create(
        period=period,
        kind="base",
        status="paid",
        amount_minor=100,
        currency="USD",
        settlement_kind="payment",
        paid_at=now,
    )
    PaymentReceipt.objects.create(
        invoice=invoice,
        provider="local-contract",
        merchant_account="local-contract",
        mode="test",
        external_payment_id=uuid.uuid4().hex,
        amount_minor=100,
        currency="USD",
        evidence_ref="local-only",
        recorded_by=case.owner,
    )


def restore_retry(case):
    assert request_review(case).result == "queued"
    lookup = services.claim_reconciliation(case.operation.pk)
    assert lookup is not None
    services.apply_reconciliation(case.operation.pk, lookup.token, rejected())
    services.prepare_authorized_retry(case.operation.pk)
    claim = services.claim_dispatch(case.operation.pk)
    assert claim is not None
    return claim


def test_origin_authority_survives_workflow_completion_without_becoming_permanent_access(case):
    authority = ExternalOperationAuthority.objects.get(operation=case.operation)
    assert authority.command_id == case.command.pk
    WorkflowRun.objects.filter(pk=case.run.pk).update(
        status="completed", execution_token=None, lease_expires_at=None
    )
    claim = services.claim_dispatch(case.operation.pk)
    assert claim is not None and services.is_dispatch_current(case.operation.pk, claim.token)
    with pytest.raises(ValueError, match="append-only"):
        authority.save()


@pytest.mark.parametrize("boundary", ["suspend", "expired", "revoked", "flag_off"])
def test_queued_operation_is_held_before_attempt_when_access_changes(
    case, monkeypatch, settings, boundary
):
    if boundary == "suspend":
        case.workspace.active = False
        case.workspace.save(update_fields=["active"])
    elif boundary == "expired":
        monkeypatch.setattr(timezone, "now", lambda: case.grant.ends_at)
    elif boundary == "revoked":
        case.member.active = False
        case.member.save(update_fields=["active"])
    else:
        settings.LOCAL_SAAS_ENABLED = False
    assert services.claim_dispatch(case.operation.pk) is None
    case.operation.refresh_from_db()
    assert case.operation.state == "held" and case.operation.access_hold_reason
    assert case.operation.attempt_count == 0
    assert not case.operation.attempts.exists()
    assert case.operation.transitions.last().reason_code == "access_policy_held"


def test_final_guard_denial_preserves_budget_and_restored_paid_retry_keeps_same_intent(
    case, monkeypatch, settings
):
    settings.SIDE_EFFECTS_MAX_ATTEMPTS = 1
    clock = [case.grant.ends_at - timedelta(seconds=10)]
    monkeypatch.setattr(timezone, "now", lambda: clock[0])
    first = services.claim_dispatch(case.operation.pk)
    assert first is not None
    clock[0] = case.grant.ends_at
    assert not services.is_dispatch_current(case.operation.pk, first.token)
    case.operation.refresh_from_db()
    assert case.operation.state == "held"
    assert case.operation.access_hold_reason == "trial_expired"
    assert case.operation.attempts.get().transport_outcome == "not_sent"
    paid_access(case)
    retry = restore_retry(case)
    assert retry.intent_key == first.intent_key
    assert begin_reviewed_dispatch(retry)
    services.complete_attempt(case.operation.pk, retry.token, accepted())
    case.operation.refresh_from_db()
    assert case.operation.state == "accepted" and case.operation.attempt_count == 2
    assert ExternalOperation.objects.count() == 1


def test_already_sent_completion_and_reconciliation_remain_available_after_trial_expiry(
    case, monkeypatch
):
    clock = [case.grant.ends_at - timedelta(seconds=10)]
    monkeypatch.setattr(timezone, "now", lambda: clock[0])
    sent = services.claim_dispatch(case.operation.pk)
    assert sent is not None and services.is_dispatch_current(case.operation.pk, sent.token)
    clock[0] += timedelta(seconds=11)
    services.complete_attempt(
        case.operation.pk, sent.token, ReconciliationFinding(Finding.UNKNOWN, event_type="unknown")
    )
    assert request_review(case, "reconcile").result == "queued"
    lookup = services.claim_reconciliation(case.operation.pk)
    assert lookup is not None
    services.apply_reconciliation(case.operation.pk, lookup.token, accepted())
    case.operation.refresh_from_db()
    assert case.operation.state == "accepted" and case.operation.attempt_count == 1


def test_access_held_first_send_can_be_restored_through_owner_review_with_fresh_proof(case):
    case.workspace.active = False
    case.workspace.save(update_fields=["active"])
    assert services.claim_dispatch(case.operation.pk) is None
    case.workspace.active = True
    case.workspace.save(update_fields=["active"])
    assert request_review(case, "reconcile").result == "queued"
    lookup = services.claim_reconciliation(case.operation.pk)
    assert lookup is not None
    services.apply_reconciliation(case.operation.pk, lookup.token, rejected())
    case.operation.refresh_from_db()
    retry_option = next(row for row in review_options(case.operation) if row["value"] == "retry")
    assert retry_option["enabled"] and case.operation.attempt_count == 0
    claim = restore_retry(case)
    assert begin_reviewed_dispatch(claim)
    services.complete_attempt(case.operation.pk, claim.token, accepted())
    case.operation.refresh_from_db()
    assert case.operation.state == "accepted"
    assert case.operation.attempt_count == 1 and not case.operation.access_hold_reason


def test_missing_managed_origin_proof_never_becomes_legacy_send_authority(case):
    # Simulate an invalid newly managed row; an absent proof is not grandfathering.
    original = case.operation
    other = ExternalOperation.objects.create(
        owner=case.owner,
        run=case.run,
        node_id="notify",
        intent_key=f"{case.run.pk}:missing:tool",
        provider="fake_email",
        provider_binding_hash=original.provider_binding_hash,
        recipient_ref=original.recipient_ref,
        payload=original.payload,
        payload_hash=original.payload_hash,
    )
    assert services.claim_dispatch(other.pk) is None
    other.refresh_from_db()
    assert (
        other.state == "held"
        and other.access_hold_reason == "workspace_operation_authority_missing"
    )
    assert other.attempt_count == 0


def test_manual_managed_creation_is_rejected_without_fabricating_workflow_authority(case):
    api = APIClient()
    api.force_authenticate(case.owner)
    response = api.post(
        API,
        {"run_id": str(case.run.pk), "node_id": "notify", "payload": case.payload},
        format="json",
    )
    assert response.status_code == 403
    assert response.json()["code"] == "managed_intent_requires_workflow_execution"
    assert ExternalOperation.objects.count() == ExternalOperationAuthority.objects.count() == 1


def test_specialized_owner_review_rejects_another_selected_workspace(case):
    other_owner = get_user_model().objects.create_user(username="other-effect-owner")
    other = Workspace.objects.create(
        owner=other_owner, name="Other workspace", enrollment_mode="legacy"
    )
    Membership.objects.create(workspace=other, user=other_owner, role="owner")
    Membership.objects.create(workspace=other, user=case.owner, role="admin")
    api = APIClient()
    api.force_authenticate(case.owner)
    assert api.get(API, HTTP_X_WORKSPACE_ID=str(other.pk)).status_code == 403
    assert (
        api.get(API + str(case.operation.pk) + "/", HTTP_X_WORKSPACE_ID=str(other.pk)).status_code
        == 403
    )
    browser = Client()
    browser.force_login(case.owner)
    assert (
        browser.get("/console/side-effects/", HTTP_X_WORKSPACE_ID=str(other.pk)).status_code == 403
    )


def test_final_guard_uses_post_entitlement_clock_for_lease_boundary(case, monkeypatch):
    claim = services.claim_dispatch(case.operation.pk)
    assert claim is not None
    case.operation.refresh_from_db()
    clock = [timezone.now()]
    original = services._dispatch_access_denial

    def cross_boundary(*args):
        result = original(*args)
        clock[0] = case.operation.lease_expires_at
        return result

    monkeypatch.setattr(services, "_dispatch_access_denial", cross_boundary)
    monkeypatch.setattr(timezone, "now", lambda: clock[0])
    assert not services.is_dispatch_current(case.operation.pk, claim.token)


@pytest.mark.postgresql
def test_final_guard_rechecks_lease_after_waiting_for_billing_account_lock(case, monkeypatch):
    if connection.vendor != "postgresql":
        pytest.skip("Requires PostgreSQL row locks")
    account = BillingAccount.objects.create(owner=case.owner, mode="test")
    claim = services.claim_dispatch(case.operation.pk)
    assert claim is not None
    case.operation.refresh_from_db()
    observed = Event()
    clock = [timezone.now()]
    original = services._dispatch_access_denial

    def observe(*args):
        observed.set()
        return original(*args)

    monkeypatch.setattr(services, "_dispatch_access_denial", observe)
    monkeypatch.setattr(timezone, "now", lambda: clock[0])

    def worker():
        try:
            return services.is_dispatch_current(case.operation.pk, claim.token)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            BillingAccount.objects.select_for_update().get(pk=account.pk)
            pending = pool.submit(worker)
            assert observed.wait(10), "Worker must reach the entitlement lock"
            clock[0] = case.operation.lease_expires_at
        assert pending.result(timeout=10) is False
