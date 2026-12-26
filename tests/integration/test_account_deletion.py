"""Request-bound local erasure without destroying executable recovery evidence."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import StringIO
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

import pytest
from asgiref.sync import async_to_sync
from cryptography.fernet import Fernet
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, connections
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from rest_framework.authtoken.models import Token

from src.accounts.deletion import request_account_deletion
from src.accounts.models import AccountDeletionRequest, AccountToken, Identity, LocalNotification
from src.agents.models import Agent
from src.billing.models import BillingAccount
from src.core.models import ContentErasure
from src.runs.models import OutboxMessage, RunEvent, WorkflowRun
from src.runs.outbox import _claim
from src.runtimes.connection_secrets import connection_secret_alias, put_connection_secret
from src.runtimes.models import LLMRuntime, ProviderConnection
from src.saas.models import Workspace
from src.side_effects.models import ExternalOperation
from src.triage.models import TriageReceipt
from src.workflows.models import Workflow

pytestmark = pytest.mark.django_db(transaction=True)

PASSWORD = "fictional-erasure-fixture-only"
EMAIL = "erasure-fixture@example.test"


@pytest.fixture
def account():
    return get_user_model().objects.create_user(
        username="deletion-fixture",
        password=PASSWORD,
        email=EMAIL,
        first_name="Fixture",
        last_name="Customer",
    )


@pytest.fixture
def processor():
    user = get_user_model().objects.create_user(username="deletion-processor", is_staff=True)
    user.user_permissions.add(Permission.objects.get(codename="process_account_deletion"))
    return user


def report(deletion, *, processor=None, limit=100):
    output = StringIO()
    options = ["--request-id", str(deletion.pk), "--limit", str(limit)]
    if processor is not None:
        options += ["--apply", "--operator", processor.username]
    call_command("process_account_deletion", *options, stdout=output)
    return json.loads(output.getvalue())


def owner_workflow(account, name="Private workflow name"):
    return Workflow.objects.create(
        owner=account,
        name=name,
        nodes=[
            {
                "id": "start",
                "kind": "condition",
                "config": {"condition": {"path": "input.ok", "op": "exists"}},
            }
        ],
        edges=[],
    )


def owned_connection(account):
    identifier = uuid4()
    runtime = LLMRuntime.objects.create(
        owner=account,
        name="Private runtime name",
        secret_ref=connection_secret_alias(identifier),
        allowed_models=["gpt-4o-mini"],
        enabled=True,
    )
    return ProviderConnection.objects.create(
        pk=identifier,
        owner=account,
        runtime=runtime,
        provider_id="openai",
        name="Private connection",
        credential_hint="private-hint",
    )


def test_self_request_requires_session_csrf_and_reauthentication(account):
    client = Client(enforce_csrf_checks=True)
    url = reverse("account-deletion-request")
    body = {"confirm": True, "password": PASSWORD}
    token = Token.objects.create(user=account)
    assert client.post(url, body, content_type="application/json").status_code == 403
    client.force_login(account)
    client.get("/console/api/session/")
    csrf = {"X-CSRFToken": client.cookies["csrftoken"].value}
    assert client.post(url, body, content_type="application/json").status_code == 403
    denied = client.post(
        url, {**body, "password": "wrong"}, content_type="application/json", headers=csrf
    )
    assert denied.status_code == 403
    invalid = client.post(
        url, {**body, "account_id": 123}, content_type="application/json", headers=csrf
    )
    assert invalid.status_code == 400
    account.refresh_from_db()
    assert account.is_active
    result = client.post(url, body, content_type="application/json", headers=csrf)
    assert result.status_code == 202
    deletion = AccountDeletionRequest.objects.get(pk=result.json()["request_id"], account=account)
    # Two accepted requests from the same actor reuse a durable operation.
    assert request_account_deletion(account, PASSWORD).pk == deletion.pk
    assert AccountDeletionRequest.objects.filter(account=account).count() == 1
    assert not Token.objects.filter(pk=token.pk).exists()
    assert not get_user_model().objects.get(pk=account.pk).is_active
    assert client.get("/console/api/session/").json()["authenticated"] is False


def test_admin_reactivation_rejects_deletion_request(account, processor):
    request_account_deletion(account, PASSWORD)
    account.refresh_from_db()
    account.is_active = True
    user_admin = admin.site._registry[get_user_model()]
    with pytest.raises(PermissionDenied, match="Account deletion has been requested"):
        user_admin.save_model(
            SimpleNamespace(user=processor),
            account,
            SimpleNamespace(changed_data=["is_active"]),
            True,
        )
    account.refresh_from_db()
    assert not account.is_active


@pytest.mark.postgresql
def test_simultaneous_confirmations_keep_one_request(account):
    if connection.vendor != "postgresql":
        pytest.skip("Concurrent account changes require PostgreSQL row locks")
    ready = Barrier(2, timeout=10)

    def submit():
        try:
            ready.wait()
            return request_account_deletion(account, PASSWORD).pk
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.submit(submit), pool.submit(submit)
        assert first.result(timeout=20) == second.result(timeout=20)
    assert AccountDeletionRequest.objects.filter(account=account).count() == 1


def test_local_apply_erases_content_but_preserves_ledgers_and_other_accounts(
    account, processor, settings, tmp_path
):
    settings.DEBUG = True
    settings.LLM_CONNECTION_SECRET_BACKEND = "file"
    settings.LLM_CONNECTION_SECRET_DIRECTORY = tmp_path / "connection-secrets"
    settings.LLM_CONNECTION_ENCRYPTION_KEYS = [Fernet.generate_key().decode()]
    connection = owned_connection(account)
    async_to_sync(put_connection_secret)(connection.pk, "synthetic-file-store-key")
    secret_path = settings.LLM_CONNECTION_SECRET_DIRECTORY / f"{connection.pk.hex}.secret"
    identity = Identity.objects.create(
        user=account, normalized_email=EMAIL, verified_at=timezone.now()
    )
    token = AccountToken.objects.create(
        purpose="reset",
        digest="a" * 64,
        identity=identity,
        normalized_email=EMAIL,
        expires_at=timezone.now() + timedelta(hours=1),
    )
    notification = LocalNotification.objects.create(token=token, encrypted_payload="sealed-fixture")
    workspace = Workspace.objects.create(owner=account, name="Private fixture workspace")
    workflow = owner_workflow(account)
    agent = Agent.objects.create(
        owner=account,
        name="Personal name",
        model_name="fixture",
        system_prompt="Personal instructions",
    )
    run = WorkflowRun.objects.create(
        workflow=workflow,
        billing_owner=account,
        status="completed",
        input_data={"text": "private fixture"},
        output_data={"text": "private output"},
        checkpoint={"secret": "fixture-checkpoint"},
    )
    event = RunEvent.objects.create(
        run=run,
        sequence=1,
        event_type="node_exit",
        payload={"result": "private fixture"},
    )
    outbox = OutboxMessage.objects.create(
        run=run,
        topic="run_workflow",
        status="completed",
        dedupe_key="opaque-dedupe-fixture",
        payload={"text": "private command"},
    )
    billing = BillingAccount.objects.create(owner=account, mode="test")
    receipt = TriageReceipt.objects.create(
        run_id=run.pk,
        workflow_id=workflow.pk,
        node_id="save_ticket",
        ticket_id="fixture-ticket",
        idempotency_key=f"{run.pk}:save_ticket:tool",
        payload={"retained": "separate immutable evidence"},
        payload_hash="a" * 64,
        category="Otros",
    )
    other = get_user_model().objects.create_user(username="untouched-fixture")
    other_run = WorkflowRun.objects.create(
        workflow=owner_workflow(other), status="completed", input_data={"fixture": "keep"}
    )
    deletion = request_account_deletion(account, PASSWORD)

    preview = report(deletion)
    assert preview["dry_run"] and preview["profile_pending"] and preview["eligible_run_batch"] == 1
    assert secret_path.exists() and LocalNotification.objects.filter(pk=notification.pk).exists()
    assert get_user_model().objects.get(pk=account.pk).email == EMAIL
    unauthorized = get_user_model().objects.create_user(username="ordinary-staff", is_staff=True)
    with pytest.raises(CommandError, match="deletion permission"):
        report(deletion, processor=unauthorized)

    applied = report(deletion, processor=processor)
    assert applied["local_completed"] and not applied["profile_pending"]
    assert applied["erased_runs"] == 1 and not applied["blockers"]
    assert "exports_logs_and_backup_copies" in applied["external_actions"]
    account.refresh_from_db()
    assert account.username == f"deleted-{deletion.pk.hex}"
    assert not (account.is_active or account.email or account.first_name or account.last_name)
    assert not account.has_usable_password()
    assert not Identity.objects.filter(pk=identity.pk).exists()
    assert not AccountToken.objects.filter(pk=token.pk).exists()
    assert not LocalNotification.objects.filter(pk=notification.pk).exists()
    workspace.refresh_from_db()
    assert workspace.closed_at and not workspace.active
    assert workspace.name == "Deleted account workspace"
    agent.refresh_from_db()
    assert not agent.system_prompt and agent.status == "archived"
    workflow.refresh_from_db()
    assert workflow.to_spec().nodes[0].id == "deleted"
    run.refresh_from_db()
    outbox.refresh_from_db()
    event.refresh_from_db()
    assert run.input_data == run.checkpoint == outbox.payload == event.payload == {}
    assert run.output_data is None
    assert outbox.dedupe_key == "opaque-dedupe-fixture"
    assert ContentErasure.objects.filter(run=run, operator=processor).exists()
    assert TriageReceipt.objects.filter(pk=receipt.pk).exists()
    assert BillingAccount.objects.filter(pk=billing.pk).exists()
    connection.refresh_from_db()
    connection.runtime.refresh_from_db()
    assert connection.status == "revoked" and not connection.credential_hint
    assert not connection.runtime.enabled and not secret_path.exists()
    other_run.refresh_from_db()
    assert other_run.input_data == {"fixture": "keep"}
    completed_at = AccountDeletionRequest.objects.get(pk=deletion.pk).local_completed_at
    repeated = report(deletion, processor=processor)
    assert repeated["local_completed"] and repeated["erased_runs"] == 0
    assert AccountDeletionRequest.objects.get(pk=deletion.pk).local_completed_at == completed_at


def test_unresolved_state_blocks_local_completion(account, processor, settings, monkeypatch):
    settings.LLM_CONNECTION_SECRET_BACKEND = "vault"

    def unexpected_external_wipe(*args, **kwargs):
        pytest.fail("External secret stores require their own verified erasure")

    monkeypatch.setattr("src.accounts.deletion.delete_connection_secret", unexpected_external_wipe)
    owner_work = owner_workflow(account)
    run = WorkflowRun.objects.create(
        workflow=owner_work, status="waiting_human", input_data={"text": "pending work"}
    )
    operation = ExternalOperation.objects.create(
        owner=account,
        run=run,
        node_id="effect",
        intent_key="unresolved-operation",
        provider_binding_hash="a" * 64,
        recipient_ref="fixture-recipient",
        payload={"intent": "durable"},
        payload_hash="b" * 64,
        state="unknown",
    )
    owned_connection(account)
    deletion = request_account_deletion(account, PASSWORD)

    blocked = report(deletion, processor=processor)
    assert not blocked["local_completed"] and not blocked["profile_pending"]
    assert blocked["blockers"] == {"run_content_remaining": 1, "unresolved_external_operations": 1}
    operation.refresh_from_db()
    run.refresh_from_db()
    assert operation.state == "unknown" and run.status == "waiting_human"
    assert run.input_data == {"text": "pending work"}

    ExternalOperation.objects.filter(pk=operation.pk).update(state="accepted")
    completed = report(deletion, processor=processor)
    assert completed["local_completed"] and completed["cancelled_idle_runs"] == 1
    assert "external_connection_secret_store" in completed["external_actions"]
    assert ExternalOperation.objects.filter(pk=operation.pk, state="accepted").exists()


def test_conflicting_run_attribution_blocks_erasure_in_both_directions(account, processor):
    other = get_user_model().objects.create_user(username="other-owner")
    owned = owner_workflow(account)
    unowned = owner_workflow(None)
    foreign = owner_workflow(other)
    for workflow, billing_owner in [(owned, other), (foreign, account), (unowned, account)]:
        WorkflowRun.objects.create(
            workflow=workflow,
            billing_owner=billing_owner,
            status="completed",
            input_data={"text": "Unresolved ownership"},
        )
    for billing_owner in [None, account]:
        WorkflowRun.objects.create(
            workflow=owned,
            billing_owner=billing_owner,
            status="completed",
            input_data={"text": "Owned content"},
        )

    deletion = request_account_deletion(account, PASSWORD)
    assert report(deletion)["blockers"] == {"run_content_remaining": 2, "run_owner_conflicts": 3}
    applied = report(deletion, processor=processor)
    assert applied["erased_runs"] == 2 and not applied["local_completed"]
    assert applied["blockers"] == {"run_owner_conflicts": 3}
    assert WorkflowRun.objects.filter(input_data={"text": "Unresolved ownership"}).count() == 3


def test_idle_queued_work_is_cancelled_then_drained_without_reusing_key(account, processor):
    run = WorkflowRun.objects.create(
        workflow=owner_workflow(account), status="pending", input_data={"text": "queued content"}
    )
    outbox = OutboxMessage.objects.create(
        run=run,
        topic="run_workflow",
        status="pending",
        dedupe_key="retain-me",
        payload={"run_id": str(run.pk)},
    )
    deletion = request_account_deletion(account, PASSWORD)
    applied = report(deletion, processor=processor)
    assert applied["cancelled_idle_runs"] == 1 and not applied["local_completed"]
    assert applied["blockers"] == {"run_content_remaining": 1}
    run.refresh_from_db()
    outbox.refresh_from_db()
    assert run.status == "cancelled" and outbox.status == "pending"
    assert _claim(1, [run.pk]) == []
    assert report(deletion, processor=processor)["local_completed"]
    outbox.refresh_from_db()
    assert outbox.status == "completed" and outbox.dedupe_key == "retain-me"


@pytest.mark.postgresql
@pytest.mark.parametrize("dispatched", [False, True], ids=["not-sent", "unknown"])
def test_u07_account_requires_separate_deletion_after_recovery(account, processor, dispatched):
    from src.usage import services
    from src.usage.contracts import InvocationContext
    from src.usage.recovery import reconcile_batch

    run = WorkflowRun.objects.create(
        workflow=owner_workflow(account),
        billing_owner=account,
        status="running",
        execution_token=uuid4(),
        lease_expires_at=timezone.now() + timedelta(minutes=1),
        input_data={"text": "synthetic"},
    )
    attempt = async_to_sync(services.reserve)(
        InvocationContext(run.pk, "answer", 1, run.execution_token),
        model_name="test-model",
        provider="openai",
        operation="chat",
        estimated_tokens=20,
        max_output_tokens=10,
    )
    if dispatched:
        async_to_sync(services.mark_dispatched)(attempt.id, run.execution_token)
    WorkflowRun.objects.filter(pk=run.pk).update(
        status="waiting_human",
        execution_token=None,
        lease_expires_at=None,
    )
    deletion = request_account_deletion(account, PASSWORD)
    blocked = report(deletion, processor=processor)
    assert blocked["blockers"] == {"run_content_remaining": 1}
    result = reconcile_batch(apply=True, min_age_seconds=0)
    assert result["marked_unknown" if dispatched else "released"] == 1
    run.refresh_from_db()
    assert run.status == "waiting_human" and run.input_data == {"text": "synthetic"}
    if dispatched:
        assert report(deletion, processor=processor)["blockers"] == {"run_content_remaining": 1}
        async_to_sync(services.reconcile)(attempt.id, total_tokens=7)
    finished = report(deletion, processor=processor)
    assert finished["local_completed"] and finished["cancelled_idle_runs"] == 1
    run.refresh_from_db()
    assert run.status == "cancelled" and run.input_data == {}
