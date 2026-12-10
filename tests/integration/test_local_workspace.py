"""Local enrollment cannot weaken billing ownership or recovery authorization."""

import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.test import Client
from rest_framework.exceptions import ValidationError

from src.runs.models import OutboxMessage, WorkflowRun
from src.saas.access import (
    assert_run_execution_actor,
    authorize_command_live,
    authorize_run_actor,
    effective_owner_id,
    record_command_authorization,
    record_run_scope,
    require_workspace_role,
    resolve_workspace,
    workspace_for_run,
)
from src.saas.models import GrandfatherRun, Membership, SaasCommandAuthorization, SaasRunScope
from src.saas.services import close_workspace, create_workspace, set_membership, update_workspace
from src.workflows.models import Workflow

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def local_mode(settings):
    settings.DEBUG = True
    settings.LOCAL_SAAS_ENABLED = True
    settings.LOCAL_SAAS_MAX_MEMBERS = 3


def user(name=None, **extra):
    return get_user_model().objects.create_user(username=name or uuid4().hex, **extra)


def workflow(owner):
    return Workflow.objects.create(
        owner=owner,
        name=uuid4().hex,
        nodes=[
            {
                "id": "check",
                "kind": "condition",
                "config": {"condition": {"path": "input.approved", "op": "truthy"}},
            }
        ],
        edges=[],
    )


def run_for(owner):
    return WorkflowRun.objects.create(workflow=workflow(owner), billing_owner=owner)


def request(actor, workspace=None):
    return SimpleNamespace(
        user=actor, headers={"X-Workspace-ID": str(workspace.pk)} if workspace else {}
    )


def client_for(actor):
    client = Client()
    client.force_login(actor)
    return client


def patch(client, url, value):
    return client.patch(url, json.dumps(value), content_type="application/json")


def test_legacy_access_has_no_automatic_enrollment():
    owner = user()
    assert resolve_workspace(request(owner)) is None
    assert effective_owner_id(request(owner), "definitions_manage") == owner.pk
    assert workspace_for_run(run_for(owner)) is None


def test_opt_in_freezes_concrete_historical_runs_and_new_missing_scope_fails_closed():
    owner = user()
    old_run = run_for(owner)
    workspace = create_workspace(owner, "Equipo")
    assert GrandfatherRun.objects.get(run=old_run).workspace_id == workspace.pk
    assert workspace_for_run(old_run) is None
    new_run = run_for(owner)
    with pytest.raises(PermissionDenied, match="missing.*scope"):
        workspace_for_run(new_run)
    record_run_scope(new_run, owner)
    assert workspace_for_run(new_run).pk == workspace.pk
    assert not GrandfatherRun.objects.filter(run=new_run).exists()


def test_workspace_header_is_validated_and_staff_cannot_bypass_membership():
    owner, outsider = user(), user(is_staff=True)
    workspace = create_workspace(owner, "Privado")
    with pytest.raises(PermissionDenied):
        resolve_workspace(request(outsider, workspace))
    with pytest.raises(ValidationError):
        resolve_workspace(SimpleNamespace(user=owner, headers={"X-Workspace-ID": "invalid"}))
    assert request(owner, workspace).user.pk == owner.pk


def test_admin_cannot_use_owner_keys_or_finances_and_operator_requires_assignment():
    owner, admin, operator = user(), user(), user()
    workspace = create_workspace(owner, "Equipo")
    set_membership(owner, workspace, admin, role="admin")
    set_membership(owner, workspace, operator, role="operator")
    assert effective_owner_id(request(admin, workspace), "definitions_manage") == owner.pk
    require_workspace_role(workspace, admin, "connections_read")
    for action in ["connections_manage", "billing_read", "billing_manage"]:
        with pytest.raises(PermissionDenied):
            require_workspace_role(workspace, admin, action)
    run = run_for(owner)
    record_run_scope(run, owner)
    with pytest.raises(PermissionDenied, match="assignment"):
        authorize_run_actor(run, operator)
    run.output_schema_snapshots = {"classify": {"id": "ticket_classification", "version": 2}}
    run.save(update_fields=["output_schema_snapshots"])
    with pytest.raises(PermissionDenied, match="triage assignment"):
        authorize_run_actor(run, admin)


def test_command_actor_is_frozen_and_revocation_is_live(settings):
    owner, admin = user(), user()
    workspace = create_workspace(owner, "Equipo")
    member = set_membership(owner, workspace, admin, role="admin")
    run = run_for(owner)
    record_run_scope(run, admin)
    command = OutboxMessage.objects.create(run=run, topic="run_workflow")
    with pytest.raises(PermissionDenied, match="authorization"):
        authorize_command_live(command)
    grant = record_command_authorization(command, admin)
    assert grant.actor_id == admin.pk
    assert authorize_command_live(command)
    with pytest.raises(PermissionDenied, match="different actor"):
        record_command_authorization(command, owner)
    member.active = False
    member.save(update_fields=["active"])
    with pytest.raises(PermissionDenied):
        authorize_command_live(command)
    member.active = True
    member.save(update_fields=["active"])
    settings.LOCAL_SAAS_ENABLED = False
    with pytest.raises(PermissionDenied):
        authorize_command_live(command)
    assert authorize_run_actor(run, admin).pk == workspace.pk
    settings.LOCAL_SAAS_ENABLED = True
    settings.DEBUG = False
    with pytest.raises(PermissionDenied):
        authorize_command_live(command)


def test_execution_requires_matching_command_token():
    owner = user()
    create_workspace(owner, "Equipo")
    run = run_for(owner)
    record_run_scope(run, owner)
    command = OutboxMessage.objects.create(run=run, topic="run_workflow", execution_token=uuid4())
    record_command_authorization(command, owner)
    with pytest.raises(PermissionDenied, match="current command"):
        assert_run_execution_actor(run)
    run.execution_token = command.execution_token
    assert assert_run_execution_actor(run).owner_id == owner.pk


def test_revoked_triage_assignment_is_a_policy_denial_for_the_same_queued_command():
    from src.triage.access import assign_run, create_team
    from src.triage.access import set_membership as set_triage_membership

    owner, operator = user(), user()
    workspace = create_workspace(owner, "Equipo")
    set_membership(owner, workspace, operator, role="operator")
    run = run_for(owner)
    run.output_schema_snapshots = {"classify": {"id": "ticket_classification", "version": 2}}
    run.save(update_fields=["output_schema_snapshots"])
    record_run_scope(run, owner)
    team = create_team(owner, "Revisión")
    set_triage_membership(owner, team.pk, operator, active=True)
    assignment = assign_run(owner, run.pk, team.pk, operator)
    command = OutboxMessage.objects.create(run=run, topic="resume_workflow")
    record_command_authorization(command, operator, action="runs_resume")
    assert authorize_command_live(command)
    assignment.active = False
    assignment.save(update_fields=["active"])
    with pytest.raises(PermissionDenied, match="triage assignment"):
        authorize_command_live(command)


def test_workspace_and_authorization_identity_are_immutable():
    owner = user()
    workspace = create_workspace(owner, "Equipo")
    run = run_for(owner)
    scope = record_run_scope(run, owner)
    command = OutboxMessage.objects.create(run=run, topic="run_workflow")
    grant = record_command_authorization(command, owner)
    for value in [scope, grant]:
        with pytest.raises(ValueError, match="immutable"):
            value.save()
        with pytest.raises(ValueError, match="immutable"):
            type(value).objects.filter(pk=value.pk).update(workspace_id=uuid4())
    workspace.owner = user()
    with pytest.raises(ValueError, match="immutable"):
        workspace.save()
    with pytest.raises(ValueError, match="immutable"):
        Membership.objects.filter(workspace_id=workspace.pk, role="owner").update(active=False)
    assert SaasRunScope.objects.count() == SaasCommandAuthorization.objects.count() == 1


def test_public_create_cannot_select_legacy_mode_or_create_second_workspace():
    owner = user()
    client = client_for(owner)
    url = "/console/api/workspaces/"
    assert (
        client.post(
            url,
            json.dumps({"name": "Equipo", "enrollment_mode": "legacy"}),
            content_type="application/json",
        ).status_code
        == 400
    )
    response = client.post(url, json.dumps({"name": "Equipo"}), content_type="application/json")
    assert response.status_code == 201
    assert response.json()["workspace"]["enrollment_mode"] == "managed"
    assert (
        client.post(url, json.dumps({"name": "Otra"}), content_type="application/json").status_code
        == 400
    )


def test_membership_limit_owner_protection_and_revocation_preserves_history():
    owner, admin, member = user(), user(), user()
    workspace = create_workspace(owner, "Equipo")
    set_membership(owner, workspace, admin, role="admin")
    membership = set_membership(owner, workspace, member, role="operator")
    with pytest.raises(ValueError, match="limit"):
        set_membership(owner, workspace, user(), role="operator")
    with pytest.raises(ValueError, match="owner"):
        set_membership(admin, workspace, owner, role="admin")
    client = client_for(owner)
    url = f"/console/api/workspaces/{workspace.pk}/members/{membership.pk}/"
    assert patch(client, url, {"active": False}).status_code == 200
    assert patch(client, url, {"role": "billing"}).status_code == 200
    membership.refresh_from_db()
    assert membership.active is False and membership.role == "billing"
    assert Membership.objects.filter(pk=membership.pk).exists()


def test_close_is_permanent_idempotent_and_blocks_historical_physical_actions(settings):
    owner = user()
    old_run = run_for(owner)
    workspace = create_workspace(owner, "Equipo")
    command = OutboxMessage.objects.create(run=old_run, topic="run_workflow")
    assert authorize_command_live(command)
    client = client_for(owner)
    close_url = f"/console/api/workspaces/{workspace.pk}/close/"
    first = client.post(close_url).json()["workspace"]["closed_at"]
    assert first is not None
    assert client.post(close_url).json()["workspace"]["closed_at"] == first
    workspace.refresh_from_db()
    with pytest.raises(ValueError, match="cannot be reactivated"):
        update_workspace(owner, workspace, active=True)
    with pytest.raises(PermissionDenied, match="closed"):
        authorize_command_live(command)
    with pytest.raises(PermissionDenied, match="closed"):
        assert_run_execution_actor(old_run, command=command)
    assert authorize_run_actor(old_run, owner) is None
    settings.LOCAL_SAAS_ENABLED = False
    assert client.get(f"/console/api/workspaces/{workspace.pk}/export/").status_code == 200


def test_export_is_owner_only_bounded_metadata_without_ticket_or_prompt_text():
    owner, admin = user(), user()
    workspace = create_workspace(owner, "Equipo")
    set_membership(owner, workspace, admin, role="admin")
    workflow_row = workflow(owner)
    WorkflowRun.objects.bulk_create(
        [
            WorkflowRun(
                workflow=workflow_row,
                billing_owner=owner,
                input_data={"secret": "TICKET_SECRET_SENTINEL"},
            )
            for _ in range(1001)
        ]
    )
    url = f"/console/api/workspaces/{workspace.pk}/export/"
    assert client_for(admin).get(url).status_code == 403
    response = client_for(owner).get(url)
    assert response.status_code == 200
    assert response.json()["truncated"]["runs"] is True
    assert len(response.json()["collections"]["runs"]) == 1000
    assert "TICKET_SECRET_SENTINEL" not in response.content.decode()
    assert set(response.json()["collections"]["runs"][0]) == {"id", "status"}
    assert response["Cache-Control"] == "no-store"
    assert response["Content-Disposition"].startswith("attachment;")


def test_close_other_owner_denied_and_closed_timestamp_cannot_change():
    owner, other = user(), user(is_staff=True)
    workspace = create_workspace(owner, "Equipo")
    with pytest.raises(PermissionDenied):
        close_workspace(other, workspace)
    workspace = close_workspace(owner, workspace)
    workspace.closed_at = None
    with pytest.raises(ValueError, match="closure is immutable"):
        workspace.save()
