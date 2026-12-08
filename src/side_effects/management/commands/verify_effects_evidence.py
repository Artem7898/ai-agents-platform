"""Django wrapper for the offline evidence verifier."""

import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from src.side_effects.evidence import EvidenceError, verify_bundle


class Command(BaseCommand):
    help = "Verify synthetic recovery evidence integrity and consistency, not external attestation"

    def add_arguments(self, parser):
        parser.add_argument("bundle", type=Path)
        parser.add_argument("--expected-manifest-sha256")

    def handle(self, *args, **options):
        try:
            result = verify_bundle(
                options["bundle"],
                expected_manifest_sha256=options["expected_manifest_sha256"],
            )
        except (EvidenceError, OSError) as exc:
            raise CommandError(
                str(exc) if isinstance(exc, EvidenceError) else "Evidence files could not be read"
            ) from None
        self.stdout.write(json.dumps(result, sort_keys=True))
