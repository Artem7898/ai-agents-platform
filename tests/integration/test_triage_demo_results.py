"""Report only the validated outcomes persisted for the requested meeting."""

import json
from io import StringIO
from uuid import uuid4

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from src.runs.models import RunEvent, WorkflowRun
from src.triage.access import MANUAL_HANDOFF_EVENT
from src.triage.models import TriageDemoCase, TriageDemoMeeting, TriageReceipt
from src.triage.scenario import create_demo_workflow
from src.triage.schemas import SinkSubmissionV2
from src.triage.services import accept_submission

pytestmark = pytest.mark.django_db

RECOMMENDATION = {"outcome": "classify", "category": "Acceso", "reason": "private model reason"}
CONFIRMATION = {
    "action": "confirm",
    "approved": True,
    "category": "Facturación",
    "note": "private operator note",
}
REJECTION = {
    "action": "reject",
    "approved": False,
    "category": None,
    "note": "private rejection note",
}


def make_case(meeting, ticket_id, status, *, recommendation=None, decision=None):
    checkpoint = {"completed": [], "node_states": {}, "human_inputs": {}}
    if recommendation is not None:
        checkpoint["completed"].append("classify")
        checkpoint["node_states"]["classify"] = {"done": True, "result": recommendation}
    if decision is not None:
        checkpoint["completed"].append("approval")
        checkpoint["human_inputs"]["approval"] = decision
    run = WorkflowRun.objects.create(
        workflow=meeting.workflow,
        billing_owner=meeting.owner,
        status=status,
        input_data={"ticket_id": ticket_id, "text": "private ticket content"},
        output_schema_snapshots={"classify": {"id": "ticket_classification", "version": 2}},
        checkpoint=checkpoint,
    )
    return TriageDemoCase.objects.create(
        meeting=meeting,
        run=run,
        ticket_id=ticket_id,
        expected_action="confirm",
        expected_category="Otros",
    )


@pytest.fixture
def meeting(settings, django_user_model):
    settings.DEMO_TRIAGE_ENABLED = True
    owner = django_user_model.objects.create_user(username="meeting-owner")
    workflow = create_demo_workflow(owner, None, "fixture", schema_version=2)
    meeting = TriageDemoMeeting.objects.create(pk=uuid4(), owner=owner, workflow=workflow)
    make_case(
        meeting,
        "ES-B02",
        "completed",
        recommendation=RECOMMENDATION,
        decision=CONFIRMATION,
    )
    make_case(
        meeting,
        "ES-B08",
        "waiting_human",
        recommendation={"outcome": "handoff", "category": None, "reason": "private handoff reason"},
    )
    make_case(meeting, "ES-B19", "completed", recommendation=RECOMMENDATION, decision=REJECTION)
    failed = make_case(meeting, "ES-B11", "failed")
    RunEvent.objects.create(
        run=failed.run,
        sequence=1,
        event_type=MANUAL_HANDOFF_EVENT,
        payload={"action": "handoff", "actor_id": owner.pk},
    )
    return meeting


def save_receipt(case):
    return accept_submission(
        SinkSubmissionV2(
            run_id=case.run_id,
            workflow_id=case.run.workflow_id,
            node_id="save_ticket",
            idempotency_key=f"{case.run_id}:save_ticket:tool",
            ticket_id=case.ticket_id,
            classification=RECOMMENDATION,
            confirmation=CONFIRMATION,
        )
    )


def render(meeting_id, *args):
    output = StringIO()
    call_command("triage_demo_results", str(meeting_id), *args, stdout=output)
    return output.getvalue()


def test_report_uses_persisted_decisions_and_receipts_with_no_ticket_data(meeting):
    confirmed = meeting.cases.get(ticket_id="ES-B02")
    saved = save_receipt(confirmed)
    replayed = save_receipt(confirmed)
    assert saved.outcome == "created"
    assert replayed.outcome == "replayed"
    assert replayed.receipt.pk == saved.receipt.pk
    assert TriageReceipt.objects.filter(run_id=confirmed.run_id).count() == 1

    other = TriageDemoMeeting.objects.create(
        pk=uuid4(), owner=meeting.owner, workflow=meeting.workflow
    )
    foreign = make_case(
        other,
        confirmed.ticket_id,
        "completed",
        recommendation=RECOMMENDATION,
        decision=CONFIRMATION,
    )
    foreign_receipt = save_receipt(foreign).receipt

    output = render(meeting.pk, "--format", "json")
    report = json.loads(output)
    assert report["meeting_id"] == str(meeting.pk)
    assert [row["ticket_id"] for row in report["results"]] == [
        "ES-B02",
        "ES-B08",
        "ES-B19",
        "ES-B11",
    ]
    confirmed_result, waiting, rejected, failed = report["results"]
    assert confirmed_result == {
        "ticket_id": "ES-B02",
        "run_id": str(confirmed.run_id),
        "status": "completed",
        "model_outcome": "classify",
        "model_category": "Acceso",
        "operator_action": "confirm",
        "final_category": "Facturación",
        "receipt_id": str(saved.receipt.pk),
    }
    assert waiting["model_outcome"] == "handoff" and waiting["operator_action"] is None
    assert rejected["operator_action"] == "reject" and rejected["final_category"] is None
    assert failed["status"] == "failed" and failed["operator_action"] == "handoff"
    assert failed["model_outcome"] is None and failed["model_category"] is None
    assert all(row["receipt_id"] is None for row in (waiting, rejected, failed))
    assert "private" not in output and "Otros" not in output
    assert str(foreign.run_id) not in output and str(foreign_receipt.pk) not in output

    table = render(meeting.pk)
    assert "Operator action" in table and "Receipt ID" in table
    assert str(saved.receipt.pk) in table and str(foreign_receipt.pk) not in table
    assert "private" not in table
    failed_row = next(line for line in table.splitlines() if line.startswith("ES-B11"))
    assert [cell.strip() for cell in failed_row.split("|")] == [
        "ES-B11",
        "failed",
        "—",
        "—",
        "handoff",
        "—",
        "—",
    ]


def test_report_rejects_unknown_and_oversized_meetings(meeting):
    with pytest.raises(CommandError, match="Demo meeting not found"):
        render(uuid4())
    make_case(meeting, "extra", "pending")
    with pytest.raises(CommandError, match="must contain exactly 4 cases"):
        render(meeting.pk)
