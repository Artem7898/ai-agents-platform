"""Suspension invalidates old credentials and command authority after reactivation."""

import pytest
from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from rest_framework.authtoken.models import Token

from src.accounts.models import AccountAccessRevocation, Identity
from src.accounts.revocation import suspend_account
from src.runs.management.commands.runworker import executor_handler
from src.runs.models import OutboxMessage
from src.runs.outbox import OutboxWorker
from src.runs.services import create_run_sync, enqueue_resume
from src.saas.services import create_workspace, set_membership
from src.trials.services import start_trial
from src.workflows.models import Workflow

pytestmark = pytest.mark.django_db(transaction=True)


def test_admin_suspension_retires_sessions_and_api_tokens_after_reactivation():
    User = get_user_model()
    user = User.objects.create_user(username="suspended-owner", password="local-password")
    admin = User.objects.create_superuser(username="revocation-admin", password="another-password")
    browser = Client()
    browser.force_login(user)
    token = Token.objects.create(user=user)
    auth = {"HTTP_AUTHORIZATION": f"Token {token.key}"}
    assert browser.get("/console/api/session/").json()["authenticated"]
    assert browser.get("/api/v1/agents/", **auth).status_code == 200

    operator = Client()
    operator.force_login(admin)
    assert (
        operator.post(
            reverse("admin:auth_user_changelist"),
            {"action": "disable_and_revoke_local_tokens", "_selected_action": user.pk},
        ).status_code
        == 302
    )
    assert not browser.get("/console/api/session/").json()["authenticated"]
    assert browser.get("/api/v1/agents/", **auth).status_code == 401
    assert (
        operator.post(
            reverse("admin:auth_user_change", args=[user.pk]),
            {
                "username": user.username,
                "date_joined_0": user.date_joined.date().isoformat(),
                "date_joined_1": user.date_joined.time().isoformat(),
                "is_active": "on",
            },
        ).status_code
        == 302
    )
    assert not browser.get("/console/api/session/").json()["authenticated"]
    assert browser.get("/api/v1/agents/", **auth).status_code == 401
    assert browser.login(username=user.username, password="local-password")
    assert browser.get("/console/api/session/").json()["authenticated"]


@pytest.mark.parametrize("managed", [False, True])
def test_reactivation_requires_fresh_command_for_legacy_owner_and_managed_actor(settings, managed):
    User = get_user_model()
    owner = User.objects.create_user(username="run-owner")
    actor = owner
    if managed:
        settings.DEBUG = True
        settings.LOCAL_SAAS_ENABLED = True
        Identity.objects.create(
            user=owner, normalized_email="run-owner@example.test", verified_at=timezone.now()
        )
        workspace = create_workspace(owner, "Managed")
        start_trial(workspace, owner)
        actor = User.objects.create_user(username="run-actor")
        set_membership(owner, workspace, actor, role="admin")
    workflow = Workflow.objects.create(
        owner=owner,
        name="Protected command",
        nodes=[
            {
                "id": "check",
                "kind": "condition",
                "config": {"condition": {"path": "input.flag", "op": "eq", "value": True}},
            }
        ],
        edges=[],
    )
    run = create_run_sync(workflow.pk, {"flag": True}, actor)
    suspend_account(actor.pk)
    User.objects.filter(pk=actor.pk).update(is_active=True)

    process = async_to_sync(OutboxWorker.process_next_batch)
    assert process(executor_handler, run_ids=[run.pk]) == 0
    run.refresh_from_db()
    assert run.status == "waiting_access"
    assert run.event_records.get(payload__status="waiting_access").payload["reason"] == (
        "account_access_revoked"
    )
    assert run.output_data is None
    assert OutboxMessage.objects.get(run=run).authorized_by_id == actor.pk

    browser = Client()
    browser.force_login(actor)
    headers = {"HTTP_X_WORKSPACE_ID": str(workspace.pk)} if managed else {}
    response = browser.post(f"/console/api/trial/runs/{run.pk}/resume/", **headers)
    assert response.status_code == 202
    assert process(executor_handler, run_ids=[run.pk]) == 1
    run.refresh_from_db()
    assert run.status == "completed"
    assert OutboxMessage.objects.filter(run=run, authorized_by=actor).count() == 2


def test_restoring_access_reopens_revoked_human_decision_instead_of_replaying_it():
    User = get_user_model()
    owner = User.objects.create_user(username="approval-owner")
    workflow = Workflow.objects.create(
        owner=owner,
        name="Hold for approval",
        nodes=[{"id": "approval", "kind": "hitl_approval"}],
        edges=[],
    )
    run = create_run_sync(workflow.pk, {}, owner)
    process = async_to_sync(OutboxWorker.process_next_batch)
    assert process(executor_handler, run_ids=[run.pk]) == 1
    decision = {"node_id": "approval", "input": {"approved": True}}
    async_to_sync(enqueue_resume)(run.pk, decision, owner, idempotency_key="old-decision")

    suspend_account(owner.pk)
    User.objects.filter(pk=owner.pk).update(is_active=True)
    assert process(executor_handler, run_ids=[run.pk]) == 0

    browser = Client()
    browser.force_login(owner)
    url = f"/console/api/trial/runs/{run.pk}/resume/"
    for _ in range(2):
        response = browser.post(url, HTTP_IDEMPOTENCY_KEY="restore-approval-access")
        assert response.status_code == 202
        assert response.json()["status"] == "waiting_human"
    assert process(executor_handler, run_ids=[run.pk]) == 0
    run.refresh_from_db()
    assert run.checkpoint["waiting"] == ["approval"]
    assert run.checkpoint["human_inputs"] == {}
    assert OutboxMessage.objects.filter(run=run).count() == 2

    async_to_sync(enqueue_resume)(run.pk, decision, owner, idempotency_key="fresh-decision")
    assert process(executor_handler, run_ids=[run.pk]) == 1
    run.refresh_from_db()
    assert run.status == "completed"


def test_suspension_between_resume_check_and_insert_fences_the_approval(monkeypatch):
    User = get_user_model()
    owner = User.objects.create_user(username="queued-approval-owner")
    workflow = Workflow.objects.create(
        owner=owner,
        name="Pause before authorization",
        nodes=[{"id": "approval", "kind": "hitl_approval"}],
        edges=[],
    )
    run = create_run_sync(workflow.pk, {}, owner)
    process = async_to_sync(OutboxWorker.process_next_batch)
    assert process(executor_handler, run_ids=[run.pk]) == 1

    original_create = OutboxMessage.objects.create

    def create_after_suspension(**kwargs):
        suspend_account(owner.pk)
        User.objects.filter(pk=owner.pk).update(is_active=True)
        return original_create(**kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(OutboxMessage.objects, "create", create_after_suspension)
        async_to_sync(enqueue_resume)(
            run.pk,
            {"node_id": "approval", "input": {"approved": True}},
            owner,
            idempotency_key="suspended-in-flight",
        )

    command = OutboxMessage.objects.get(run=run, topic="resume_workflow")
    revocation = AccountAccessRevocation.objects.get(user=owner)
    assert command.authorization_issued_at <= revocation.revoked_at <= command.created_at
    assert process(executor_handler, run_ids=[run.pk]) == 0
    run.refresh_from_db()
    assert run.status == "waiting_access"
    assert run.checkpoint["human_inputs"] == {}
