"""The dedicated inbox enforces both tenant context and existing reviewer grants."""

from types import SimpleNamespace

import pytest
from django.contrib.auth import get_user_model
from django.core import signing
from rest_framework.test import APIClient

from src.runs.models import OutboxMessage, WorkflowRun
from src.saas.models import Membership, SaasRunScope
from src.saas.services import close_workspace, create_workspace
from src.triage.models import TriageAssignment, TriageMembership, TriageTeam
from src.workflows.models import Workflow

pytestmark = pytest.mark.django_db(transaction=True)
BASE = "/console/api/triage/runs/"
CLASSIFICATION = {"category": "Facturación", "reason": "La consulta trata de una factura."}
CONFIRMATION = {"approved": True, "category": "Facturación", "note": "Confirmado"}


def ticket(owner, workspace, operator, *, suffix="A", workflow=None, team=None):
    workflow = workflow or Workflow.objects.create(
        owner=owner,
        name=f"Private triage {suffix}",
        nodes=[{"id": "approval", "kind": "hitl_approval"}],
        edges=[],
    )
    run = WorkflowRun.objects.create(
        workflow=workflow,
        billing_owner=owner,
        status="waiting_human",
        input_data={"ticket_id": f"ES-{suffix}", "text": f"Contenido privado de empresa {suffix}"},
        output_schema_snapshots={"classify": {"id": "ticket_classification", "version": 1}},
        checkpoint={
            "completed": ["classify"],
            "waiting": ["approval"],
            "context": {"nodes": {"classify": {"result": CLASSIFICATION}}},
        },
    )
    if workspace is not None:
        SaasRunScope.objects.create(run=run, workspace=workspace, owner=owner)
    team = team or TriageTeam.objects.create(owner=owner, name=f"Reviewers {suffix}")
    TriageMembership.objects.get_or_create(team=team, user=operator)
    TriageAssignment.objects.create(run=run, team=team, operator=operator, assigned_by=owner)
    return run, team


@pytest.fixture
def inbox(settings):
    settings.DEBUG = True
    settings.LOCAL_SAAS_ENABLED = True
    settings.DEMO_TRIAGE_ENABLED = True
    owner_a = get_user_model().objects.create_user(username="triage-workspace-owner-a")
    owner_b = get_user_model().objects.create_user(username="triage-workspace-owner-b")
    operator = get_user_model().objects.create_user(username="triage-workspace-operator")
    workspace_a = create_workspace(owner_a, "Empresa A")
    workspace_b = create_workspace(owner_b, "Empresa B")
    membership_a = Membership.objects.create(workspace=workspace_a, user=operator, role="operator")
    Membership.objects.create(workspace=workspace_b, user=operator, role="operator")
    run_a, team_a = ticket(owner_a, workspace_a, operator, suffix="A")
    run_b, _ = ticket(owner_b, workspace_b, operator, suffix="B")
    client = APIClient()
    client.force_login(operator)
    return SimpleNamespace(
        client=client,
        operator=operator,
        owner_a=owner_a,
        owner_b=owner_b,
        workspace_a=workspace_a,
        workspace_b=workspace_b,
        membership_a=membership_a,
        run_a=run_a,
        run_b=run_b,
        team_a=team_a,
    )


def selected_headers(workspace):
    return {"HTTP_X_WORKSPACE_ID": str(workspace.pk)}


def assert_private_ticket_absent(response, run):
    body = response.content.decode()
    assert run.input_data["text"] not in body
    assert run.input_data["ticket_id"] not in body


def test_revoked_workspace_membership_blocks_inbox_selected_and_confirmation(inbox):
    client = inbox.client
    headers = selected_headers(inbox.workspace_a)
    assert (
        client.get(BASE, **headers).json()["results"][0]["text"] == inbox.run_a.input_data["text"]
    )
    Membership.objects.filter(pk=inbox.membership_a.pk).update(active=False)
    # Keep both older triage grants active: they no longer suffice for this tenant.
    assert TriageMembership.objects.filter(
        team=inbox.team_a, user=inbox.operator, active=True
    ).exists()
    assert TriageAssignment.objects.filter(
        run=inbox.run_a, operator=inbox.operator, active=True
    ).exists()
    response = client.get(BASE, {"selected": str(inbox.run_a.pk)}, **headers)
    assert response.status_code == 403
    assert_private_ticket_absent(response, inbox.run_a)
    omitted = client.get(BASE, {"selected": str(inbox.run_a.pk)})
    assert omitted.status_code == 200
    assert omitted.json()["results"] == [] and omitted.json()["selected"] is None
    assert_private_ticket_absent(omitted, inbox.run_a)
    for context, status in ((headers, 403), ({}, 404)):
        rejected = client.post(
            f"{BASE}{inbox.run_a.pk}/confirm/", CONFIRMATION, format="json", **context
        )
        assert rejected.status_code == status
        assert_private_ticket_absent(rejected, inbox.run_a)
    assert not OutboxMessage.objects.exists()


def test_selected_workspace_filters_mixed_queue_and_selected_ticket(inbox):
    for selected_workspace, expected, foreign in (
        (inbox.workspace_a, inbox.run_a, inbox.run_b),
        (inbox.workspace_b, inbox.run_b, inbox.run_a),
    ):
        headers = selected_headers(selected_workspace)
        response = inbox.client.get(BASE, {"selected": str(foreign.pk)}, **headers)
        assert response.status_code == 200
        assert [row["id"] for row in response.json()["results"]] == [str(expected.pk)]
        assert response.json()["selected"] is None
        assert_private_ticket_absent(response, foreign)
        denied = inbox.client.post(
            f"{BASE}{foreign.pk}/confirm/", CONFIRMATION, format="json", **headers
        )
        assert denied.status_code == 404
        assert_private_ticket_absent(denied, foreign)
    assert not OutboxMessage.objects.exists()


def test_workspace_context_is_required_for_managed_shared_inbox(inbox):
    response = inbox.client.get(BASE)
    assert response.status_code == 200 and response.json()["results"] == []
    assert_private_ticket_absent(response, inbox.run_a)
    assert_private_ticket_absent(response, inbox.run_b)
    assert (
        inbox.client.post(
            f"{BASE}{inbox.run_a.pk}/confirm/", CONFIRMATION, format="json"
        ).status_code
        == 404
    )
    assert not OutboxMessage.objects.exists()


@pytest.mark.parametrize("enabled", [True, False])
def test_malformed_workspace_is_rejected_before_inbox_or_confirmation(inbox, settings, enabled):
    settings.DEMO_TRIAGE_ENABLED = enabled
    headers = {"HTTP_X_WORKSPACE_ID": "malformed"}
    for response in (
        inbox.client.get(BASE, **headers),
        inbox.client.post(
            f"{BASE}{inbox.run_a.pk}/confirm/", CONFIRMATION, format="json", **headers
        ),
    ):
        assert response.status_code == 400
        assert_private_ticket_absent(response, inbox.run_a)
    assert not OutboxMessage.objects.exists()


def test_changing_workspace_role_to_billing_does_not_retain_review_access(inbox):
    Membership.objects.filter(pk=inbox.membership_a.pk).update(role="billing")
    headers = selected_headers(inbox.workspace_a)
    assert inbox.client.get(BASE, **headers).status_code == 403
    assert (
        inbox.client.post(
            f"{BASE}{inbox.run_a.pk}/confirm/", CONFIRMATION, format="json", **headers
        ).status_code
        == 403
    )
    assert not OutboxMessage.objects.exists()


def test_managed_inbox_rejects_new_run_without_immutable_scope(inbox):
    unscoped, _ = ticket(inbox.owner_a, None, inbox.operator, suffix="unscoped")
    headers = selected_headers(inbox.workspace_a)
    response = inbox.client.get(BASE, {"selected": str(unscoped.pk)}, **headers)
    assert response.status_code == 200
    assert response.json()["selected"] is None
    assert_private_ticket_absent(response, unscoped)
    assert (
        inbox.client.post(
            f"{BASE}{unscoped.pk}/confirm/", CONFIRMATION, format="json", **headers
        ).status_code
        == 404
    )


def test_closed_workspace_keeps_history_readable_but_confirmation_cannot_queue(inbox, settings):
    close_workspace(inbox.owner_a, inbox.workspace_a)
    headers = selected_headers(inbox.workspace_a)
    response = inbox.client.get(BASE, **headers)
    assert response.status_code == 200 and response.json()["results"][0]["id"] == str(
        inbox.run_a.pk
    )
    assert (
        inbox.client.post(
            f"{BASE}{inbox.run_a.pk}/confirm/", CONFIRMATION, format="json", **headers
        ).status_code
        == 403
    )
    settings.LOCAL_SAAS_ENABLED = False
    assert inbox.client.get(BASE, **headers).status_code == 200
    assert not OutboxMessage.objects.exists()


def test_pagination_cursor_is_bound_to_workspace_even_for_same_operator(inbox):
    ticket(
        inbox.owner_a,
        inbox.workspace_a,
        inbox.operator,
        suffix="A-2",
        workflow=inbox.run_a.workflow,
        team=inbox.team_a,
    )
    cursor = inbox.client.get(BASE, {"limit": 1}, **selected_headers(inbox.workspace_a)).json()[
        "next_cursor"
    ]
    assert cursor is not None
    response = inbox.client.get(BASE, {"cursor": cursor}, **selected_headers(inbox.workspace_b))
    assert response.status_code == 400
    assert_private_ticket_absent(response, inbox.run_b)


def test_legacy_unenrolled_reviewer_and_pre_upgrade_cursor_remain_supported(inbox):
    legacy_owner = get_user_model().objects.create_user(username="legacy-triage-owner")
    legacy, _ = ticket(legacy_owner, None, inbox.operator, suffix="legacy")
    response = inbox.client.get(BASE)
    assert response.status_code == 200
    assert [row["id"] for row in response.json()["results"]] == [str(legacy.pk)]
    old_cursor = signing.dumps(
        {
            "user": str(inbox.operator.pk),
            "scope": "queue",
            "time": legacy.created_at.isoformat(),
            "id": str(legacy.pk),
        },
        salt="triage-inbox-v1",
    )
    assert inbox.client.get(BASE, {"cursor": old_cursor}).status_code == 200
    assert (
        inbox.client.get(
            BASE, {"cursor": old_cursor}, **selected_headers(inbox.workspace_a)
        ).status_code
        == 400
    )
    # The old triage-only grant still authorizes the legacy confirmation path.
    accepted = inbox.client.post(f"{BASE}{legacy.pk}/confirm/", CONFIRMATION, format="json")
    assert accepted.status_code == 202, accepted.data
    assert OutboxMessage.objects.filter(run=legacy).count() == 1
