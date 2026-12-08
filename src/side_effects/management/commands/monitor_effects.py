"""Read-only JSON/Prometheus signals for a host operator's monitoring system."""

import json
import os
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from src.side_effects.models import ExternalOperation
from src.side_effects.monitoring import monitor_snapshot, prometheus_text


class Command(BaseCommand):
    help = "Report unknown-operation review alerts without dispatching or notifying anyone"

    def add_arguments(self, parser):
        parser.add_argument("--format", choices=("json", "prometheus"), default="json")
        parser.add_argument("--owner-id", type=int)
        parser.add_argument("--limit", type=int, default=100)
        parser.add_argument("--fail-on-overdue", action="store_true")
        parser.add_argument("--output", type=Path)

    def handle(self, *args, **options):
        owner = options["owner_id"]
        if owner is not None and not 1 <= owner <= 9223372036854775807:
            raise CommandError("Owner ID must be a bounded positive integer")
        if not 1 <= options["limit"] <= 1000:
            raise CommandError("Alert limit must be between one and one thousand")
        scope = ExternalOperation.objects.all()
        if owner is not None:
            scope = scope.filter(owner_id=owner)
        try:
            snapshot = monitor_snapshot(scope, limit=options["limit"])
        except ValueError as error:
            raise CommandError("Invalid review monitoring configuration") from error
        body = (
            json.dumps(snapshot, ensure_ascii=False, sort_keys=True) + "\n"
            if options["format"] == "json"
            else prometheus_text(snapshot)
        )
        output = options["output"]
        if output is None:
            self.stdout.write(body, ending="")
        else:
            # An export cannot overwrite credentials, existing files or links.
            try:
                descriptor = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                    stream.write(body)
            except OSError as error:
                raise CommandError("Choose a fresh output file in an existing directory") from error
        if (
            options["fail_on_overdue"]
            and getattr(settings, "SIDE_EFFECTS_ENABLED", False)
            and snapshot["metrics"]["review_overdue_count"]
        ):
            raise CommandError("External operations exceeded the configured review SLA")
