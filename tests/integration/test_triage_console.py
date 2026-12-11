"""The triage inbox exposes typed decisions and queues explicit owner approvals."""

import json
import uuid
from types import SimpleNamespace

import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from rest_framework.authtoken.models import Token

from src.runs.models import OutboxMessage, RunEvent, WorkflowRun
from src.triage.access import MANUAL_HANDOFF_EVENT
from src.triage.models import TriageReceipt
from src.triage.schemas import CATEGORIES
from src.workflows.models import Workflow

pytestmark = pytest.mark.django_db(transaction=True)

CLASSIFICATION = {"category": "Facturación", "reason": "La consulta trata de una factura."}
CONFIRMATION = {"approved": True, "category": "Acceso", "note": "Revisado por una persona."}
BASE = "/console/api/triage/runs/"


@pytest.fixture
def console(settings):
    settings.DEMO_TRIAGE_ENABLED = True
    owner = get_user_model().objects.create_user(username="triage-owner")
    other = get_user_model().objects.create_user(username="triage-other")
    workflow = Workflow.objects.create(
        owner=owner,
        name="Spanish ticket triage",
        nodes=[{"id": "approval", "kind": "hitl_approval"}],
        edges=[],
    )
    client = Client(enforce_csrf_checks=True)
    client.force_login(owner)
    csrf = client.get("/console/api/session/").json()["csrf_token"]
    return SimpleNamespace(owner=owner, other=other, workflow=workflow, client=client, csrf=csrf)


def make_run(console, **overrides):
    values = {
        "workflow": console.workflow,
        "billing_owner": console.owner,
        "status": "waiting_human",
        "input_data": {
            "ticket_id": "TK-42",
            "subject": "Factura",
            "text": "Me cobraron dos veces.",
        },
        "output_schema_snapshots": {"classify": {"id": "ticket_classification", "version": 1}},
        "checkpoint": {
            "completed": ["classify"],
            "waiting": ["approval"],
            "context": {"nodes": {"classify": {"result": CLASSIFICATION}}},
        },
    }
    values.update(overrides)
    return WorkflowRun.objects.create(**values)


def receipt_for(run, **overrides):
    values = {
        "idempotency_key": f"{run.pk}:save_ticket:tool",
        "run_id": run.pk,
        "workflow_id": run.workflow_id,
        "node_id": "save_ticket",
        "ticket_id": run.input_data["ticket_id"],
        "category": "Acceso",
        "payload": {"private": "private-destination-payload"},
        "payload_hash": "a" * 64,
    }
    values.update(overrides)
    return TriageReceipt.objects.create(**values)


def confirm(console, run, value=None, csrf=None, **headers):
    return console.client.post(
        f"{BASE}{run.pk}/confirm/",
        data=json.dumps(CONFIRMATION if value is None else value),
        content_type="application/json",
        HTTP_X_CSRFTOKEN=console.csrf if csrf is None else csrf,
        **headers,
    )


def exhausted_run(console, *, version=2, will_retry=False, **overrides):
    values = {
        "status": "failed",
        "checkpoint": {"error": "private-invalid-provider-output"},
        "output_schema_snapshots": {
            "classify": {"id": "ticket_classification", "version": version}
        },
    }
    run = make_run(console, **(values | overrides))
    RunEvent.objects.create(
        run=run,
        sequence=1,
        event_type="output_validation_failed",
        payload={
            "node_id": "classify",
            "repair_count": 2,
            "will_retry": will_retry,
            "issues": [{"code": "invalid_output", "path": ["private-invalid-provider-output"]}],
        },
    )
    return run


def manual_handoff(console, run, *, value=None, csrf=None):
    return console.client.post(
        f"{BASE}{run.pk}/manual-review/",
        data=json.dumps({} if value is None else value),
        content_type="application/json",
        HTTP_X_CSRFTOKEN=console.csrf if csrf is None else csrf,
    )


def test_manual_queue_paginates_only_exhausted_v2_classification_failures(console):
    first, second = exhausted_run(console), exhausted_run(console)
    exhausted_run(console, version=1)
    exhausted_run(console, will_retry=True)
    exhausted_run(console, status="running")
    make_run(
        console,
        status="failed",
        output_schema_snapshots={"classify": {"id": "ticket_classification", "version": 2}},
    )
    params = {"scope": "manual", "limit": "1"}
    response = console.client.get(BASE, params)
    body = response.json()
    assert [row["id"] for row in body["results"]] == [str(first.pk)]
    assert body["results"][0]["classification_failure"] == "invalid_structured_output"
    assert body["results"][0]["manual_review"] is None
    assert body["results"][0]["classification"] is None
    assert body["results"][0]["waiting_for_approval"] is False
    assert "private-invalid-provider-output" not in response.content.decode()
    next_page = console.client.get(BASE, params | {"cursor": body["next_cursor"]}).json()
    assert [row["id"] for row in next_page["results"]] == [str(second.pk)]
    assert console.client.get(BASE, {"cursor": body["next_cursor"]}).status_code == 400
    assert console.client.get(BASE).json()["results"] == []


def test_manual_handoff_is_idempotent_and_keeps_terminal_run_without_writing(console):
    run = exhausted_run(console)
    checkpoint = run.checkpoint
    assert manual_handoff(console, run, csrf="").status_code == 403
    assert manual_handoff(console, run, value={"action": "approve"}).status_code == 422
    assert manual_handoff(console, make_run(console)).status_code == 409

    response = manual_handoff(console, run)
    assert response.status_code == 200
    review = response.json()["manual_review"]
    assert review["action"] == "handoff"
    assert manual_handoff(console, run).json() == response.json()
    event = RunEvent.objects.get(run=run, event_type=MANUAL_HANDOFF_EVENT)
    assert event.payload == {"action": "handoff", "actor_id": console.owner.pk}
    assert event.context_snapshot is None
    run.refresh_from_db()
    assert run.status == "failed" and run.checkpoint == checkpoint
    assert not TriageReceipt.objects.exists() and not OutboxMessage.objects.exists()

    body = console.client.get(BASE, {"scope": "manual", "selected": str(run.pk)}).json()
    assert body["results"] == []
    assert body["selected"]["manual_review"] == review
    history = console.client.get(BASE, {"scope": "history"}).json()["results"]
    assert [row["manual_review"] for row in history] == [review]


def test_manual_handoff_requires_current_assignment(console):
    from src.triage.access import assign_run, create_team, set_membership

    run = exhausted_run(console)
    team = create_team(console.owner, "Review")
    set_membership(console.owner, team.pk, console.other, active=True)
    console.client.force_login(console.other)
    console.csrf = console.client.get("/console/api/session/").json()["csrf_token"]
    assert manual_handoff(console, run).status_code == 404
    assignment = assign_run(console.owner, run.pk, team.pk, console.other)
    assert console.client.get(BASE, {"scope": "manual"}).json()["results"][0]["id"] == str(run.pk)
    assignment.active = False
    assignment.save(update_fields=["active"])
    assert manual_handoff(console, run).status_code == 404
    assign_run(console.owner, run.pk, team.pk, console.other)
    assert manual_handoff(console, run).status_code == 200
    event = RunEvent.objects.get(run=run, event_type=MANUAL_HANDOFF_EVENT)
    assert event.payload["actor_id"] == console.other.pk


def test_inbox_exposes_only_typed_public_fields_and_no_private_state(console):
    secret = "private-checkpoint-or-provider-value"
    run = make_run(console, execution_token=uuid.uuid4())
    run.checkpoint["context"]["private"] = secret
    run.output_data = {"private": secret}
    run.save()
    response = console.client.get(BASE)
    assert response.status_code == 200 and "no-store" in response["Cache-Control"]
    body = response.json()
    assert body["enabled"] is True and body["categories"] == list(CATEGORIES)
    assert len(body["results"]) == 1
    row = body["results"][0]
    assert set(row) == {
        "id",
        "status",
        "schema_version",
        "waiting_since",
        "ticket_id",
        "text",
        "classification",
        "confirmation",
        "review_actor",
        "waiting_for_approval",
        "created_at",
        "updated_at",
        "receipt",
    }
    assert row["id"] == str(run.pk) and row["ticket_id"] == "TK-42"
    assert row["text"] == "Me cobraron dos veces."
    assert row["classification"] == CLASSIFICATION and row["confirmation"] is None
    assert row["waiting_for_approval"] is True and row["receipt"] is None
    assert secret not in response.content.decode()
    assert "checkpoint" not in row and "execution_token" not in row
    assert not OutboxMessage.objects.exists() and not TriageReceipt.objects.exists()


@pytest.mark.parametrize(
    "checkpoint",
    [
        [],
        {"completed": "classify", "context": {"nodes": {"classify": {"result": CLASSIFICATION}}}},
        {"completed": ["classify"], "context": []},
        {"completed": ["classify"], "context": {"nodes": []}},
        {
            "completed": ["classify"],
            "context": {"nodes": {"classify": {"result": {**CLASSIFICATION, "private": "secret"}}}},
        },
    ],
)
def test_inbox_handles_missing_or_unexpected_checkpoint_shapes_without_exposing_them(
    console, checkpoint
):
    make_run(console, checkpoint=checkpoint, input_data=[])
    response = console.client.get(BASE)
    assert response.status_code == 200
    row = response.json()["results"][0]
    assert row["ticket_id"] == row["text"] == ""
    assert row["classification"] is row["confirmation"] is None
    assert row["waiting_for_approval"] is False
    assert "secret" not in response.content.decode()


@pytest.mark.parametrize("staff", [False, True])
def test_inbox_and_confirmation_remain_strictly_owner_scoped_even_for_staff(console, staff):
    console.owner.is_staff = staff
    console.owner.save(update_fields=["is_staff"])
    own = make_run(console)
    foreign_workflow = Workflow.objects.create(
        owner=console.other,
        name="Foreign triage",
        nodes=console.workflow.nodes,
        edges=console.workflow.edges,
    )
    foreign = make_run(console, workflow=foreign_workflow, billing_owner=console.other)
    receipt_for(foreign)
    body = console.client.get(BASE).json()
    assert [row["id"] for row in body["results"]] == [str(own.pk)]
    assert body["results"][0]["receipt"] is None
    assert confirm(console, foreign).status_code == 404
    assert not OutboxMessage.objects.exists()


def test_inbox_uses_frozen_schema_identity_and_oldest_first_pages(console):
    first = make_run(console)
    for _ in range(50):
        latest = make_run(console)
    make_run(console, output_schema_snapshots={})
    make_run(console, output_schema_snapshots={"classify": {"id": "review_decision", "version": 1}})
    make_run(
        console, output_schema_snapshots={"classify": {"id": "ticket_classification", "version": 3}}
    )
    console.workflow.name = "Renamed after this run was created"
    console.workflow.save(update_fields=["name"])
    rows = console.client.get(BASE).json()["results"]
    assert len(rows) == 50 and rows[0]["id"] == str(first.pk)
    assert str(latest.pk) not in {row["id"] for row in rows}
    assert console.client.get(BASE).json()["next_cursor"]


def test_confirm_queues_the_explicit_approval_with_corrected_category_and_no_destination_write(
    console,
):
    run = make_run(console)
    assert not OutboxMessage.objects.exists() and not TriageReceipt.objects.exists()
    response = confirm(console, run, HTTP_IDEMPOTENCY_KEY="confirm-42")
    assert response.status_code == 202
    assert response.json() == {"run_id": str(run.pk), "status": "queued"}
    command = OutboxMessage.objects.get(run=run)
    assert command.topic == "resume_workflow"
    assert command.payload["human_input"] == {"node_id": "approval", "input": CONFIRMATION}
    assert not TriageReceipt.objects.exists()
    row = console.client.get(BASE).json()["results"][0]
    assert row["classification"] == CLASSIFICATION and row["confirmation"] == CONFIRMATION
    assert row["waiting_for_approval"] is False and row["receipt"] is None


@pytest.mark.parametrize("status", ["pending", "processing"])
def test_pending_approval_commands_hide_the_approval_action(console, status):
    run = make_run(console)
    OutboxMessage.objects.create(
        run=run,
        topic="resume_workflow",
        status=status,
        payload={"human_input": {"node_id": "approval", "input": CONFIRMATION}},
    )
    row = console.client.get(BASE).json()["results"][0]
    assert row["waiting_for_approval"] is False and row["confirmation"] == CONFIRMATION


def test_saved_confirmation_and_receipt_are_visible_without_destination_payload(console):
    run = make_run(console, status="completed")
    run.checkpoint["completed"].extend(["approval", "approved", "save_ticket"])
    run.checkpoint["waiting"] = []
    run.checkpoint["context"]["nodes"]["approval"] = {"result": CONFIRMATION}
    run.save()
    receipt = receipt_for(run)
    response = console.client.get(BASE, {"scope": "history"})
    row = response.json()["results"][0]
    assert row["confirmation"] == CONFIRMATION and row["receipt"] == receipt.as_receipt()
    assert row["waiting_for_approval"] is False
    assert "private-destination-payload" not in response.content.decode()


@pytest.mark.parametrize(
    "value",
    [
        {"approved": False, "category": "Acceso"},
        {"approved": "true", "category": "Acceso"},
        {"approved": 1, "category": "Acceso"},
        {"category": "Acceso"},
        {"approved": True, "category": "Billing"},
        {"approved": True, "category": "Acceso", "note": "x" * 1001},
        {"approved": True, "category": "Acceso", "execution_token": "forged"},
        {"approved": True, "category": "Acceso", "node_id": "save_ticket"},
    ],
)
def test_confirmation_requires_strict_positive_approval_and_the_exact_contract(console, value):
    response = confirm(console, make_run(console), value)
    assert response.status_code == 422 and response.json() == {"code": "invalid_command"}
    assert not OutboxMessage.objects.exists() and not TriageReceipt.objects.exists()


@pytest.mark.parametrize(
    "completed,classification", [([], CLASSIFICATION), (["classify"], {"category": "Acceso"})]
)
def test_confirmation_requires_a_completed_valid_classification(console, completed, classification):
    run = make_run(
        console,
        checkpoint={
            "completed": completed,
            "waiting": ["approval"],
            "context": {"nodes": {"classify": {"result": classification}}},
        },
    )
    assert confirm(console, run).status_code == 409
    row = console.client.get(BASE).json()["results"][0]
    assert row["classification"] is None and row["waiting_for_approval"] is False
    assert not OutboxMessage.objects.exists() and not TriageReceipt.objects.exists()


def test_confirmation_retries_stay_idempotent_after_completion_and_reject_changed_data(console):
    run = make_run(console)
    first = confirm(console, run, HTTP_IDEMPOTENCY_KEY="durable-confirmation")
    assert first.status_code == 202
    run.status = "completed"
    run.checkpoint["waiting"] = []
    run.checkpoint["context"]["nodes"]["approval"] = {"result": CONFIRMATION}
    run.save()
    OutboxMessage.objects.filter(run=run).update(status="completed")
    retry = confirm(console, run, HTTP_IDEMPOTENCY_KEY="durable-confirmation")
    assert retry.status_code == 202 and retry.json() == first.json()
    changed = confirm(
        console,
        run,
        {**CONFIRMATION, "category": "Otros"},
        HTTP_IDEMPOTENCY_KEY="durable-confirmation",
    )
    assert changed.status_code == 409 and changed.json() == {"code": "command_rejected"}
    assert OutboxMessage.objects.filter(run=run).count() == 1
    assert not TriageReceipt.objects.exists()


def test_confirmation_rejects_nontriage_runs_and_invalid_idempotency_keys(console):
    ordinary = make_run(console, output_schema_snapshots={})
    assert confirm(console, ordinary).status_code == 404
    run = make_run(console)
    response = confirm(console, run, HTTP_IDEMPOTENCY_KEY="x" * 129)
    assert response.status_code == 400 and response.json() == {"code": "invalid_idempotency_key"}
    assert not OutboxMessage.objects.exists()


def test_triage_uses_existing_session_and_csrf_guards_without_token_fallback(console):
    run = make_run(console)
    anonymous = Client(enforce_csrf_checks=True)
    assert anonymous.get(BASE).status_code == 401
    token = Token.objects.create(user=console.owner)
    assert anonymous.get(BASE, HTTP_AUTHORIZATION=f"Token {token.key}").status_code == 401
    assert confirm(console, run, csrf="").status_code == 403
    assert not OutboxMessage.objects.exists() and not TriageReceipt.objects.exists()


def test_disabled_demo_has_an_empty_inbox_and_no_confirmation_route(console, settings):
    run = make_run(console)
    settings.DEMO_TRIAGE_ENABLED = False
    response = console.client.get(BASE)
    assert response.status_code == 200
    assert response.json() == {"enabled": False, "categories": list(CATEGORIES), "results": []}
    assert confirm(console, run).status_code == 404
    assert not OutboxMessage.objects.exists() and not TriageReceipt.objects.exists()


def test_old_waiting_ticket_is_not_buried_by_fifty_completed_runs(console):
    waiting = make_run(console)
    completed = [make_run(console, status="completed") for _ in range(50)]
    inbox = console.client.get(BASE).json()
    assert inbox["scope"] == "queue"
    assert [row["id"] for row in inbox["results"]] == [str(waiting.pk)]
    history = console.client.get(BASE, {"scope": "history"}).json()
    assert {row["id"] for row in history["results"]} == {str(run.pk) for run in completed}
    assert str(waiting.pk) not in {row["id"] for row in history["results"]}


def test_cursor_pages_have_no_missing_or_repeated_runs_with_timestamp_ties(console):
    from django.utils import timezone

    from src.runs.models import RunEvent

    runs = [make_run(console) for _ in range(23)]
    same_time = timezone.now()
    for run in runs:
        event = RunEvent.objects.create(
            run=run, sequence=1, event_type="status_changed", payload={"status": "waiting_human"}
        )
        RunEvent.objects.filter(pk=event.pk).update(created_at=same_time)
    seen = []
    params = {"limit": "4"}
    while True:
        response = console.client.get(BASE, params)
        assert response.status_code == 200
        body = response.json()
        seen.extend(row["id"] for row in body["results"])
        if body["next_cursor"] is None:
            break
        params["cursor"] = body["next_cursor"]
    assert seen == sorted(str(run.pk) for run in runs)
    assert len(seen) == len(set(seen)) == 23


def test_wait_order_uses_recorded_wait_entry_not_mutable_updated_time(console):
    from datetime import timedelta

    from django.utils import timezone

    from src.runs.models import RunEvent

    first = make_run(console)
    second = make_run(console)
    now = timezone.now()
    for run, waiting_at in [(first, now), (second, now - timedelta(hours=1))]:
        event = RunEvent.objects.create(
            run=run, sequence=1, event_type="status_changed", payload={"status": "waiting_human"}
        )
        RunEvent.objects.filter(pk=event.pk).update(created_at=waiting_at)
    WorkflowRun.objects.filter(pk=second.pk).update(updated_at=now + timedelta(hours=5))
    rows = console.client.get(BASE).json()["results"]
    assert [row["id"] for row in rows] == [str(second.pk), str(first.pk)]
    assert rows[0]["waiting_since"] == (now - timedelta(hours=1)).isoformat()


def test_cursor_is_signed_and_bound_to_user_and_view(console):
    make_run(console)
    make_run(console)
    cursor = console.client.get(BASE, {"limit": 1}).json()["next_cursor"]
    assert console.client.get(BASE, {"scope": "history", "cursor": cursor}).status_code == 400
    assert console.client.get(BASE, {"cursor": cursor[:-1] + "!"}).status_code == 400
    console.client.force_login(console.other)
    assert console.client.get(BASE, {"cursor": cursor}).status_code == 400


@pytest.mark.parametrize(
    "params",
    [
        {"scope": "all"},
        {"scope": "other-owner"},
        {"limit": "0"},
        {"limit": "101"},
        {"limit": "-1"},
        {"limit": "1.5"},
        {"limit": "١"},
        {"cursor": "x" * 2049},
        {"selected": "not-a-uuid"},
    ],
)
def test_queue_rejects_unknown_or_unbounded_pagination(console, params):
    make_run(console)
    assert console.client.get(BASE, params).status_code == 400


def test_selected_receipt_remains_visible_after_leaving_queue_but_foreign_selection_is_hidden(
    console,
):
    run = make_run(console, status="completed")
    receipt = receipt_for(run)
    body = console.client.get(BASE, {"selected": str(run.pk)}).json()
    assert body["results"] == []
    assert body["selected"]["receipt"] == receipt.as_receipt()
    console.client.force_login(console.other)
    body = console.client.get(BASE, {"selected": str(run.pk)}).json()
    assert body["results"] == [] and body["selected"] is None


def _reviewer(console):
    from src.triage.access import assign_run, create_team, set_membership

    team = create_team(console.owner, "Equipo de soporte")
    set_membership(console.owner, team.pk, console.other, active=True)
    run = make_run(console)
    assignment = assign_run(console.owner, run.pk, team.pk, console.other)
    console.client.force_login(console.other)
    console.csrf = console.client.get("/console/api/session/").json()["csrf_token"]
    return run, team, assignment


def test_explicit_membership_and_assignment_delegate_only_one_triage_run(console):
    from src.triage.models import TriageReviewDecision

    unassigned = make_run(console)
    run, _team, assignment = _reviewer(console)
    rows = console.client.get(BASE).json()["results"]
    assert [row["id"] for row in rows] == [str(run.pk)]
    assert confirm(console, unassigned).status_code == 404
    assert confirm(console, run).status_code == 202
    decision = TriageReviewDecision.objects.get(run_id=run.pk)
    command = OutboxMessage.objects.get(run=run)
    assert decision.actor_id == console.other.pk
    assert decision.assignment_id == assignment.pk
    assert decision.owner_id == console.owner.pk
    assert decision.command_id == command.pk
    assert command.payload["triage_decision_id"] == str(decision.pk)
    assert decision.input_hash and "Revisado" not in decision.input_hash


def test_revoked_membership_hides_run_and_rejects_new_decision(console):
    from src.triage.access import set_membership

    run, team, _assignment = _reviewer(console)
    set_membership(console.owner, team.pk, console.other, active=False)
    assert console.client.get(BASE).json()["results"] == []
    assert confirm(console, run).status_code == 404
    assert not OutboxMessage.objects.exists()


def test_membership_without_assignment_and_foreign_team_bindings_grant_nothing(console):
    from src.triage.access import create_team, set_membership
    from src.triage.models import TriageAssignment

    run = make_run(console)
    team = create_team(console.other, "Foreign")
    set_membership(console.other, team.pk, console.other, active=True)
    console.client.force_login(console.other)
    assert console.client.get(BASE).json()["results"] == []
    # Even a malformed privileged import cannot cross the owner boundary.
    TriageAssignment.objects.create(
        run=run, team=team, operator=console.other, assigned_by=console.other
    )
    assert console.client.get(BASE).json()["results"] == []
    assert confirm(console, run).status_code == 404


@pytest.mark.parametrize("change", ["membership", "inactive_user", "inactive_owner", "assignment"])
def test_worker_rechecks_queued_operator_and_revocation_causes_no_resume_or_write(
    console, monkeypatch, change
):
    from unittest.mock import AsyncMock

    from asgiref.sync import async_to_sync

    from src.runs.executor import WorkflowExecutor
    from src.runs.management.commands.runworker import executor_handler
    from src.runs.outbox import OutboxWorker
    from src.triage.access import assign_run, set_membership

    run, team, _assignment = _reviewer(console)
    assert confirm(console, run).status_code == 202
    if change == "membership":
        set_membership(console.owner, team.pk, console.other, active=False)
    elif change == "inactive_user":
        console.other.is_active = False
        console.other.save(update_fields=["is_active"])
    elif change == "inactive_owner":
        console.owner.is_active = False
        console.owner.save(update_fields=["is_active"])
    else:
        assign_run(console.owner, run.pk, team.pk)
    resume = AsyncMock()
    monkeypatch.setattr(WorkflowExecutor, "resume", resume)
    assert (
        async_to_sync(OutboxWorker.process_next_batch)(
            executor_handler, batch_size=1, run_ids=[run.pk]
        )
        == 1
    )
    resume.assert_not_awaited()
    run.refresh_from_db()
    assert run.status == "waiting_human"
    assert OutboxMessage.objects.get(run=run).status == "completed"
    assert run.event_records.filter(event_type="triage_review_revoked").count() == 1
    assert not TriageReceipt.objects.exists()
    if change != "inactive_owner":
        console.client.force_login(console.owner)
        row = console.client.get(BASE).json()["results"][0]
        assert row["waiting_for_approval"] is True
        assert row["confirmation"] is None and row["review_actor"]["revoked"] is True


def test_live_team_decision_reaches_worker_and_audit_is_append_only(console, monkeypatch):
    from unittest.mock import AsyncMock

    from asgiref.sync import async_to_sync

    from src.runs.executor import WorkflowExecutor
    from src.runs.management.commands.runworker import executor_handler
    from src.runs.outbox import OutboxWorker
    from src.triage.models import TriageReviewDecision

    run, _team, _assignment = _reviewer(console)
    assert confirm(console, run, HTTP_IDEMPOTENCY_KEY="reviewer-key").status_code == 202
    assert confirm(console, run, HTTP_IDEMPOTENCY_KEY="reviewer-key").status_code == 202
    decision = TriageReviewDecision.objects.get(run_id=run.pk)
    resume = AsyncMock()
    monkeypatch.setattr(WorkflowExecutor, "resume", resume)
    assert (
        async_to_sync(OutboxWorker.process_next_batch)(
            executor_handler, batch_size=1, run_ids=[run.pk]
        )
        == 1
    )
    resume.assert_awaited_once_with({"node_id": "approval", "input": CONFIRMATION})
    with pytest.raises(ValueError, match="append-only"):
        TriageReviewDecision.objects.filter(pk=decision.pk).update(actor=console.owner)
    with pytest.raises(ValueError, match="append-only"):
        decision.save()
    with pytest.raises(ValueError, match="append-only"):
        decision.delete()


def test_changed_queued_input_cannot_reuse_review_authorization(console, monkeypatch):
    from unittest.mock import AsyncMock

    from asgiref.sync import async_to_sync

    from src.runs.executor import WorkflowExecutor
    from src.runs.management.commands.runworker import executor_handler
    from src.triage.access import authorize_queued_decision

    run, _team, _assignment = _reviewer(console)
    assert confirm(console, run).status_code == 202
    payload = OutboxMessage.objects.get(run=run).payload
    payload["human_input"]["input"]["category"] = "Otros"
    with pytest.raises(ValueError, match="does not match"):
        async_to_sync(authorize_queued_decision)(run.pk, payload)
    resume = AsyncMock()
    monkeypatch.setattr(WorkflowExecutor, "resume", resume)
    with pytest.raises(ValueError):
        async_to_sync(executor_handler)("resume_workflow", payload, uuid.uuid4())
    resume.assert_not_awaited()
    assert not TriageReceipt.objects.exists()


def test_operator_cannot_grant_membership_or_assign_foreign_owned_runs(console):
    from django.core.exceptions import ObjectDoesNotExist

    from src.triage.access import assign_run, set_membership

    run, team, _assignment = _reviewer(console)
    with pytest.raises(ObjectDoesNotExist):
        set_membership(console.other, team.pk, console.other, active=True)
    with pytest.raises(ObjectDoesNotExist):
        assign_run(console.other, run.pk, team.pk)


def test_different_concurrent_operator_decisions_accept_one_transition(console):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from asgiref.sync import async_to_sync
    from django.db import close_old_connections, connection

    from src.runs.services import enqueue_resume
    from src.triage.models import TriageReviewDecision

    if connection.vendor != "postgresql":
        pytest.skip("Requires PostgreSQL row locks")
    run, _team, _assignment = _reviewer(console)
    barrier = Barrier(2)

    def decide(user_id, category):
        close_old_connections()
        user = get_user_model().objects.get(pk=user_id)
        barrier.wait(timeout=10)
        try:
            async_to_sync(enqueue_resume)(
                run.pk,
                {"node_id": "approval", "input": {**CONFIRMATION, "category": category}},
                user,
            )
            return "accepted"
        except ValueError:
            return "rejected"
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                lambda args: decide(*args),
                [(console.owner.pk, "Acceso"), (console.other.pk, "Otros")],
            )
        )
    assert sorted(results) == ["accepted", "rejected"]
    assert OutboxMessage.objects.filter(run=run).count() == 1
    assert TriageReviewDecision.objects.filter(run_id=run.pk).count() == 1


@pytest.mark.parametrize("action", ["handoff", "reject"])
def test_v2_console_accepts_explicit_nonwrite_decisions_and_preserves_schema_version(
    console, action
):
    recommendation = {"outcome": "handoff", "category": None, "reason": "Información insuficiente."}
    run = make_run(
        console,
        output_schema_snapshots={"classify": {"id": "ticket_classification", "version": 2}},
        checkpoint={
            "completed": ["classify"],
            "waiting": ["approval"],
            "context": {"nodes": {"classify": {"result": recommendation}}},
        },
    )
    row = console.client.get(BASE).json()["results"][0]
    assert row["schema_version"] == 2 and row["classification"] == recommendation
    decision = {"action": action, "approved": False, "category": None, "note": "Revisión manual."}
    assert confirm(console, run, decision).status_code == 202
    assert OutboxMessage.objects.get(run=run).payload["human_input"]["input"] == decision
    assert not TriageReceipt.objects.exists()


def test_queued_decision_projects_actor_without_private_payload(console):
    run, _team, _assignment = _reviewer(console)
    assert confirm(console, run).status_code == 202
    row = console.client.get(BASE).json()["results"][0]
    assert row["review_actor"]["id"] == str(console.other.pk)
    assert row["review_actor"]["username"] == console.other.username
    assert set(row["review_actor"]) == {"id", "username", "submitted_at", "decision_id", "revoked"}
    event = run.event_records.get(event_type="triage_review_queued")
    assert event.payload["actor_id"] == console.other.pk
    assert "Revisado" not in json.dumps(event.payload)


def test_assignment_identity_and_actor_are_immutable_and_reassignment_preserves_history(console):
    from src.triage.access import assign_run
    from src.triage.models import TriageAssignment

    run, team, assignment = _reviewer(console)
    assignment.assigned_by = console.other
    with pytest.raises(ValueError, match="immutable"):
        assignment.save()
    with pytest.raises(ValueError, match="immutable"):
        TriageAssignment.objects.filter(pk=assignment.pk).update(operator=console.owner)
    replacement = assign_run(console.owner, run.pk, team.pk)
    assignment.refresh_from_db()
    assert assignment.active is False and assignment.assigned_by_id == console.owner.pk
    assert replacement.active is True and replacement.pk != assignment.pk
    assert TriageAssignment.objects.filter(run=run).count() == 2


def test_legacy_owner_command_stays_frozen_but_inactive_owner_cannot_resume(console):
    from asgiref.sync import async_to_sync

    from src.triage.access import authorize_queued_decision

    run = make_run(console)
    payload = {"run_id": str(run.pk), "human_input": {"node_id": "approval", "input": CONFIRMATION}}
    assert async_to_sync(authorize_queued_decision)(run.pk, payload) is True
    console.owner.is_active = False
    console.owner.save(update_fields=["is_active"])
    assert async_to_sync(authorize_queued_decision)(run.pk, payload) is False
    run.refresh_from_db()
    assert run.status == "waiting_human"
    assert run.output_schema_snapshots["classify"]["version"] == 1
    assert run.event_records.filter(event_type="triage_review_revoked").count() == 1


def test_privileged_access_command_grants_and_revokes_only_owned_resources(console):
    from io import StringIO

    from django.core.management import call_command
    from django.core.management.base import CommandError

    from src.triage.models import TriageAssignment, TriageMembership

    run = make_run(console)
    output = StringIO()
    call_command(
        "triage_access", "create-team", owner=console.owner.username, name="Soporte", stdout=output
    )
    team_id = json.loads(output.getvalue())["id"]
    call_command(
        "triage_access",
        "grant",
        owner=console.owner.username,
        team=uuid.UUID(team_id),
        user=console.other.username,
        stdout=StringIO(),
    )
    call_command(
        "triage_access",
        "assign",
        owner=console.owner.username,
        team=uuid.UUID(team_id),
        run_id=run.pk,
        user=console.other.username,
        stdout=StringIO(),
    )
    assert TriageAssignment.objects.get(run=run).operator_id == console.other.pk
    call_command(
        "triage_access",
        "revoke",
        owner=console.owner.username,
        team=uuid.UUID(team_id),
        user=console.other.username,
        stdout=StringIO(),
    )
    assert TriageMembership.objects.get(team_id=team_id).active is False
    with pytest.raises(CommandError, match="belonging to the active owner"):
        call_command(
            "triage_access",
            "grant",
            owner=console.other.username,
            team=uuid.UUID(team_id),
            user=console.other.username,
            stdout=StringIO(),
        )


def test_team_grant_cannot_resume_an_unrelated_approval_node(console):
    from asgiref.sync import async_to_sync
    from django.core.exceptions import ObjectDoesNotExist

    from src.runs.services import enqueue_resume

    run, _team, _assignment = _reviewer(console)
    run.checkpoint["waiting"].append("privileged_other_approval")
    run.save(update_fields=["checkpoint"])
    with pytest.raises(ObjectDoesNotExist):
        async_to_sync(enqueue_resume)(
            run.pk,
            {"node_id": "privileged_other_approval", "input": {"arbitrary": "action"}},
            console.other,
        )
    assert not OutboxMessage.objects.exists()


def test_direct_service_call_cannot_bypass_typed_triage_decision_validation(console):
    from asgiref.sync import async_to_sync
    from pydantic import ValidationError

    from src.runs.services import enqueue_resume

    run, _team, _assignment = _reviewer(console)
    with pytest.raises(ValidationError):
        async_to_sync(enqueue_resume)(
            run.pk,
            {
                "node_id": "approval",
                "input": {
                    "approved": True,
                    "category": "Acceso",
                    "target_url": "http://attacker.invalid",
                },
            },
            console.other,
        )
    assert not OutboxMessage.objects.exists()


def test_legacy_owner_false_decision_resumes_frozen_v1_graph_without_destination_write(
    console, monkeypatch
):
    """Compatibility proof uses a stored recommendation, not real inference."""
    from unittest.mock import AsyncMock

    from asgiref.sync import async_to_sync

    from src.agents.tool_registry import ToolRegistry
    from src.runs.management.commands.runworker import executor_handler
    from src.runs.outbox import OutboxWorker
    from src.runs.schemas import RunCheckpoint
    from src.runs.services import enqueue_resume
    from src.triage.schemas import ConfirmedCategoryV1

    tool = next(
        item for item in ToolRegistry.get_specs() if item.name == "save_ticket_classification"
    )
    workflow = Workflow.objects.create(
        owner=console.owner,
        name="Frozen legacy V1 false branch",
        nodes=[
            {
                "id": "classify",
                "kind": "llm_call",
                "agent_id": str(uuid.uuid4()),
                "output_schema": {"id": "ticket_classification", "version": 1},
            },
            {"id": "approval", "kind": "hitl_approval"},
            {
                "id": "approved",
                "kind": "condition",
                "config": {
                    "condition": {
                        "path": "nodes.approval.result.approved",
                        "op": "eq",
                        "value": True,
                    }
                },
            },
            {"id": "save_ticket", "kind": "tool_exec", "tool_id": str(tool.id)},
        ],
        edges=[
            {"source": "classify", "target": "approval"},
            {"source": "approval", "target": "approved"},
            {"source": "approved", "target": "save_ticket", "condition": True},
        ],
        output_node_id="save_ticket",
    )
    checkpoint = RunCheckpoint(
        completed=["classify"],
        waiting=["approval"],
        context={"nodes": {"classify": {"result": CLASSIFICATION}}},
        node_states={"classify": {"done": True, "result": CLASSIFICATION}},
    )
    run = make_run(
        console,
        workflow=workflow,
        workflow_snapshot=workflow.to_spec().model_dump(mode="json"),
        checkpoint=checkpoint.model_dump(mode="json"),
    )
    rejection = {"approved": False, "category": "Acceso", "note": "Legacy explicit rejection"}
    send = AsyncMock(side_effect=AssertionError("A false approval cannot reach the destination"))
    monkeypatch.setattr("src.triage.tools._send_submission", send)
    async_to_sync(enqueue_resume)(
        run.pk,
        {"node_id": "approval", "input": rejection},
        console.owner,
    )
    assert (
        async_to_sync(OutboxWorker.process_next_batch)(
            executor_handler,
            batch_size=1,
            run_ids=[run.pk],
        )
        == 1
    )
    run.refresh_from_db()
    assert run.status == "completed"
    assert run.checkpoint["human_inputs"]["approval"] == rejection
    assert run.checkpoint["human_inputs"]["approval"]["approved"] is False
    assert "save_ticket" in run.checkpoint["skipped"]
    assert run.output_schema_snapshots["classify"]["version"] == 1
    assert not TriageReceipt.objects.filter(run_id=run.pk).exists()
    send.assert_not_awaited()
    # Compatibility does not broaden the positive confirmation contract.
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        ConfirmedCategoryV1.model_validate(rejection)


@pytest.mark.parametrize("approved", ["false", 0, "true", 1])
def test_legacy_owner_rejection_does_not_coerce_boolean_like_values(console, approved):
    from asgiref.sync import async_to_sync
    from pydantic import ValidationError

    from src.runs.services import enqueue_resume

    run = make_run(console)
    with pytest.raises(ValidationError):
        async_to_sync(enqueue_resume)(
            run.pk,
            {"node_id": "approval", "input": {"approved": approved, "category": "Acceso"}},
            console.owner,
        )
    assert not OutboxMessage.objects.filter(run=run).exists()


def test_new_team_grant_does_not_enable_the_private_legacy_v1_rejection_path(console):
    from asgiref.sync import async_to_sync
    from pydantic import ValidationError

    from src.runs.services import enqueue_resume

    run, _team, _assignment = _reviewer(console)
    with pytest.raises(ValidationError):
        async_to_sync(enqueue_resume)(
            run.pk,
            {"node_id": "approval", "input": {"approved": False, "category": "Acceso"}},
            console.other,
        )
    assert not OutboxMessage.objects.filter(run=run).exists()


@pytest.mark.parametrize(
    "changes", [{"category": "Foreign"}, {"note": "x" * 1001}, {"target": "injected"}]
)
def test_legacy_rejection_keeps_bounded_known_fields(console, changes):
    from asgiref.sync import async_to_sync
    from pydantic import ValidationError

    from src.runs.services import enqueue_resume

    run = make_run(console)
    with pytest.raises(ValidationError):
        async_to_sync(enqueue_resume)(
            run.pk,
            {"node_id": "approval", "input": {"approved": False, "category": "Acceso", **changes}},
            console.owner,
        )
    assert not OutboxMessage.objects.filter(run=run).exists()
