"""Queue an isolated meeting's fictional tickets through the normal run service."""

import json
from pathlib import Path
from uuid import UUID

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from src.api.limits import ExecutionLimitExceeded
from src.core.privacy import minimize_ticket_input
from src.runs.services import create_run_sync
from src.triage.models import MEETING_CASE_COUNT, TriageDemoCase, TriageDemoMeeting
from src.triage.scenario import load_demo_scenario
from src.trials.contracts import TrialPolicyHold

CASES_PATH = Path(__file__).resolve().parents[2] / "data" / "live_demo_cases.json"


class Command(BaseCommand):
    help = "Queue four fictional V2 triage tickets once per local demo meeting"

    def add_arguments(self, parser):
        parser.add_argument("--operator", required=True, help="Existing active workflow owner")
        parser.add_argument(
            "--scenario", required=True, help="scenario.json from triage_demo seed V2"
        )
        parser.add_argument("--meeting-id", required=True, type=UUID, help="Stable meeting UUID")

    def handle(self, *args, **options):
        if not settings.DEMO_TRIAGE_ENABLED:
            raise CommandError("Enable the explicitly local DEMO_TRIAGE_ENABLED setting first")
        try:
            operator = get_user_model().objects.get(username=options["operator"], is_active=True)
        except ObjectDoesNotExist:
            raise CommandError("Select an existing active operator with --operator") from None
        try:
            _, workflow = load_demo_scenario(options["scenario"], operator)
            schema = workflow.to_spec().nodes[0].output_schema
        except (OSError, KeyError, IndexError, TypeError, ValueError, ObjectDoesNotExist):
            raise CommandError("Select a valid scenario.json seeded for this operator") from None
        if schema is None or schema.version != 2:
            raise CommandError(
                "The four-case demo requires a scenario seeded with --schema-version 2"
            )

        try:
            with transaction.atomic():
                meeting, created = TriageDemoMeeting.objects.select_for_update().get_or_create(
                    pk=options["meeting_id"],
                    defaults={"owner": operator, "workflow": workflow},
                )
                if meeting.owner_id != operator.pk or meeting.workflow_id != workflow.pk:
                    raise CommandError(
                        "This meeting already belongs to another operator or scenario"
                    )
                if created:
                    self.load_cases(meeting)
                cases = list(
                    TriageDemoCase.objects.filter(meeting=meeting).select_related("run")[
                        : MEETING_CASE_COUNT + 1
                    ]
                )
                if len(cases) != MEETING_CASE_COUNT:
                    raise CommandError("The demo meeting must contain exactly four cases")
        except (ExecutionLimitExceeded, TrialPolicyHold) as exc:
            raise CommandError(f"Meeting could not be loaded: {exc.code}") from None
        except (ObjectDoesNotExist, PermissionDenied):
            raise CommandError(
                "The operator is no longer authorized to queue this workflow"
            ) from None

        self.stdout.write(
            json.dumps(
                {
                    "meeting_id": str(meeting.pk),
                    "workflow_id": str(meeting.workflow_id),
                    "runs": [
                        {
                            "ticket_id": case.ticket_id,
                            "run_id": str(case.run_id),
                            "status": case.run.status,
                            "expected_action": case.expected_action,
                            "expected_category": case.expected_category,
                        }
                        for case in cases
                    ],
                },
                ensure_ascii=False,
            )
        )

    @staticmethod
    def load_cases(meeting):
        fixtures = json.loads(CASES_PATH.read_text(encoding="utf-8"))
        for fixture in fixtures:
            ticket = minimize_ticket_input(fixture)
            run = create_run_sync(meeting.workflow_id, ticket, meeting.owner)
            TriageDemoCase.objects.create(
                meeting=meeting,
                run=run,
                ticket_id=ticket["ticket_id"],
                expected_action=fixture["expected_action"],
                expected_category=fixture["expected_category"],
            )
