"""Safe diagnostics for an administrator of the database host."""

import json
import os
import uuid
from pathlib import Path

from django.core.exceptions import ObjectDoesNotExist
from django.core.management.base import BaseCommand, CommandError

from src.core.privacy import run_diagnostics


class Command(BaseCommand):
    help = "Export bounded metadata-only diagnostics; no ticket, prompt, response or exception body"

    def add_arguments(self, parser):
        parser.add_argument("--run-id", required=True, type=uuid.UUID)
        parser.add_argument("--event-limit", type=int, default=100)
        parser.add_argument("--output", type=Path)

    def handle(self, *args, **options):
        try:
            result = run_diagnostics(options["run_id"], event_limit=options["event_limit"])
        except (ObjectDoesNotExist, ValueError):
            raise CommandError("Run unavailable or event limit invalid") from None
        data = json.dumps(result, sort_keys=True, allow_nan=False) + "\n"
        if options["output"] is None:
            self.stdout.write(data.rstrip("\n"))
            return
        try:
            descriptor = os.open(options["output"], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as output:
                output.write(data)
        except OSError:
            raise CommandError("Diagnostic output must be a new writable file") from None
