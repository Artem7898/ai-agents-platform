"""Recipient-only, explicit handoff with durable acknowledgement on PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from asgiref.sync import async_to_sync
from django.db import connections, transaction
from django.test import Client
from django.utils import timezone

from src.core.privacy import erase_locked_run_content
from src.runs.models import OutboxMessage, RunEvent, WorkflowRun
from src.runs.persistence import save_progress
from src.triage.access import assign_run, create_team, set_membership
from src.triage.models import TriageHandoff, TriageReceipt
from tests.integration import test_triage_console as console
from tests.integration.pilot_policy_helpers import enable_pilot_policy
from tests.unit import test_triage_qualification as qualification

pilot = qualification.pilot
pytestmark = pytest.mark.django_db(transaction=True)
BASE = console.BASE
DECISION = {"action": "handoff", "approved": False, "category": None, "note": "Please clarify."}
RECOMMENDATION = {"outcome": "classify", "category": "Acceso", "reason": "private-model-output"}


def _session(user):
    client = Client(enforce_csrf_checks=True)
    client.force_login(user)
    csrf = client.get("/console/api/session/").json()["csrf_token"]
    return SimpleNamespace(client=client, csrf=csrf, user=user)


@pytest.fixture
def desk(pilot, settings, tmp_path, django_user_model):
    owner, workflow, _ = pilot
    team = create_team(owner, "Escalations")
    recipient = django_user_model.objects.create_user(username="recipient")
    set_membership(owner, team.pk, recipient, active=True)
    settings.DEMO_TRIAGE_ENABLED = False
    enable_pilot_policy(settings, tmp_path, owner, team, recipient)
    desk = _session(owner)
    desk.owner, desk.workflow, desk.team = owner, workflow, team
    desk.recipient = _session(recipient)
    desk.route = {"team_id": str(team.pk), "recipient_id": recipient.pk}
    desk.payload = {
        "pilot_policy_sha256": settings.TRIAGE_COMMERCIAL_PILOT_POLICY_SHA256,
        "triage_qualification_sha256": settings.TRIAGE_COMMERCIAL_PILOT_QUALIFICATION_SHA256,
        "pilot_handoff": desk.route,
    }
    return desk


def _run(desk, status="failed"):
    if status == "failed":
        run = console.exhausted_run(desk)
    else:
        run = console.make_run(
            desk,
            status=status,
            output_schema_snapshots={"classify": {"id": "ticket_classification", "version": 2}},
            checkpoint={
                "completed": ["classify"],
                "waiting": ["approval"],
                "context": {"nodes": {"classify": {"result": RECOMMENDATION}}},
            },
        )
    OutboxMessage.objects.create(
        run=run, topic="run_workflow", status="completed", payload=desk.payload
    )
    return run


def _finish(run):
    checkpoint = {
        "completed": ["classify", "approval"],
        "human_inputs": {"approval": DECISION},
        "context": {
            "nodes": {"classify": {"result": RECOMMENDATION}, "approval": {"result": DECISION}}
        },
    }
    async_to_sync(save_progress)(run.pk, status="completed", checkpoint=checkpoint)


def _accept(session, run, *, csrf=None, value=None):
    return session.client.post(
        f"{BASE}{run.pk}/accept-handoff/",
        data={} if value is None else value,
        content_type="application/json",
        HTTP_X_CSRFTOKEN=session.csrf if csrf is None else csrf,
        HTTP_IDEMPOTENCY_KEY=f"accept-{run.pk}",
    )


def _list(session, scope, **options):
    response = session.client.get(BASE, {"scope": scope, **options})
    assert response.status_code == 200
    return response.json()


def test_handoff_is_addressed_private_and_idempotent(desk, django_user_model):
    run = _run(desk, "running")
    recipient = desk.recipient
    assert _list(recipient, "handoffs")["results"] == []
    _finish(run)
    _finish(run)
    assert TriageHandoff.objects.get().run_id == run.pk
    assert _list(recipient, "queue").get("handoffs_enabled") is True
    assert _list(recipient, "history", selected=run.pk)["selected"] is None
    assert console.confirm(recipient, run, DECISION).status_code == 404
    (row,) = _list(recipient, "handoffs")["results"]
    assert row["text"] == run.input_data["text"]
    assert row["confirmation"] == DECISION and row["classification"] is None
    assert row["review_actor"] is row["receipt"] is None
    assert row["handoff"]["can_accept"] is True and row["handoff"]["status"] == "pending"
    outgoing = _list(desk, "outgoing")
    assert outgoing["outgoing_enabled"] is True
    assert outgoing["results"][0]["handoff"] == {**row["handoff"], "can_accept": False}

    unrelated = _session(django_user_model.objects.create_user(username="unrelated", is_staff=True))
    set_membership(desk.owner, desk.team.pk, unrelated.user, active=True)
    for session in (unrelated, desk):
        assert _list(session, "handoffs", selected=run.pk)["selected"] is None
        assert _accept(session, run).status_code == 404
    assert _accept(recipient, run, csrf="").status_code == 403
    assert _accept(recipient, run, value={"approved": True}).status_code == 422

    response = _accept(recipient, run)
    assert response.status_code == 200
    accepted = response.json()["handoff"]
    assert accepted["status"] == "accepted" and accepted["can_accept"] is False
    assert _accept(recipient, run).json() == response.json()
    for session, scope in ((desk, "outgoing"), (recipient, "handoffs")):
        inbox = _list(session, scope, selected=run.pk)
        assert inbox["results"] == [] and inbox["selected"]["handoff"] == accepted
    assert _list(recipient, "accepted")["results"][0]["handoff"] == accepted
    assert _list(desk, "history")["results"][0]["handoff"] == accepted
    assert "outgoing_enabled" not in _list(desk, "queue")
    events = RunEvent.objects.filter(run=run, event_type__startswith="triage_handoff_")
    assert list(events.values_list("event_type", "payload")) == [
        ("triage_handoff_pending", desk.route),
        ("triage_handoff_accepted", desk.route),
    ]
    assert not TriageReceipt.objects.exists()


def test_revocation_preserves_manual_handoff_for_reinstatement(desk):
    run = _run(desk)
    recipient = desk.recipient
    set_membership(desk.owner, desk.team.pk, recipient.user, active=False)
    assert not TriageHandoff.objects.exists()
    assert console.manual_handoff(desk, run).status_code == 200
    assert console.manual_handoff(desk, run).status_code == 200
    assert _list(desk, "outgoing")["results"][0]["handoff"]["status"] == "unavailable"
    assert _list(recipient, "handoffs", selected=run.pk)["selected"] is None
    assert _accept(recipient, run).status_code == 404
    assert TriageHandoff.objects.get().accepted_at is None
    set_membership(desk.owner, desk.team.pk, recipient.user, active=True)
    (result,) = _list(recipient, "handoffs")["results"]
    assert result["manual_review"]["action"] == "handoff"
    assert "private-invalid-provider-output" not in str(result)
    assert _accept(recipient, run).status_code == 200
    set_membership(desk.owner, desk.team.pk, recipient.user, active=False)
    assert _list(recipient, "accepted", selected=run.pk)["selected"] is None
    assert _accept(recipient, run).status_code == 404
    assert not TriageReceipt.objects.exists()


@pytest.mark.parametrize("change", ["policy", "qualification", "withdrawn", "disabled", "owner"])
def test_stale_policy_or_suspension_denies_recipient_access(desk, settings, change):
    run = _run(desk)
    assert console.manual_handoff(desk, run).status_code == 200
    if change == "policy":
        settings.TRIAGE_COMMERCIAL_PILOT_POLICY_SHA256 = "f" * 64
    elif change == "qualification":
        settings.TRIAGE_COMMERCIAL_PILOT_QUALIFICATION_SHA256 = "f" * 64
    elif change == "withdrawn":
        settings.TRIAGE_COMMERCIAL_PILOT_POLICY_FILE = ""
    elif change == "disabled":
        settings.TRIAGE_COMMERCIAL_PILOT_ENABLED = False
        settings.DEMO_TRIAGE_ENABLED = True
    else:
        desk.owner.is_active = False
        desk.owner.save(update_fields=["is_active"])
    assert _list(desk.recipient, "handoffs", selected=run.pk)["selected"] is None
    assert _accept(desk.recipient, run).status_code == 404
    assert TriageHandoff.objects.get().accepted_at is None


def test_recipient_with_review_grant_cannot_send_to_self(desk):
    failed, waiting = _run(desk), _run(desk, "waiting_human")
    for run in (failed, waiting):
        assign_run(desk.owner, run.pk, desk.team.pk, desk.recipient.user)
    for scope in ("queue", "manual"):
        assert _list(desk.recipient, scope)["results"][0]["handoff_to_self"] is True
        assert "handoff_to_self" not in _list(desk, scope)["results"][0]
    assert console.manual_handoff(desk.recipient, failed).status_code == 409
    assert console.confirm(desk.recipient, waiting, DECISION).status_code == 409
    assert not OutboxMessage.objects.filter(topic="resume_workflow").exists()
    assert not TriageHandoff.objects.exists()
    assert not RunEvent.objects.filter(event_type__startswith="triage_").exists()


@pytest.mark.parametrize("status", ["failed", "running"])
def test_handoff_and_run_or_manual_disposition_commit_together(desk, status, monkeypatch):
    run = _run(desk, status)

    def abort(*args):
        raise RuntimeError("synthetic journal interruption")

    monkeypatch.setattr("src.triage.handoffs._review_event", abort)
    with pytest.raises(RuntimeError, match="synthetic journal interruption"):
        if status == "failed":
            console.manual_handoff(desk, run)
        else:
            _finish(run)
    run.refresh_from_db()
    assert run.status == status
    assert not TriageHandoff.objects.exists()
    assert not RunEvent.objects.filter(event_type__startswith="triage_").exists()


@pytest.mark.postgresql
def test_concurrent_acceptance_serializes_and_retention_erases_task(desk):
    run = _run(desk)
    assert console.manual_handoff(desk, run).status_code == 200

    def accept(_):
        try:
            response = _accept(_session(desk.recipient.user), run)
            assert response.status_code == 200
            return response.json()
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, replay = pool.map(accept, range(2))
    assert first == replay
    assert RunEvent.objects.filter(event_type="triage_handoff_accepted").count() == 1
    with transaction.atomic():
        locked = WorkflowRun.objects.select_for_update().get(pk=run.pk)
        assert erase_locked_run_content(locked, cutoff=timezone.now(), operator=desk.owner)
    assert not TriageHandoff.objects.exists()
    assert _list(desk.recipient, "accepted", selected=run.pk)["selected"] is None
    assert not RunEvent.objects.filter(run=run).exclude(payload={}).exists()


def test_outgoing_inbox_and_accepted_pages_have_separate_ordered_cursors(desk):
    earlier, later = _run(desk), _run(desk)
    for run in (later, earlier):
        assert console.manual_handoff(desk, run).status_code == 200

    def page(session, scope, first, second):
        result = _list(session, scope, limit=1)
        assert [row["id"] for row in result["results"]] == [str(first.pk)]
        cursor = result["next_cursor"]
        result = _list(session, scope, limit=1, cursor=cursor)
        assert [row["id"] for row in result["results"]] == [str(second.pk)]
        assert result["next_cursor"] is None
        assert session.client.get(BASE, {"scope": "history", "cursor": cursor}).status_code == 400

    page(desk, "outgoing", later, earlier)
    page(desk.recipient, "handoffs", later, earlier)
    for run in (later, earlier):
        assert _accept(desk.recipient, run).status_code == 200
    page(desk.recipient, "accepted", earlier, later)


def test_acceptance_journal_failure_rolls_back(desk, monkeypatch):
    run = _run(desk)
    assert console.manual_handoff(desk, run).status_code == 200

    def abort(*args):
        raise RuntimeError("synthetic journal interruption")

    monkeypatch.setattr("src.triage.handoffs._review_event", abort)
    with pytest.raises(RuntimeError, match="synthetic journal interruption"):
        _accept(desk.recipient, run)
    assert TriageHandoff.objects.get().accepted_at is None
    assert not RunEvent.objects.filter(event_type="triage_handoff_accepted").exists()


def test_workspace_scope_and_live_review_role_required_in_addition_to_handoff(desk, settings):
    from src.saas.models import Membership, SaasRunScope, Workspace

    settings.DEBUG = settings.LOCAL_SAAS_ENABLED = True
    run = _run(desk)
    assert console.manual_handoff(desk, run).status_code == 200
    recipient = desk.recipient
    workspace = Workspace.objects.create(
        owner=desk.owner, name="Support", enrollment_mode="managed", enrolled_at=timezone.now()
    )
    member = Membership.objects.create(workspace=workspace, user=recipient.user, role="operator")
    assert _list(recipient, "handoffs", selected=run.pk)["selected"] is None
    assert _accept(recipient, run).status_code == 404
    recipient.client.defaults["HTTP_X_WORKSPACE_ID"] = str(workspace.pk)
    assert _list(recipient, "handoffs", selected=run.pk)["selected"] is None
    SaasRunScope.objects.create(workspace=workspace, owner=desk.owner, run=run)
    assert _list(recipient, "handoffs", selected=run.pk)["selected"]["id"] == str(run.pk)
    assert _list(recipient, "history", selected=run.pk)["selected"] is None
    member.active = False
    member.save(update_fields=["active"])
    assert recipient.client.get(BASE, {"scope": "handoffs"}).status_code == 403
    assert _accept(recipient, run).status_code == 403
    member.active = True
    member.save(update_fields=["active"])
    assert _accept(recipient, run).status_code == 200
