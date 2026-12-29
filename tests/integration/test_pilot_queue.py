"""Operator alerts are owner-scoped, aggregate-only and never claim work."""

import io
import json
from datetime import timedelta

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from src.runs.models import OutboxMessage, WorkflowRun
from src.runs.services import create_run_sync
from src.triage.access import set_membership
from src.triage.models import TriageHandoff
from src.workflows.models import Workflow
from tests.integration import test_pilot_handoffs as handoffs
from tests.integration.test_triage_console import manual_handoff

pilot, desk = handoffs.pilot, handoffs.desk
pytestmark = pytest.mark.django_db(transaction=True)


def _check(*alerts):
    output = io.StringIO()
    args = ("check_pilot_queue", "--max-queue-seconds", "30", "--max-handoff-seconds", "60")
    with CaptureQueriesContext(connection) as queries:
        if alerts:
            with pytest.raises(CommandError, match="Pilot queue"):
                call_command(*args, stdout=output)
        else:
            call_command(*args, stdout=output)
    if queries:
        assert any("REPEATABLE READ, READ ONLY" in query["sql"] for query in queries)
    result = json.loads(output.getvalue())
    assert result["alerts"] == list(alerts)
    assert result["status"] == ("alert" if alerts else "ok")
    return result


def test_stopped_worker_alert_respects_availability_backoff_and_expired_leases(desk, monkeypatch):
    run = create_run_sync(
        desk.workflow.pk,
        {"ticket_id": "QUEUE-1", "subject": "Synthetic", "text": "private-ticket-marker"},
        desk.owner,
    )
    start = OutboxMessage.objects.get(run=run)
    now = timezone.now()
    monkeypatch.setattr(timezone, "now", lambda: now)
    start.available_at = now - timedelta(seconds=30)
    start.save(update_fields=["available_at"])
    retry = OutboxMessage.objects.create(
        run=run, topic="resume_workflow", available_at=now + timedelta(seconds=300)
    )
    assert _check() == {
        "status": "ok",
        "alerts": [],
        "due_commands": 1,
        "oldest_queue_seconds": 30,
        "expired_leases": 0,
        "pending_handoffs": 0,
        "oldest_handoff_seconds": 0,
    }
    start.available_at -= timedelta(seconds=1)
    start.save(update_fields=["available_at"])
    assert _check("queue_age")["oldest_queue_seconds"] == 31
    start.refresh_from_db()
    assert start.status == "pending" and start.attempts == 0

    start.status = "processing"
    start.lease_expires_at = now + timedelta(seconds=1)
    start.save(update_fields=["status", "lease_expires_at"])
    assert _check()["due_commands"] == 0
    start.lease_expires_at = now
    start.save(update_fields=["lease_expires_at"])
    assert _check("expired_leases")["expired_leases"] == 1
    retry.available_at = now - timedelta(seconds=45)
    retry.save(update_fields=["available_at"])
    assert _check("queue_age", "expired_leases")["due_commands"] == 1


def test_prior_pin_overdue_tasks_count_even_after_rotation_without_foreign_or_demo_rows(
    desk, django_user_model, monkeypatch
):
    run = handoffs._run(desk)
    accepted = handoffs._run(desk)
    for ticket in (run, accepted):
        assert manual_handoff(desk, ticket).status_code == 200
    assert handoffs._accept(desk.recipient, accepted).status_code == 200
    now = timezone.now()
    monkeypatch.setattr(timezone, "now", lambda: now)
    TriageHandoff.objects.filter(run=run).update(created_at=now - timedelta(seconds=90))
    OutboxMessage.objects.filter(run=run).update(
        payload={
            **desk.payload,
            "triage_qualification_sha256": "a" * 64,
            "pilot_policy_sha256": "b" * 64,
        }
    )
    older = now - timedelta(days=1)
    other = django_user_model.objects.create_user(username="unrelated-owner")
    workflow = Workflow.objects.create(
        owner=other, name="Unrelated", nodes=[{"id": "approval", "kind": "hitl_approval"}], edges=[]
    )
    for owner, definition, payload in (
        (other, workflow, desk.payload),
        (desk.owner, workflow, desk.payload),
        (other, desk.workflow, desk.payload),
        (desk.owner, desk.workflow, {}),
    ):
        unrelated = WorkflowRun.objects.create(workflow=definition, billing_owner=owner)
        OutboxMessage.objects.create(
            run=unrelated, topic="run_workflow", payload=payload, available_at=older
        )
        TriageHandoff.objects.create(run=unrelated, team=desk.team, recipient=desk.recipient.user)
    assert _check("handoff_age") == {
        "status": "alert",
        "alerts": ["handoff_age"],
        "due_commands": 0,
        "oldest_queue_seconds": 0,
        "expired_leases": 0,
        "pending_handoffs": 1,
        "oldest_handoff_seconds": 90,
    }


@pytest.mark.parametrize("reason", ["pin", "recipient", "owner", "demo"])
def test_unavailable_scope_cannot_report_healthy(desk, settings, reason):
    if reason == "pin":
        settings.TRIAGE_COMMERCIAL_PILOT_QUALIFICATION_SHA256 = "f" * 64
    elif reason == "owner":
        desk.owner.is_active = False
        desk.owner.save(update_fields=["is_active"])
    elif reason == "recipient":
        set_membership(desk.owner, desk.team.pk, desk.recipient.user, active=False)
    else:
        settings.DEMO_TRIAGE_ENABLED = True
    assert _check("snapshot_unavailable") == {"status": "alert", "alerts": ["snapshot_unavailable"]}


@pytest.mark.parametrize("queue,handoff", [("0", "30"), ("45", "-1")])
def test_both_explicit_positive_limits_are_required(queue, handoff):
    with pytest.raises(CommandError, match="positive"):
        call_command(
            "check_pilot_queue", "--max-queue-seconds", queue, "--max-handoff-seconds", handoff
        )
