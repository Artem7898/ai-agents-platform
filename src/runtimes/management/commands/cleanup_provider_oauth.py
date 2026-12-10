"""Erase expired/consumed PKCE verifier secrets with bounded retry batches."""

import json

from django.core.management.base import BaseCommand, CommandError

from src.runtimes.oauth_cleanup import cleanup_oauth_attempts


class Command(BaseCommand):
    help = "Preview or erase expired/consumed provider authorization verifier secrets."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=100)
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        try:
            result = cleanup_oauth_attempts(limit=options["limit"], apply=options["apply"])
        except ValueError as error:
            raise CommandError(str(error)) from None
        self.stdout.write(json.dumps(result))
