"""Read-only by default. No automatic provider or workflow retries."""

import json

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from src.usage.recovery import reconcile_batch


class Command(BaseCommand):
    help = "Inspect one page of stale LLM reservations; --apply for conservative recovery"

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--apply", action="store_true")
        mode.add_argument("--dry-run", action="store_true")
        parser.add_argument("--limit", type=int, default=settings.LLM_RECOVERY_BATCH_SIZE)
        parser.add_argument(
            "--min-age-seconds", type=int, default=settings.LLM_RECOVERY_MIN_AGE_SECONDS
        )
        parser.add_argument("--cursor", help="next_cursor from the preceding page")

    def handle(self, *args, **options):
        if options["apply"] and options["dry_run"]:
            raise CommandError("Choose either --dry-run or --apply")
        try:
            result = reconcile_batch(
                apply=options["apply"],
                limit=options["limit"],
                cursor=options["cursor"],
                min_age_seconds=options["min_age_seconds"],
            )
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(json.dumps(result, sort_keys=True))
        if result["errors"]:
            raise CommandError("One or more reservations failed recovery; check worker logs")
