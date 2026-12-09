"""Bounded, dry-run-first retention. Never deletes idempotency records."""

import json

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from src.core.privacy import erase_run_content


class Command(BaseCommand):
    help = "Preview or explicitly erase terminal run content; receipts and dedupe keys remain"

    def add_arguments(self, parser):
        parser.add_argument("--retention-days", required=True, type=int)
        parser.add_argument("--limit", default=100, type=int)
        parser.add_argument("--owner-id", type=int)
        parser.add_argument("--apply", action="store_true")
        parser.add_argument(
            "--operator", help="Existing active staff username; required with --apply"
        )

    def handle(self, *args, **options):
        operator = None
        if options["apply"]:
            operator = (
                get_user_model()
                .objects.filter(username=options["operator"], is_active=True, is_staff=True)
                .first()
            )
            if operator is None:
                raise CommandError("--apply requires an existing active staff --operator")
        try:
            result = erase_run_content(
                retention_days=options["retention_days"],
                limit=options["limit"],
                apply=options["apply"],
                owner_id=options["owner_id"],
                operator=operator,
            )
        except ValueError as exc:
            raise CommandError(str(exc)) from None
        self.stdout.write(json.dumps(result, sort_keys=True, allow_nan=False))
