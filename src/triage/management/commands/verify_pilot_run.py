"""Inspect a supervised deployment drill without emitting customer content."""

import json
from uuid import UUID

from django.core.exceptions import MultipleObjectsReturned, ObjectDoesNotExist, ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError

from src.triage.pilot_acceptance import verify_pilot_drill


class Command(BaseCommand):
    help = (
        "Verify PostgreSQL evidence for a commercial confirm, acknowledged handoff and rejection."
    )

    def add_arguments(self, parser):
        parser.add_argument("--owner", required=True, help="Active workflow owner's username")
        for action in ("confirm", "handoff", "reject"):
            parser.add_argument(f"--{action}-run", required=True, type=UUID)

        parser.add_argument(
            "--correction-run",
            type=UUID,
            help="Require separate unchanged and corrected category approvals with distinct receipts",
        )

    def handle(self, *args, **options):
        try:
            # Django's call_command also accepts UUIDs as keyword strings.
            runs = {
                case: UUID(str(options[f"{case}_run"]))
                for case in ("confirm", "handoff", "reject", "correction")
                if options[f"{case}_run"] is not None
            }
            report = verify_pilot_drill(options["owner"], runs)
        except (
            ObjectDoesNotExist,
            MultipleObjectsReturned,
            ValidationError,
            DatabaseError,
            ValueError,
            TypeError,
            AttributeError,
            LookupError,
            OSError,
        ):
            # Validation and ORM errors may contain private ticket or policy fields.
            raise CommandError(
                "Pilot drill evidence is unavailable, incomplete or inconsistent"
            ) from None
        self.stdout.write(json.dumps(report, sort_keys=True))
