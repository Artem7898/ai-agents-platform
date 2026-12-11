"""Summarize the persisted results of one local triage meeting."""

import json
import re
from uuid import UUID

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Exists, OuterRef, Subquery

from src.runs.models import RunEvent
from src.runs.schemas import RunCheckpoint, RunStatus
from src.triage.access import MANUAL_HANDOFF_EVENT
from src.triage.models import MEETING_CASE_COUNT, TriageDemoCase, TriageDemoMeeting, TriageReceipt
from src.triage.schemas import TicketClassificationV2, TriageDecisionV2

TABLE_COLUMNS = (
    ("Ticket", "ticket_id"),
    ("Status", "status"),
    ("Model outcome", "model_outcome"),
    ("Model category", "model_category"),
    ("Operator action", "operator_action"),
    ("Final category", "final_category"),
    ("Receipt ID", "receipt_id"),
)


def _result(meeting, case):
    run = case.run
    snapshots = run.output_schema_snapshots
    classify = snapshots.get("classify") if isinstance(snapshots, dict) else None
    if (
        run.workflow_id != meeting.workflow_id
        or run.billing_owner_id != meeting.owner_id
        or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", case.ticket_id)
        or not isinstance(classify, dict)
        or classify.get("id") != "ticket_classification"
        or classify.get("version") != 2
    ):
        raise CommandError("Meeting contains an invalid V2 demo run")

    try:
        status = RunStatus(run.status)
        checkpoint = RunCheckpoint.model_validate(run.checkpoint)
        recommendation = (
            TicketClassificationV2.model_validate(
                checkpoint.node_states.get("classify", {}).get("result")
            )
            if "classify" in checkpoint.completed
            else None
        )
        decision = (
            TriageDecisionV2.model_validate(checkpoint.human_inputs.get("approval"))
            if "approval" in checkpoint.completed
            else None
        )
    except ValueError:
        raise CommandError("Meeting run has an invalid persisted result") from None

    operator_action = decision.action if decision else None
    final_category = decision.category if decision else None
    if case.manual_handoff:
        if status != RunStatus.FAILED or recommendation is not None or decision is not None:
            raise CommandError("Manual handoff conflicts with the persisted run")
        operator_action = "handoff"

    if case.multiple_receipts or (
        case.receipt_id is not None
        and (
            operator_action != "confirm"
            or case.receipt_category != final_category
            or case.receipt_key != f"{run.pk}:save_ticket:tool"
        )
    ):
        raise CommandError("Destination receipt conflicts with the persisted decision")

    return {
        "ticket_id": case.ticket_id,
        "run_id": str(run.pk),
        "status": status.value,
        "model_outcome": recommendation.outcome if recommendation else None,
        "model_category": recommendation.category if recommendation else None,
        "operator_action": operator_action,
        "final_category": final_category,
        "receipt_id": str(case.receipt_id) if case.receipt_id is not None else None,
    }


def _meeting_results(meeting_id):
    meeting = TriageDemoMeeting.objects.select_related("workflow").filter(pk=meeting_id).first()
    if meeting is None or meeting.owner_id != meeting.workflow.owner_id:
        raise CommandError("Demo meeting not found")

    receipts = TriageReceipt.objects.filter(
        run_id=OuterRef("run_id"),
        workflow_id=meeting.workflow_id,
        ticket_id=OuterRef("ticket_id"),
        node_id="save_ticket",
    ).order_by("pk")
    handoffs = RunEvent.objects.filter(
        run_id=OuterRef("run_id"),
        event_type=MANUAL_HANDOFF_EVENT,
        payload__action="handoff",
    )
    # Read the run and receipt in one query so a concurrently committed receipt
    # cannot be paired with an older checkpoint from before confirmation.
    cases = list(
        TriageDemoCase.objects.filter(meeting=meeting)
        .select_related("run")
        .annotate(
            receipt_id=Subquery(receipts.values("pk")[:1]),
            receipt_category=Subquery(receipts.values("category")[:1]),
            receipt_key=Subquery(receipts.values("idempotency_key")[:1]),
            multiple_receipts=Exists(receipts[1:2]),
            manual_handoff=Exists(handoffs),
        )
        .order_by("pk")[: MEETING_CASE_COUNT + 1]
    )
    if len(cases) != MEETING_CASE_COUNT:
        raise CommandError(f"A demo meeting must contain exactly {MEETING_CASE_COUNT} cases")
    return [_result(meeting, case) for case in cases]


class Command(BaseCommand):
    help = (
        "Show persisted model recommendations, operator decisions and receipts for one demo meeting"
    )

    def add_arguments(self, parser):
        parser.add_argument("meeting_id", type=UUID)
        parser.add_argument("--format", choices=("table", "json"), default="table")

    def handle(self, *args, **options):
        if not settings.DEMO_TRIAGE_ENABLED:
            raise CommandError("The ticket triage demo is disabled")
        meeting_id = options["meeting_id"]
        rows = _meeting_results(meeting_id)
        if options["format"] == "json":
            result = {"meeting_id": str(meeting_id), "results": rows}
            self.stdout.write(json.dumps(result, ensure_ascii=False))
            return

        values = [[title for title, _ in TABLE_COLUMNS]]
        values.extend([[row[key] or "—" for _, key in TABLE_COLUMNS] for row in rows])
        widths = [max(map(len, column)) for column in zip(*values, strict=True)]
        self.stdout.write(f"Meeting {meeting_id}")
        for row in values:
            cells = [cell.ljust(width) for cell, width in zip(row, widths, strict=True)]
            self.stdout.write(" | ".join(cells).rstrip())
