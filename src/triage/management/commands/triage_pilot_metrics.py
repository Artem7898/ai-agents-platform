"""Report aggregate pilot KPIs from measured work and persisted outcomes."""

import json
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from pydantic import ValidationError

from src.triage.evaluation import read_regular_bytes
from src.triage.pilot_metrics import PilotMeasurements, summarize_pilot

MAX_INPUT_BYTES = 2 * 1024 * 1024


class Command(BaseCommand):
    help = "Compare measured manual and assisted triage outcomes for one owner"

    def add_arguments(self, parser):
        parser.add_argument("--measurements", required=True, type=Path)
        parser.add_argument("--owner", required=True, help="Username of the workflow owner")
        parser.add_argument("--operator", required=True, help="Active staff username")

    def handle(self, *args, **options):
        users = get_user_model().objects
        if not users.filter(username=options["operator"], is_staff=True, is_active=True).exists():
            raise CommandError("Select an active staff operator")
        owner = users.filter(username=options["owner"]).first()
        if owner is None:
            raise CommandError("Select an existing workflow owner")

        try:
            data = read_regular_bytes(options["measurements"], limit=MAX_INPUT_BYTES)
        except (OSError, ValueError):
            raise CommandError("Select a readable pilot measurements file up to 2 MiB") from None
        try:
            measurements = PilotMeasurements.model_validate_json(data)
        except ValidationError:
            raise CommandError("Pilot measurements do not match the documented contract") from None
        try:
            result = summarize_pilot(owner, measurements)
        except ValidationError:
            raise CommandError("A measured run contains an invalid persisted review") from None
        except ValueError as exc:
            raise CommandError(str(exc)) from None
        self.stdout.write(json.dumps(result, allow_nan=False, sort_keys=True))
