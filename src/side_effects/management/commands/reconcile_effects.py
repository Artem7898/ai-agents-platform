"""Run external-operation dispatch/reconciliation without changing the outbox."""

import asyncio
import math
import uuid

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from src.side_effects.worker import process_batch


class Command(BaseCommand):
    help = "Process only opted-in synthetic external operations and reconcile uncertain outcomes"

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true")
        parser.add_argument("--batch-size", type=int, default=5)
        parser.add_argument("--poll-interval", type=float, default=1)
        parser.add_argument("--operation-id", type=uuid.UUID, action="append")

    def handle(self, *args, **options):
        if not getattr(settings, "SIDE_EFFECTS_ENABLED", False):
            raise CommandError("Enable SIDE_EFFECTS_ENABLED for the explicitly synthetic pilot")
        if (
            not 1 <= options["batch_size"] <= 100
            or not math.isfinite(options["poll_interval"])
            or not 0.1 <= options["poll_interval"] <= 60
            or (options["operation_id"] and len(options["operation_id"]) > 1000)
        ):
            raise CommandError("Use a bounded batch, poll interval and operation scope")
        try:
            asyncio.run(self._run(options))
        except KeyboardInterrupt:
            self.stdout.write("External operation worker stopped")

    async def _run(self, options):
        while True:
            processed = await process_batch(
                options["batch_size"], operation_ids=options["operation_id"]
            )
            if processed:
                self.stdout.write(f"processed={processed}")
            if options["once"]:
                return
            await asyncio.sleep(options["poll_interval"])
