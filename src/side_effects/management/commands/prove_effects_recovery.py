"""Run only the local independent-provider recovery proof."""

import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from src.side_effects.evidence import EvidenceError, collect_recovery_proof


class Command(BaseCommand):
    help = (
        "Collect five synthetic recovery scenarios; requires a PostgreSQL test database and pytest"
    )

    def add_arguments(self, parser):
        parser.add_argument("--output", required=True, type=Path)
        parser.add_argument("--timeout", type=int, default=180)

    def handle(self, *args, **options):
        if connection.vendor != "postgresql":
            raise CommandError(
                "The actual subprocess proof requires PostgreSQL; skipped tests are not evidence"
            )
        try:
            result = collect_recovery_proof(
                Path(settings.BASE_DIR), options["output"], timeout=options["timeout"]
            )
        except (EvidenceError, OSError) as exc:
            raise CommandError(
                str(exc) if isinstance(exc, EvidenceError) else "Proof output could not be written"
            ) from None
        self.stdout.write(json.dumps(result, sort_keys=True))
