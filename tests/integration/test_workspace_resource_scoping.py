"""Tenant selection never substitutes the actor or bypasses financial/reviewer ACLs."""

import uuid

import pytest
from django.contrib.auth import get_user_model
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from src.agents.models import Agent
from src.billing.models import PlanVersion, Subscription
from src.runs.models import RunEvent, WorkflowRun
from src.runtimes.models import LLMRuntime, ProviderConnection
from src.saas.models import Membership, SaasRunScope
from src.saas.services import close_workspace, create_workspace
from src.triage.models import TriageAssignment, TriageMembership, TriageTeam
from src.usage.models import OwnerQuota
from src.workflows.models import Workflow

pytestmark = pytest.mark.django_db(transaction=True)


def client_for(user, workspace=None):
    token, _ = Token.objects.get_or_create(user=user)
    client = APIClient()
    headers = {"HTTP_AUTHORIZATION": f"Token {token.key}"}
    if workspace is not None:
        headers["HTTP_X_WORKSPACE_ID"] = str(workspace.pk)
    client.credentials(**headers)
    return client


@pytest.fixture
def tenants(settings):
    settings.DEBUG = True
    settings.LOCAL_SAAS_ENABLED = True
    settings.LOCAL_SAAS_MAX_MEMBERS = 8
    settings.BILLING_ENABLED = True
    settings.BILLING_MODE = "test"
    users = {
        role: get_user_model().objects.create_user(
            username=f"scoped-{role}-{uuid.uuid4().hex}", is_staff=role == "staff"
        )
        for role in ("owner", "other", "admin", "operator", "billing", "staff")
    }
    workspace = create_workspace(users["owner"], "Spanish pilot")
    other = create_workspace(users["other"], "Other tenant")
    for role in ("admin", "operator", "billing"):
        Membership.objects.create(workspace=workspace, user=users[role], role=role)
    return users, workspace, other


def agent(owner, name="Private definition"):
    return Agent.objects.create(
        owner=owner, name=name, model_name="test-model", system_prompt="Private prompt", tool_ids=[]
    )


def workflow(owner):
    return Workflow.objects.create(
        owner=owner,
        name="Local workflow " + uuid.uuid4().hex,
        nodes=[{"id": "approval", "kind": "hitl_approval"}],
        edges=[],
    )


def run_for(owner, workspace, *, triage=False, scoped=True):
    run = WorkflowRun.objects.create(
        workflow=workflow(owner),
        billing_owner=owner,
        status="waiting_human",
        input_data={"ticket_id": "ES-001", "body": "Contenido privado"},
        output_schema_snapshots={"classify": {"id": "ticket_classification", "version": 2}}
        if triage
        else {},
    )
    if scoped:
        SaasRunScope.objects.create(run=run, workspace=workspace, owner=owner)
    return run


def connection_for(owner):
    runtime = LLMRuntime.objects.create(
        owner=owner, name="Provider", allowed_models=["test-model"], secret_ref="private-alias"
    )
    return ProviderConnection.objects.create(
        owner=owner, runtime=runtime, name="Provider", provider_id="openai"
    )


def test_workspace_admin_creates_owner_anchored_definition_without_staff(tenants):
    users, workspace, other = tenants
    client = client_for(users["admin"], workspace)
    response = client.post(
        "/api/v1/agents/",
        {
            "name": "Shared",
            "model_name": "test-model",
            "system_prompt": "Prompt",
            "owner": other.owner_id,
        },
        format="json",
    )
    assert response.status_code == 201, response.data
    stored = Agent.objects.get(pk=response.data["id"])
    assert stored.owner_id == users["owner"].pk
    users["admin"].refresh_from_db()
    assert not users["admin"].is_staff
    # Definitions do not delegate the platform operator's secret-reference editor.
    assert (
        client.patch(f"/api/v1/agents/{stored.pk}/", {"name": "Edited"}, format="json").status_code
        == 200
    )
    assert client.post("/api/v1/runtimes/", {}, format="json").status_code == 403


@pytest.mark.parametrize("role", ["operator", "billing"])
def test_non_editors_cannot_create_definitions(tenants, role):
    users, workspace, _ = tenants
    response = client_for(users[role], workspace).post(
        "/api/v1/agents/",
        {"name": "Blocked", "model_name": "test", "system_prompt": "Test"},
        format="json",
    )
    assert response.status_code == 403
    assert not Agent.objects.filter(name="Blocked").exists()


def test_selected_tenant_denies_cross_tenant_ids_and_owner_spoofing(tenants):
    users, workspace, other = tenants
    own = agent(users["owner"])
    private = agent(users["other"])
    client = client_for(users["admin"], workspace)
    assert client.get(f"/api/v1/agents/{own.pk}/").status_code == 200
    assert client.get(f"/api/v1/agents/{private.pk}/").status_code == 404
    assert (
        client.patch(f"/api/v1/agents/{private.pk}/", {"name": "Stolen"}, format="json").status_code
        == 404
    )
    assert client_for(users["admin"], other).get("/api/v1/agents/").status_code == 403
    # No header means the actor's existing personal scope, not an arbitrary team.
    assert client_for(users["admin"]).get(f"/api/v1/agents/{own.pk}/").status_code == 404


def test_bad_workspace_and_revoked_membership_fail_closed(tenants):
    users, workspace, _ = tenants
    client = client_for(users["admin"], workspace)
    invalid = client_for(users["admin"])
    invalid.credentials(
        HTTP_AUTHORIZATION=f"Token {Token.objects.get(user=users['admin']).key}",
        HTTP_X_WORKSPACE_ID="not-a-uuid",
    )
    assert invalid.get("/api/v1/agents/").status_code == 400
    Membership.objects.filter(workspace=workspace, user=users["admin"]).update(active=False)
    assert client.get("/api/v1/agents/").status_code == 403


def test_staff_legacy_scope_survives_but_explicit_tenant_does_not_bypass_membership(tenants):
    users, workspace, _ = tenants
    private = agent(users["owner"])
    assert client_for(users["staff"]).get(f"/api/v1/agents/{private.pk}/").status_code == 200
    assert (
        client_for(users["staff"], workspace).get(f"/api/v1/agents/{private.pk}/").status_code
        == 403
    )
    Membership.objects.create(workspace=workspace, user=users["staff"], role="operator")
    client = client_for(users["staff"], workspace)
    assert client.get(f"/api/v1/agents/{private.pk}/").status_code == 200
    assert (
        client.patch(f"/api/v1/agents/{private.pk}/", {"name": "Denied"}, format="json").status_code
        == 403
    )


def test_workflow_admin_can_reference_only_selected_owners_agents(tenants):
    users, workspace, _ = tenants
    own, private = agent(users["owner"]), agent(users["other"])
    client = client_for(users["admin"], workspace)
    body = {
        "name": "Shared graph",
        "nodes": [{"id": "llm", "kind": "llm_call", "agent_id": str(own.pk)}],
        "edges": [],
    }
    created = client.post("/api/v1/workflows/", body, format="json")
    assert created.status_code == 201, created.data
    assert created.data["owner"] == users["owner"].pk
    body["name"] = "Cross tenant graph"
    body["nodes"][0]["agent_id"] = str(private.pk)
    assert client.post("/api/v1/workflows/", body, format="json").status_code == 400


def test_managed_runs_require_scope_and_do_not_delegate_triage_bodies(tenants):
    users, workspace, _ = tenants
    generic = run_for(users["owner"], workspace)
    triage = run_for(users["owner"], workspace, triage=True)
    missing = run_for(users["owner"], workspace, scoped=False)
    client = client_for(users["admin"], workspace)
    assert client.get(f"/api/v1/runs/{generic.pk}/").status_code == 200
    assert client.get(f"/api/v1/runs/{triage.pk}/").status_code == 404
    assert client.get(f"/api/v1/runs/{missing.pk}/").status_code == 404
    assert (
        client_for(users["owner"], workspace).get(f"/api/v1/runs/{triage.pk}/").status_code == 200
    )
    assert (
        client_for(users["operator"], workspace).get(f"/api/v1/runs/{generic.pk}/").status_code
        == 404
    )


def test_operator_requires_both_workspace_membership_and_explicit_triage_assignment(tenants):
    users, workspace, _ = tenants
    run = run_for(users["owner"], workspace, triage=True)
    client = client_for(users["operator"], workspace)
    assert client.get(f"/api/v1/runs/{run.pk}/").status_code == 404
    team = TriageTeam.objects.create(owner=users["owner"], name="Reviewers")
    TriageMembership.objects.create(team=team, user=users["operator"])
    assignment = TriageAssignment.objects.create(
        run=run, team=team, operator=users["operator"], assigned_by=users["owner"]
    )
    assert client.get(f"/api/v1/runs/{run.pk}/").status_code == 200
    assignment.active = False
    assignment.save(update_fields=["active"])
    assert client.get(f"/api/v1/runs/{run.pk}/").status_code == 404


def test_billing_role_binds_original_owner_without_payment_attestation(tenants):
    users, workspace, _ = tenants
    plan = PlanVersion.objects.create(
        code="pilot",
        version="1",
        name="Pilot",
        price_minor=1000,
        currency="USD",
        included_tokens=100,
        included_requests=10,
        overage_per_million_tokens_minor=100,
        overage_per_request_minor=1,
    )
    client = client_for(users["billing"], workspace)
    response = client.post(
        "/api/v1/billing-subscriptions/", {"plan_id": str(plan.pk)}, format="json"
    )
    assert response.status_code == 201, response.data
    subscription = Subscription.objects.get(pk=response.data["subscription"])
    assert subscription.account.owner_id == users["owner"].pk
    assert client.get("/api/v1/billing-subscriptions/").json()["count"] == 1
    assert (
        client_for(users["admin"], workspace).get("/api/v1/billing-subscriptions/").status_code
        == 403
    )
    invoice = response.data["invoices"][0]
    assert (
        client.post(
            f"/api/v1/billing-invoices/{invoice['id']}/record-payment/", {}, format="json"
        ).status_code
        == 403
    )
    assert not subscription.periods.filter(paid_at__isnull=False).exists()
    quota = OwnerQuota.objects.create(owner=users["owner"], token_limit=100, request_limit=10)
    assert client.get(f"/api/v1/llm-quotas/{quota.pk}/").status_code == 200
    assert client_for(users["operator"], workspace).get("/api/v1/llm-quotas/").status_code == 403


def test_admin_reads_safe_provider_metadata_without_credential_write_authority(tenants):
    users, workspace, _ = tenants
    connection = connection_for(users["owner"])
    client = client_for(users["admin"], workspace)
    response = client.get(f"/api/v1/provider-connections/{connection.pk}/")
    assert response.status_code == 200
    assert "private-alias" not in str(response.data)
    assert "api_key" not in response.data and "secret_ref" not in response.data
    assert client.get(f"/api/v1/runtimes/{connection.runtime_id}/").status_code == 200
    for suffix in ("test", "sync-models", "rotate-key", "revoke"):
        assert (
            client.post(
                f"/api/v1/provider-connections/{connection.pk}/{suffix}/",
                {"model": "test-model"} if suffix == "test" else {},
                format="json",
            ).status_code
            == 403
        )
    assert (
        client.patch(
            f"/api/v1/provider-connections/{connection.pk}/", {"name": "Denied"}, format="json"
        ).status_code
        == 403
    )
    assert client.post("/api/v1/provider-connections/", {}, format="json").status_code == 403


def test_managed_probe_is_denied_before_secret_read_or_provider_request(tenants, monkeypatch):
    users, workspace, _ = tenants
    connection = connection_for(users["owner"])

    def forbidden(*args, **kwargs):
        pytest.fail("A managed standalone probe must not read a key or contact the provider")

    monkeypatch.setattr("src.runtimes.connection_api._credential", forbidden)
    client = client_for(users["owner"], workspace)
    response = client.post(
        f"/api/v1/provider-connections/{connection.pk}/test/",
        {"model": "test-model"},
        format="json",
    )
    assert response.status_code == 409
    assert response.data["code"] == "managed_probe_requires_metering"
    assert (
        client.post(
            f"/api/v1/provider-connections/{connection.pk}/sync-models/", {}, format="json"
        ).status_code
        == 409
    )


def test_closed_workspace_owner_can_revoke_key_with_local_and_provider_flags_off(
    tenants, settings, monkeypatch
):
    users, workspace, _ = tenants
    connection = connection_for(users["owner"])
    close_workspace(users["owner"], workspace)
    settings.LOCAL_SAAS_ENABLED = False
    settings.LLM_CONNECTIONS_ENABLED = False
    monkeypatch.setattr("src.runtimes.connection_api._discard_secret", lambda identifier: True)
    url = f"/api/v1/provider-connections/{connection.pk}/"
    assert (
        client_for(users["admin"], workspace).post(url + "revoke/", {}, format="json").status_code
        == 403
    )
    owner = client_for(users["owner"], workspace)
    assert owner.post(url + "revoke/", {}, format="json").status_code == 200
    connection.refresh_from_db()
    assert connection.status == "revoked" and not connection.runtime.enabled
    assert (
        owner.post(url + "rotate-key/", {"api_key": "new-secret"}, format="json").status_code == 403
    )


def test_console_workspace_dashboard_scopes_runs_and_redacts_finance(tenants):
    users, workspace, _ = tenants
    run = run_for(users["owner"], workspace)
    other = run_for(users["other"], tenants[2])
    RunEvent.objects.create(run=run, sequence=1, event_type="local", payload={})
    client = APIClient()
    client.force_login(users["admin"])
    response = client.get("/console/api/dashboard/", HTTP_X_WORKSPACE_ID=str(workspace.pk))
    assert response.status_code == 200, response.data
    body = response.json()
    assert body["scope"] == "workspace"
    assert [row["id"] for row in body["recent_runs"]] == [str(run.pk)]
    assert str(other.pk) not in str(body)
    assert not body["billing"]["enabled"]
    assert all(row["cost"] is None for row in body["recent_runs"])
    response = client.get("/console/api/runs/?scope=mine", HTTP_X_WORKSPACE_ID=str(workspace.pk))
    assert response.status_code == 200
    assert [row["id"] for row in response.data["results"]] == [str(run.pk)]


@pytest.mark.asyncio
async def test_fastapi_reads_honor_context_and_triage_acl(async_client, tenants):
    from asgiref.sync import sync_to_async

    users, workspace, other = tenants
    run = await sync_to_async(run_for)(users["owner"], workspace)
    private = await sync_to_async(run_for)(users["other"], other)
    triage = await sync_to_async(run_for)(users["owner"], workspace, triage=True)
    token, _ = await Token.objects.aget_or_create(user=users["admin"])
    headers = {"Authorization": f"Token {token.key}", "X-Workspace-ID": str(workspace.pk)}
    response = await async_client.get(f"/api/v2/runs/{run.pk}", headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["input_data"]["ticket_id"] == "ES-001"
    for path in (f"/api/v2/runs/{private.pk}", f"/api/v2/runs/{triage.pk}/events"):
        assert (await async_client.get(path, headers=headers)).status_code == 404
    assert (
        await async_client.get(
            f"/api/v2/runs/{run.pk}", headers={**headers, "X-Workspace-ID": "bad"}
        )
    ).status_code == 400
    await Membership.objects.filter(workspace=workspace, user=users["admin"]).aupdate(active=False)
    assert (await async_client.get(f"/api/v2/runs/{run.pk}", headers=headers)).status_code == 403


def test_console_execute_rejects_wrong_context_before_admission(tenants):
    users, workspace, other = tenants
    other_workflow = workflow(users["other"])
    client = APIClient()
    client.force_login(users["admin"])
    response = client.post(
        "/console/api/execute/",
        {"workflow_id": str(other_workflow.pk), "input_data": {}},
        format="json",
        HTTP_X_WORKSPACE_ID=str(workspace.pk),
    )
    assert response.status_code == 404, response.data
    assert not WorkflowRun.objects.exists()


@pytest.mark.asyncio
async def test_fastapi_commands_validate_selected_context_before_shared_service(
    async_client, tenants
):
    from asgiref.sync import sync_to_async

    users, workspace, other = tenants
    other_run = await sync_to_async(run_for)(users["other"], other)
    own_run = await sync_to_async(run_for)(users["owner"], workspace)
    token, _ = await Token.objects.aget_or_create(user=users["admin"])
    headers = {"Authorization": f"Token {token.key}", "X-Workspace-ID": str(workspace.pk)}
    wrong = await async_client.post(
        "/api/v2/runs/execute",
        headers=headers,
        json={"workflow_id": str(other_run.workflow_id), "input_data": {}},
    )
    assert wrong.status_code == 404, wrong.text
    malformed = await async_client.post(
        "/api/v2/runs/execute",
        headers={**headers, "X-Workspace-ID": "bad"},
        json={"workflow_id": str(own_run.workflow_id), "input_data": {}},
    )
    assert malformed.status_code == 400, malformed.text
    no_context = await async_client.post(
        "/api/v2/runs/execute",
        headers={"Authorization": f"Token {token.key}"},
        json={"workflow_id": str(own_run.workflow_id), "input_data": {}},
    )
    assert no_context.status_code == 404, no_context.text
    for suffix, body in (
        ("cancel", {}),
        ("resume", {"node_id": "approval", "input": {"approved": True}}),
    ):
        response = await async_client.post(
            f"/api/v2/runs/{other_run.pk}/{suffix}",
            headers=headers,
            json=body,
        )
        assert response.status_code == 404, response.text
        invalid = await async_client.post(
            f"/api/v2/runs/{own_run.pk}/{suffix}",
            headers={**headers, "X-Workspace-ID": "bad"},
            json=body,
        )
        assert invalid.status_code == 400, invalid.text
    operator_token, _ = await Token.objects.aget_or_create(user=users["operator"])
    forbidden = await async_client.post(
        "/api/v2/runs/execute",
        headers={**headers, "Authorization": f"Token {operator_token.key}"},
        json={"workflow_id": str(own_run.workflow_id), "input_data": {}},
    )
    assert forbidden.status_code == 403, forbidden.text


def test_frozen_scope_must_match_workspace_and_billing_owner(tenants):
    users, workspace, other = tenants
    run = run_for(users["owner"], workspace, scoped=False)
    with pytest.raises(ValueError, match="billing owner"):
        SaasRunScope.objects.create(run=run, workspace=other, owner=users["other"])
    assert client_for(users["owner"], workspace).get(f"/api/v1/runs/{run.pk}/").status_code == 404


def test_enrollment_preserves_historical_owner_access_without_delegating_it(tenants):
    users, _, _ = tenants
    historical_owner = get_user_model().objects.create_user(username="historical-owner")
    historical_run = WorkflowRun.objects.create(
        workflow=workflow(historical_owner),
        billing_owner=historical_owner,
        input_data={"historical": True},
    )
    workspace = create_workspace(historical_owner, "Historical opt-in")
    Membership.objects.create(workspace=workspace, user=users["admin"], role="admin")
    url = f"/api/v1/runs/{historical_run.pk}/"
    assert client_for(historical_owner, workspace).get(url).status_code == 200
    assert client_for(users["admin"], workspace).get(url).status_code == 404


def test_trial_workflow_capacity_blocks_extra_definition_but_allows_existing_update(tenants):
    users, workspace, _ = tenants
    client = client_for(users["admin"], workspace)
    body = {"name": "Pilot", "nodes": [{"id": "approval", "kind": "hitl_approval"}], "edges": []}
    response = client.post("/api/v1/workflows/", body, format="json")
    assert response.status_code == 201, response.data
    blocked = client.post("/api/v1/workflows/", {**body, "name": "Extra"}, format="json")
    assert blocked.status_code == 409
    assert blocked.data["code"] == "trial_workflow_limit"
    assert (
        client.patch(
            f"/api/v1/workflows/{response.data['id']}/", {"name": "Updated pilot"}, format="json"
        ).status_code
        == 200
    )
