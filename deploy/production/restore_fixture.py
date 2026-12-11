"""Create and inspect synthetic data inside the disposable restore rehearsal."""

import json
import sys

import django
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder

from src.core.deployment import database_role_report


def seed():
    from src.runs.services import create_run_sync
    from src.triage.schemas import SinkSubmissionV2
    from src.triage.services import accept_submission
    from src.workflows.models import Workflow

    owner = get_user_model().objects.create_user(username="restore-rehearsal")
    workflow = Workflow.objects.create(
        owner=owner,
        name="Synthetic restore rehearsal",
        nodes=[
            {
                "id": "condition",
                "kind": "condition",
                "config": {"condition": {"path": "input.synthetic", "op": "eq", "value": True}},
            }
        ],
        edges=[],
        output_node_id="condition",
    )
    run = create_run_sync(workflow.pk, {"synthetic": True}, owner)
    call_command("runworker", "--once")
    run.refresh_from_db()
    assert run.status == "completed" and run.output_data == {"result": True}
    submission = SinkSubmissionV2(
        run_id=run.pk,
        workflow_id=workflow.pk,
        node_id="save_ticket",
        idempotency_key=f"{run.pk}:save_ticket:tool",
        ticket_id="SYNTHETIC-RESTORE-ONLY",
        classification={"outcome": "classify", "category": "Facturación", "reason": "Synthetic"},
        confirmation={"action": "confirm", "approved": True, "category": "Facturación"},
    )
    assert accept_submission(submission).outcome == "created"


def snapshot():
    from src.runs.models import WorkflowRun
    from src.triage.models import TriageReceipt

    call_command("migrate", check_unapplied=True)
    run = WorkflowRun.objects.get()
    receipt = TriageReceipt.objects.get(run_id=run.pk)
    states = list(run.commands.order_by("id").values_list("status", "attempts"))
    events = list(run.event_records.values_list("sequence", "event_type", "payload"))
    assert run.status == "completed" and states == [("completed", 1)] and events
    assert list(receipt.attempts.values_list("outcome", flat=True)) == ["created"]
    return {
        "migrations": sorted(MigrationRecorder(connection).applied_migrations()),
        "run": {
            "id": str(run.pk),
            "workflow_id": str(run.workflow_id),
            "status": run.status,
            "input": run.input_data,
            "output": run.output_data,
            "checkpoint": run.checkpoint,
            "commands": states,
            "events": events,
        },
        "receipt": receipt.as_receipt(),
    }


def verify_receipt_replay():
    from src.triage.models import TriageReceipt
    from src.triage.schemas import SinkSubmissionV2
    from src.triage.services import accept_submission

    receipt = TriageReceipt.objects.get()
    submission = SinkSubmissionV2.model_validate_json(json.dumps(receipt.payload), strict=True)
    replay = accept_submission(submission)
    assert replay.outcome == "replayed" and replay.receipt.pk == receipt.pk
    assert TriageReceipt.objects.count() == 1


if __name__ == "__main__":
    database = settings.DATABASES["default"]
    action, expected_database = sys.argv[1:]
    if database["HOST"] != "127.0.0.1" or database["NAME"] != expected_database:
        raise SystemExit("The rehearsal runs only against its own container database.")
    django.setup()
    role = database_role_report()
    if not role["safe_runtime_role"]:
        raise SystemExit("The rehearsal application role must be restricted.")
    if action == "seed":
        seed()
    if action == "replay":
        verify_receipt_replay()
    else:
        print(json.dumps(snapshot(), sort_keys=True))
